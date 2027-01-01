"""Regression tests for High issues #9-#14."""
import asyncio
import base64
import copy
import threading
from types import SimpleNamespace

import pytest
from helpers import AuthedTestClient as TestClient

from app.database import MeshDatabase
from app.main import create_app
from app.mesh_service import RadioManager
from app.profiles import create_default_blueprint

PSK_32 = base64.b64encode(b"\x11" * 32).decode("ascii")


def _on_event_loop() -> bool:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return False
    return True


@pytest.fixture
def rm(tmp_path):
    db = MeshDatabase(db_path=tmp_path / "t.db", logs_dir=tmp_path / "logs")
    bp = create_default_blueprint()
    manager = RadioManager(db=db, blueprint_getter=lambda: bp)
    yield manager
    manager.disconnect(silent=True)
    db.close()


# ---------- #9: validate region / PSK before saving ----------

@pytest.mark.parametrize("field,value", [
    ("region", "MARS_900"),
    ("region", "UNSET"),
    ("convoy_psk", "not-base64!!"),
    ("convoy_psk", base64.b64encode(b"short").decode("ascii")),
    ("public_psk", base64.b64encode(b"\x01" * 10).decode("ascii")),
])
def test_invalid_region_or_psk_is_not_saved(tmp_path, field, value):
    with TestClient(create_app(data_dir=tmp_path)) as client:
        path = tmp_path / "fleet_blueprint.json"
        before = path.read_bytes()
        original = client.get("/api/blueprint").json()["blueprint"]

        assert client.put("/api/blueprint", json={**original, field: value}).status_code == 422
        assert path.read_bytes() == before
        assert client.get("/api/blueprint").json()["blueprint"] == original


def test_import_rejects_invalid_region_and_valid_values_save(tmp_path):
    with TestClient(create_app(data_dir=tmp_path)) as client:
        path = tmp_path / "fleet_blueprint.json"
        before = path.read_bytes()
        original = client.get("/api/blueprint").json()["blueprint"]

        bad = client.post("/api/secrets/import", json={**original, "region": "MARS_900"})
        assert bad.status_code == 400
        assert path.read_bytes() == before

        good = client.put("/api/blueprint", json={**original, "region": "US", "convoy_psk": PSK_32})
        assert good.status_code == 200
        assert good.json()["blueprint"]["region"] == "US"
        assert good.json()["blueprint"]["convoy_psk"] == PSK_32


# ---------- #10 / #11: connect failures ----------

@pytest.mark.parametrize("ports,message", [
    ([], "No Meshtastic radio was detected"),
    (["COM98", "COM99"], "Select a specific port"),
])
def test_auto_serial_connect_fails_cleanly(rm, monkeypatch, ports, message):
    monkeypatch.setattr("meshtastic.util.findPorts", lambda *_a, **_k: list(ports))

    with pytest.raises(RuntimeError, match=message):
        rm.connect("serial")

    status = rm.status()
    assert status["connected"] is False
    assert status["transport"] == "disconnected"
    assert message in status["last_error"]
    assert rm.get_ops_state()["status"] == "error"


@pytest.mark.parametrize("ports", [[], ["COM98", "COM99"]])
def test_api_auto_serial_failure_keeps_server_alive(tmp_path, monkeypatch, ports):
    monkeypatch.setattr("meshtastic.util.findPorts", lambda *_a, **_k: list(ports))

    with TestClient(create_app(data_dir=tmp_path)) as client:
        assert client.post("/api/connect", json={"transport": "serial"}).status_code == 400
        assert client.get("/api/health").status_code == 200
        assert client.get("/api/status").json()["connected"] is False


# ---------- #12: a slow connect must not freeze the app ----------

def test_slow_connect_runs_off_the_event_loop(tmp_path, monkeypatch):
    entered = threading.Event()
    release = threading.Event()
    seen = {}

    class SlowSerial:
        def __init__(self, devPath=None, debugOut=None):
            seen["on_loop"] = _on_event_loop()
            entered.set()
            release.wait(10)
            self.isConnected = threading.Event()
            self.isConnected.set()
            self.myInfo = SimpleNamespace(my_node_num=1)
            self.nodes = {}
            self.nodesByNum = {}
            self.localNode = None
            self.metadata = None

        def close(self):
            pass

    monkeypatch.setattr("meshtastic.serial_interface.SerialInterface", SlowSerial)

    with TestClient(create_app(data_dir=tmp_path)) as client:
        result = {}
        worker = threading.Thread(
            target=lambda: result.update(
                response=client.post("/api/connect", json={"transport": "serial", "port": "COM98"})
            ),
            daemon=True,
        )
        worker.start()
        try:
            assert entered.wait(5)
            assert client.get("/api/status").json()["connected"] is False
            with client.websocket_connect("/ws", headers={"Authorization": "Bearer test-auth-token"}) as ws:
                assert ws.receive_json()["type"] == "hello"
            assert worker.is_alive()
        finally:
            release.set()
            worker.join(10)

        assert seen["on_loop"] is False
        assert result["response"].status_code == 200
        assert result["response"].json()["connected"] is True


def test_startup_demo_connect_runs_off_the_event_loop(tmp_path, monkeypatch):
    seen = []
    real_connect = RadioManager.connect

    def spy(self, *args, **kwargs):
        seen.append(_on_event_loop())
        return real_connect(self, *args, **kwargs)

    monkeypatch.setattr(RadioManager, "connect", spy)
    with TestClient(create_app(start_demo=True, data_dir=tmp_path)) as client:
        assert client.get("/api/status").json()["transport"] == "demo"
    assert seen == [False]


# ---------- #13: never claim a skipped verification ----------

def _fake_iface():
    num = 0xAAAA0001
    return SimpleNamespace(
        myInfo=SimpleNamespace(my_node_num=num),
        nodesByNum={num: {"user": {"id": "!aaaa0001", "publicKey": "abc", "hwModel": "HELTEC_V4"}}},
        metadata=None,
        localNode=SimpleNamespace(),
        close=lambda: None,
    )


def _stub_write(radio, monkeypatch, captured):
    monkeypatch.setattr(radio, "_wait_for_local_pubkey", lambda *_a, **_k: True)
    monkeypatch.setattr(
        radio,
        "_apply_config_to_node",
        lambda _node, cfg, _notes, **_kw: captured.update(cfg=copy.deepcopy(cfg)),
    )


def test_ble_provision_reports_unverified(tmp_path, monkeypatch):
    app = create_app(data_dir=tmp_path)
    with TestClient(app) as client:
        radio = app.state.radio
        radio.iface = _fake_iface()
        radio.transport = "ble"
        radio.connection_target = "AA:BB:CC:DD:EE:FF"
        _stub_write(radio, monkeypatch, {})

        def no_read_back():
            raise AssertionError("BLE provisioning must not read back the SDK cache")

        monkeypatch.setattr(radio, "export_current_config", no_read_back)

        res = client.post("/api/provision", json={"profile_key": "lead_base", "auto_backup": False})
        assert res.status_code == 200, res.text
        body = res.json()
        assert body["verified"] is False
        assert body["audit"]["verified"] is False
        assert body["audit"]["ready"] is False
        assert body["audit"]["skipped"] is True

        progress = radio.get_ops_state()
        steps = {s["key"]: s["status"] for s in progress["steps"]}
        assert steps["reboot"] == "skipped"
        assert steps["verify"] == "skipped"
        assert progress["status"] == "warn"

        profile = body["blueprint"]["profiles"]["lead_base"]
        assert profile["bound_node_id"] == "!aaaa0001"
        assert profile["last_verified_at"] == ""
        assert profile["last_audit_ready"] is False


def test_serial_provision_with_read_back_is_verified(rm, monkeypatch):
    captured = {}
    rm.iface = _fake_iface()
    rm.transport = "serial"
    rm.connection_target = "COM98"
    _stub_write(rm, monkeypatch, captured)
    monkeypatch.setattr(rm, "_reopen_iface", lambda *_a, **_k: True)
    monkeypatch.setattr(rm, "export_current_config", lambda: copy.deepcopy(captured["cfg"]))

    res = rm.provision("lead_base", auto_backup=False)

    assert res["verified"] is True
    assert res["audit"]["verified"] is True


# ---------- #14: demo data stays out of the real logs ----------

def test_demo_database_is_isolated(tmp_path):
    app = create_app(data_dir=tmp_path)
    live, demo = app.state.db, app.state.demo_db
    live.upsert_node({"node_id": "!11110001", "long_name": "Real Radio"})
    live.log_packet({"from_id": "!11110001", "portnum": "TEXT_MESSAGE_APP", "summary": "real packet"})
    live_stats = live.get_stats()

    def live_jsonl():
        return "".join(p.read_text(encoding="utf-8") for p in (tmp_path / "logs").glob("packets_*.jsonl"))

    real_log = live_jsonl()

    with TestClient(app) as client:
        assert client.post("/api/connect", json={"transport": "demo"}).status_code == 200
        demo_ids = {n["node_id"] for n in client.get("/api/nodes").json()["nodes"]}
        assert len(demo_ids) == 5 and "!11110001" not in demo_ids
        assert "real packet" not in client.get("/api/exports/packets-csv").text
        assert client.post("/api/messages/send", json={"text": "demo only"}).status_code == 200
        assert (tmp_path / "demo_mesh.db").exists()
        assert demo.get_stats()["packets"] > 0
        assert live.get_stats() == live_stats
        assert live_jsonl() == real_log

        # Disconnect stops the simulator, so the demo counts below stay put.
        assert client.post("/api/disconnect").status_code == 200
        nodes = client.get("/api/nodes").json()["nodes"]
        assert [n["node_id"] for n in nodes] == ["!11110001"]
        packets = client.get("/api/packets").json()["packets"]
        assert [p["summary"] for p in packets] == ["real packet"]

        assert demo.clear_demo_data() is True
        assert set(demo.get_stats().values()) == {0}
        assert live.clear_demo_data() is False
        assert live.get_stats() == live_stats
