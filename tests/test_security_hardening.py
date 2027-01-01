"""Regression tests: blueprint durability, log/packet redaction and local access control."""
import base64
import json
import logging
import os
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from google.protobuf.json_format import MessageToDict
from meshtastic.protobuf import admin_pb2, mesh_pb2, portnums_pb2
from starlette.websockets import WebSocketDisconnect

from app.database import MeshDatabase
from app.main import create_app
from app.mesh_service import RadioManager, _MeshtasticLoggingHandler, _OpsLogStream, _scrub_inline_secrets
from app.profiles import BlueprintRecoveryError, create_default_blueprint, load_blueprint, save_blueprint

ROOT = Path(__file__).resolve().parents[1]
TOKEN = "test-auth-token"
AUTH = {"Authorization": f"Bearer {TOKEN}"}
PSK = bytes(range(100, 132))
PRIVATE = bytes(range(200, 232))
ADMIN = bytes(range(150, 182))
WIFI = "Camp Wifi, pass 99"


def _assert_no_secrets(text):
    needles = [WIFI, "defghijk"]
    for key in (PSK, PRIVATE, ADMIN):
        needles += [key.hex(), base64.b64encode(key).decode(), repr(key)[2:-1]]
    for key in (PRIVATE, ADMIN):
        needles.append("".join(f"\\{b:03o}" for b in key[:8]))
    for needle in needles:
        assert needle not in text


# ---------- #3: blueprint durability ----------

@pytest.mark.parametrize("raw", [b"{not json", b"\xff\xfe\x00", b'{"hop_limit": "many"}', b"{}", b"[]"])
def test_damaged_blueprint_is_preserved_and_keys_not_regenerated(tmp_path, raw):
    path = tmp_path / "fleet_blueprint.json"
    path.write_bytes(raw)
    for _ in range(2):
        with pytest.raises(BlueprintRecoveryError, match="No keys were changed"):
            load_blueprint(path)
        assert path.read_bytes() == raw
        copies = list(tmp_path.glob("fleet_blueprint.json.corrupt.*"))
        assert [c.read_bytes() for c in copies] == [raw]


def test_damaged_blueprint_stops_app_before_database_opens(tmp_path):
    (tmp_path / "fleet_blueprint.json").write_bytes(b"{broken")
    with pytest.raises(BlueprintRecoveryError):
        create_app(data_dir=tmp_path)
    assert not (tmp_path / "sahara_mesh_ops.db").exists()


@pytest.mark.parametrize("func", ["fsync", "replace"])
def test_failed_save_keeps_previous_blueprint(tmp_path, monkeypatch, func):
    path = tmp_path / "fleet_blueprint.json"
    original = load_blueprint(path)  # a missing file still creates a default blueprint
    before = path.read_bytes()

    def boom(*_args, **_kwargs):
        raise OSError("simulated failure")

    with monkeypatch.context() as m:
        m.setattr(os, func, boom)
        with pytest.raises(OSError, match="simulated failure"):
            save_blueprint(create_default_blueprint(), path)
    assert path.read_bytes() == before
    assert list(tmp_path.iterdir()) == [path]
    assert load_blueprint(path).convoy_psk == original.convoy_psk

    replacement = create_default_blueprint()
    save_blueprint(replacement, path)
    assert load_blueprint(path).convoy_psk == replacement.convoy_psk


@pytest.mark.parametrize("name", [
    "data/fleet_blueprint.json.corrupt.20270101T000000Z",
    "fleet_blueprint.json.bak.1",
    "data/.fleet_blueprint.json.abc123.tmp",
    "data/auth_token",
])
def test_key_bearing_files_are_gitignored(name):
    res = subprocess.run(["git", "check-ignore", "--no-index", "-q", name], cwd=ROOT)
    assert res.returncode == 0


# ---------- #4 / #15: redaction ----------

@pytest.fixture
def rm(tmp_path):
    db = MeshDatabase(db_path=tmp_path / "t.db", logs_dir=tmp_path / "logs")
    bp = create_default_blueprint()
    events = []
    manager = RadioManager(db=db, blueprint_getter=lambda: bp, event_cb=events.append)
    manager.test_events = events
    yield manager
    db.close()


def _admin_replies():
    security = admin_pb2.AdminMessage()
    security.get_config_response.security.private_key = PRIVATE
    security.get_config_response.security.admin_key.append(ADMIN)
    network = admin_pb2.AdminMessage()
    network.get_config_response.network.wifi_psk = WIFI
    channel = admin_pb2.AdminMessage()
    channel.get_channel_response.settings.name = "Convoy"
    channel.get_channel_response.settings.psk = PSK
    return [security, network, channel]


def _packet(msg):
    admin = MessageToDict(msg)
    admin["raw"] = msg
    return {
        "fromId": "!bbbb0002",
        "toId": "!aaaa0001",
        "id": 7,
        "decoded": {"portnum": "ADMIN_APP", "payload": msg.SerializeToString(), "admin": admin},
    }


def test_ops_log_redacts_raw_sdk_output(rm):
    handler = _MeshtasticLoggingHandler(rm.log_op)
    stream = _OpsLogStream(rm.log_op)
    for msg in _admin_replies():
        from_radio = mesh_pb2.FromRadio()
        from_radio.packet.decoded.portnum = portnums_pb2.PortNum.ADMIN_APP
        from_radio.packet.decoded.payload = msg.SerializeToString()
        wire = from_radio.SerializeToString()
        for text in (
            f"fromRadioBytes: {wire}",
            f"fromRadioBytes: {bytearray(wire)}",
            f"Received from radio: {from_radio}",
            f"Received channel {msg}",
            f"Publishing packet={_packet(msg)}",
            f"FROMRADIO read: {wire.hex()}",
        ):
            _assert_no_secrets(_scrub_inline_secrets(text))
            handler.handle(logging.makeLogRecord({"name": "meshtastic", "levelno": logging.DEBUG, "msg": text}))
            stream.write(text + "\n")
            rm.log_op("debug", "test", text, detail=text)
    assert rm.get_ops_log(limit=500)
    _assert_no_secrets(rm.format_ops_log_text())


def test_ops_log_redacts_standalone_keys_before_truncating(rm):
    b64 = base64.b64encode(PRIVATE).decode()
    dump = " ".join(f"0x{b:02x}" for b in PRIVATE)
    entry = rm.log_op("debug", "test", f"{'x' * 380} {b64}", detail=f"{PRIVATE.hex()} | {dump}")
    assert b64[:10] not in entry["message"]
    assert PRIVATE.hex() not in entry["detail"]
    assert dump not in entry["detail"]
    plain = "Connected to COM5 (node !bbbb0002)"
    assert rm.log_op("info", "connect", plain)["message"] == plain


def test_admin_replies_are_redacted_before_persistence(rm, tmp_path):
    for msg in _admin_replies():
        packet = _packet(msg)
        raw = msg.SerializeToString()
        rm._on_receive(packet)
        # The SDK shares this dict with response handlers, so it must stay intact.
        assert packet["decoded"]["admin"]["raw"] is msg
        assert packet["decoded"]["payload"] == raw == msg.SerializeToString()

    rows = rm.db.get_packets()
    assert [r["portnum"] for r in rows] == ["ADMIN_APP"] * 3
    jsonl = "".join(p.read_text(encoding="utf-8") for p in (tmp_path / "logs").glob("packets_*.jsonl"))
    assert jsonl.count("ADMIN_APP") >= 3
    assert any(e["type"] == "packet" for e in rm.test_events)
    for stored in (*(r["payload_json"] for r in rows), jsonl, rm.db.export_packets_csv(), repr(rm.test_events)):
        _assert_no_secrets(stored)

    text = "meet at the camp"
    rm._on_receive({"fromId": "!bbbb0002", "decoded": {"portnum": "TEXT_MESSAGE_APP", "text": text}})
    row = rm.db.get_packets(limit=1)[0]
    assert row["summary"] == text
    assert json.loads(row["payload_json"])["text"] == text


# ---------- #5: Host / Origin / auth ----------

@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(data_dir=tmp_path)) as c:
        yield c


def test_http_requires_auth(client):
    for path in ("/api/status", "/api/blueprint", "/api/secrets/export", "/openapi.json", f"/api/status?token={TOKEN}"):
        assert client.get(path).status_code == 401
    assert client.post("/api/disconnect").status_code == 401
    assert client.get("/api/status", headers={"Authorization": "Bearer wrong"}).status_code == 401
    for path in ("/", "/api/health", "/static/app.js"):
        assert client.get(path).status_code == 200
    assert client.get("/api/status", headers=AUTH).status_code == 200
    assert client.get("/api/status", headers={"X-Auth-Token": TOKEN}).status_code == 200


def test_login_cookie_session(client):
    bad = client.post("/api/auth/login", json={"token": "wrong"})
    assert bad.status_code == 401 and "set-cookie" not in bad.headers
    good = client.post("/api/auth/login", json={"token": TOKEN})
    assert good.status_code == 200
    cookie = good.headers["set-cookie"]
    assert "httponly" in cookie.lower() and "samesite=strict" in cookie.lower()
    assert TOKEN not in cookie
    client.cookies.clear()
    session = {"cookie": cookie.split(";", 1)[0]}
    assert client.get("/api/status", headers=session).status_code == 200
    with client.websocket_connect("/ws", headers=dict(session)) as ws:
        assert ws.receive_json()["type"] == "hello"


def test_host_validation(client):
    for host in ("evil.example", "127.0.0.1.evil.example", "localhost:bad", "user@localhost"):
        assert client.get("/api/health", headers={"host": host}).status_code == 400
    for host in ("localhost:8765", "127.0.0.1:8765", "[::1]:8765"):
        assert client.get("/api/health", headers={"host": host}).status_code == 200


def test_cross_origin_state_changes_are_rejected(client):
    for origin in ("http://evil.example", "http://testserver:3000", "null"):
        assert client.post("/api/disconnect", headers={**AUTH, "origin": origin}).status_code == 403
    assert client.post("/api/disconnect", headers={**AUTH, "origin": "http://testserver"}).status_code == 200
    assert client.post("/api/disconnect", headers=AUTH).status_code == 200


@pytest.mark.parametrize("path,headers", [
    ("/ws", {}),
    ("/ws?token=wrong", {}),
    ("/ws", {**AUTH, "host": "evil.example"}),
    ("/ws", {**AUTH, "origin": "http://evil.example"}),
    (f"/ws?token={TOKEN}", {"origin": "null"}),
])
def test_websocket_rejected_before_accept(client, path, headers):
    with pytest.raises(WebSocketDisconnect) as exc:
        with client.websocket_connect(path, headers=dict(headers)):
            pass
    assert exc.value.code == 1008


@pytest.mark.parametrize("path,headers", [
    ("/ws", AUTH),
    (f"/ws?token={TOKEN}", {"origin": "http://testserver"}),
])
def test_websocket_accepts_valid_auth(client, path, headers):
    with client.websocket_connect(path, headers=dict(headers)) as ws:
        assert ws.receive_json()["type"] == "hello"


def test_generated_token_persists_and_testserver_is_not_trusted_by_default(tmp_path, monkeypatch):
    monkeypatch.delenv("SAHARA_AUTH_TOKEN")
    monkeypatch.delenv("SAHARA_ALLOWED_HOSTS")
    first = create_app(data_dir=tmp_path)
    second = create_app(data_dir=tmp_path)
    try:
        token_file = tmp_path / "auth_token"
        token = first.state.auth_token
        assert len(token) >= 32
        assert token == second.state.auth_token == token_file.read_text(encoding="utf-8")
        if os.name != "nt":
            assert token_file.stat().st_mode & 0o777 == 0o600
        c = TestClient(first)
        assert c.get("/api/health").status_code == 400
        headers = {"host": "localhost:8765", "Authorization": f"Bearer {token}"}
        assert c.get("/api/status", headers=headers).status_code == 200
    finally:
        first.state.db.close()
        second.state.db.close()
