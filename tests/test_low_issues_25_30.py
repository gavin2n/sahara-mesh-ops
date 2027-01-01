"""Regression tests for Low issues #25-#30."""
import importlib.util
import logging
import socket
from importlib import metadata
from pathlib import Path

import pytest
from helpers import AuthedTestClient as TestClient

from app import mesh_service
from app.database import MeshDatabase
from app.main import create_app
from app.mesh_service import RadioManager

ROOT = Path(__file__).resolve().parents[1]

GPX = (
    b'<?xml version="1.0"?><gpx version="1.1" xmlns="http://www.topografix.com/GPX/1/1">'
    b"<trk><trkseg><trkpt lat=\"27.1\" lon=\"-13.2\"/><trkpt lat=\"27.2\" lon=\"-13.3\"/></trkseg></trk></gpx>"
)


def _load_import_script():
    spec = importlib.util.spec_from_file_location("import_morocco_routes", ROOT / "scripts" / "import_morocco_routes.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# ---------------- #25: data_dir is respected for tracks ----------------

def test_25_track_upload_and_catalog_use_data_dir(tmp_path):
    app = create_app(data_dir=tmp_path)
    with TestClient(app) as client:
        r = client.post("/api/tracks/upload", files={"file": ("mytrack.gpx", GPX, "application/gpx+xml")})
        assert r.status_code == 200, r.text
        assert (tmp_path / "tracks" / "mytrack.gpx").is_file()
        assert "mytrack.gpx" in [t["id"] for t in client.get("/api/tracks").json()["tracks"]]
        assert client.get("/api/tracks/mytrack.gpx/geojson").status_code == 200


def test_25_v4_csv_pull_is_saved_under_data_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(mesh_service, "_validated_v4_url", lambda scheme, host: "http://device.example/rangetest.csv")
    monkeypatch.setattr(mesh_service, "_fetch_v4_csv", lambda url, timeout: "rx lat,rx long\n27.1,-13.2\n")
    with TestClient(create_app(data_dir=tmp_path)) as client:
        r = client.post("/api/tools/pull-v4-csv", json={"host": "device.example"})
        assert r.status_code == 200, r.text
        assert (tmp_path / "logs" / r.json()["saved_file"]).is_file()


# ---------------- #26: upload size cap, sanitised names, no overwrite ----------------

def test_26_upload_over_limit_returns_413(tmp_path, monkeypatch):
    monkeypatch.setattr("app.main.MAX_TRACK_UPLOAD_BYTES", 1024)
    with TestClient(create_app(data_dir=tmp_path)) as client:
        big = GPX + b" " * 1024
        r = client.post("/api/tracks/upload", files={"file": ("big.gpx", big, "application/gpx+xml")})
        assert r.status_code == 413
        assert not (tmp_path / "tracks" / "big.gpx").exists()


def test_26_upload_filename_cannot_traverse(tmp_path):
    with TestClient(create_app(data_dir=tmp_path)) as client:
        r = client.post("/api/tracks/upload", files={"file": ("../../evil.gpx", GPX, "application/gpx+xml")})
        assert r.status_code == 200, r.text
        assert r.json()["filename"] == "evil.gpx"
        assert (tmp_path / "tracks" / "evil.gpx").is_file()
        assert not (tmp_path.parent / "evil.gpx").exists()
        assert not (tmp_path / "evil.gpx").exists()


def test_26_upload_does_not_overwrite_existing_track(tmp_path):
    original = GPX.replace(b"27.1", b"28.5")
    with TestClient(create_app(data_dir=tmp_path)) as client:
        first = client.post("/api/tracks/upload", files={"file": ("route.gpx", original, "application/gpx+xml")})
        second = client.post("/api/tracks/upload", files={"file": ("route.gpx", GPX, "application/gpx+xml")})
        assert first.status_code == 200 and second.status_code == 200
        assert first.json()["filename"] == "route.gpx"
        assert second.json()["filename"] != "route.gpx"
    tracks = tmp_path / "tracks"
    assert (tracks / "route.gpx").read_bytes() == original
    assert (tracks / second.json()["filename"]).read_bytes() == GPX


# ---------------- #27: validate route payloads before replacing bundled files ----------------

class _FakeResp:
    def __init__(self, content):
        self.content = content

    def raise_for_status(self):
        pass


class _FakeClient:
    def __init__(self, payloads):
        self._payloads = payloads

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def get(self, url):
        return _FakeResp(self._payloads[url.rsplit("/", 1)[-1]])


def _patch_httpx(monkeypatch, mod, payloads):
    monkeypatch.setattr(mod.httpx, "Client", lambda *a, **k: _FakeClient(payloads))


def test_27_valid_sync_replaces_routes_and_leaves_no_staging(tmp_path, monkeypatch):
    mod = _load_import_script()
    payloads = {spec["id"]: GPX for spec in mod.MOROCCO_ROUTE_SPECS}
    _patch_httpx(monkeypatch, mod, payloads)
    manifest = mod.sync_morocco_routes(routes_dir=tmp_path)
    assert len(manifest["routes"]) == len(mod.MOROCCO_ROUTE_SPECS)
    assert (tmp_path / "manifest.json").is_file()
    assert (tmp_path / mod.MOROCCO_ROUTE_SPECS[0]["id"]).read_bytes() == GPX
    assert not [p for p in tmp_path.iterdir() if p.name.startswith(".sync-")]


def test_27_bad_payload_leaves_bundled_routes_untouched(tmp_path, monkeypatch):
    mod = _load_import_script()
    specs = mod.MOROCCO_ROUTE_SPECS
    for spec in specs:
        (tmp_path / spec["id"]).write_bytes(b"OLD")
    (tmp_path / "manifest.json").write_text("OLD", encoding="utf-8")
    payloads = {spec["id"]: GPX for spec in specs}
    payloads[specs[-1]["id"]] = b"<gpx><trk>"  # truncated XML
    _patch_httpx(monkeypatch, mod, payloads)
    with pytest.raises(ValueError):
        mod.sync_morocco_routes(routes_dir=tmp_path)
    for spec in specs:
        assert (tmp_path / spec["id"]).read_bytes() == b"OLD"
    assert (tmp_path / "manifest.json").read_text(encoding="utf-8") == "OLD"


@pytest.mark.parametrize(
    "payload",
    [b"", b"   \n", b"<html><body>not gpx</body></html>", b"<gpx><trk><trkseg/></trk></gpx>"],
)
def test_27_rejects_empty_or_non_gpx_payloads(payload, tmp_path):
    mod = _load_import_script()
    with pytest.raises(ValueError):
        mod._validate_route_payload(payload, tmp_path / "staged.gpx")


# ---------------- #28: SSRF mitigation for pull-v4-csv ----------------

def _fake_dns(monkeypatch, ip):
    def fake_getaddrinfo(host, port, *args, **kwargs):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port or 0))]

    monkeypatch.setattr(mesh_service.socket, "getaddrinfo", fake_getaddrinfo)


@pytest.mark.parametrize("scheme", ["ftp", "file", "gopher"])
def test_28_rejects_non_http_schemes(scheme):
    with pytest.raises(ValueError):
        mesh_service._validated_v4_url(scheme, "meshtastic.local")


@pytest.mark.parametrize("host", ["evil.example/path", "user@evil.example", "evil.example?x=1"])
def test_28_rejects_smuggled_host_components(monkeypatch, host):
    _fake_dns(monkeypatch, "93.184.216.34")
    with pytest.raises(ValueError):
        mesh_service._validated_v4_url("http", host)


@pytest.mark.parametrize(
    "ip",
    ["127.0.0.1", "10.0.0.5", "192.168.1.9", "169.254.169.254", "224.0.0.1", "0.0.0.0", "240.0.0.1", "100.100.100.200"],
)
def test_28_rejects_private_loopback_link_local_multicast_reserved_metadata(monkeypatch, ip):
    _fake_dns(monkeypatch, ip)
    with pytest.raises(ValueError):
        mesh_service._validated_v4_url("http", "device.example")


def test_28_allows_public_address(monkeypatch):
    _fake_dns(monkeypatch, "93.184.216.34")
    assert mesh_service._validated_v4_url("https", "device.example") == "https://device.example/rangetest.csv"


def test_28_env_allowlist_permits_private_address(monkeypatch):
    monkeypatch.setenv("SAHARA_V4_ALLOWED_HOSTS", "192.168.4.1")
    _fake_dns(monkeypatch, "192.168.4.1")
    assert mesh_service._validated_v4_url("http", "192.168.4.1") == "http://192.168.4.1/rangetest.csv"


def test_28_metadata_address_refused_even_when_allowlisted(monkeypatch):
    monkeypatch.setenv("SAHARA_V4_ALLOWED_HOSTS", "169.254.169.254")
    _fake_dns(monkeypatch, "169.254.169.254")
    with pytest.raises(ValueError):
        mesh_service._validated_v4_url("http", "169.254.169.254")


class _FakeStream:
    def __init__(self, chunks):
        self._chunks = chunks

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def raise_for_status(self):
        pass

    def iter_bytes(self):
        yield from self._chunks


def test_28_fetch_enforces_size_cap(monkeypatch):
    monkeypatch.setattr(mesh_service.httpx, "stream", lambda *a, **k: _FakeStream([b"x" * (6 * 1024 * 1024)]))
    with pytest.raises(ValueError):
        mesh_service._fetch_v4_csv("http://device.example/rangetest.csv", 5.0)


def test_28_fetch_returns_text_within_limit(monkeypatch):
    monkeypatch.setattr(mesh_service.httpx, "stream", lambda *a, **k: _FakeStream([b"a,b\n", b"1,2\n"]))
    assert mesh_service._fetch_v4_csv("http://device.example/rangetest.csv", 5.0) == "a,b\n1,2\n"


# ---------------- #29: packet errors logged and counted ----------------

def _radio(tmp_path):
    db = MeshDatabase(db_path=tmp_path / "m.db", logs_dir=tmp_path / "logs")
    return RadioManager(db=db, blueprint_getter=lambda: None)


def test_29_packet_error_is_logged_and_counted(tmp_path, monkeypatch, caplog):
    rm = _radio(tmp_path)

    def boom(_row):
        raise RuntimeError("db write failed")

    monkeypatch.setattr(rm.live_db, "log_packet", boom)
    assert rm.packet_errors == 0
    with caplog.at_level(logging.WARNING, logger="app.mesh_service"):
        rm._on_receive({"id": 4242, "from": 0x1234, "decoded": {"portnum": "TEXT_MESSAGE_APP", "payload": b"hi"}})
    assert rm.packet_errors == 1
    assert rm.status()["packet_errors"] == 1
    assert any("4242" in rec.getMessage() for rec in caplog.records)


def test_29_health_exposes_packet_error_count(tmp_path):
    with TestClient(create_app(data_dir=tmp_path)) as client:
        body = client.get("/api/health").json()
        assert body["ok"] is True
        assert body["packet_errors"] == 0


# ---------------- #30: pins match the installed .venv ----------------

def test_30_requirements_are_exact_pins_matching_installed_versions():
    lines = [ln.strip() for ln in (ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines() if ln.strip()]
    assert lines, "requirements.txt is empty"
    for line in lines:
        assert "==" in line, f"not an exact pin: {line}"
        name, pinned = line.split("==", 1)
        assert metadata.version(name) == pinned, f"{name}: pinned {pinned} but installed {metadata.version(name)}"
