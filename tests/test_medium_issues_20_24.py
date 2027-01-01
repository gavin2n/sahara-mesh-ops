"""Regression tests for Medium issues #20-#24: lost links, RF ACK sender, busy radio ops, secrets import backup, guest invites."""
import base64
import json
import threading
from types import SimpleNamespace

import pytest
from helpers import AuthedTestClient as TestClient

from app.database import MeshDatabase
from app.main import create_app
from app.mesh_service import RadioManager
from app.profiles import create_default_blueprint


@pytest.fixture
def rm(tmp_path):
    db = MeshDatabase(db_path=tmp_path / "t.db", logs_dir=tmp_path / "logs")
    bp = create_default_blueprint()
    manager = RadioManager(db=db, blueprint_getter=lambda: bp)
    yield manager
    manager.disconnect(silent=True)
    db.close()


def _live_iface(link_up=True):
    ev = threading.Event()
    if link_up:
        ev.set()
    return SimpleNamespace(isConnected=ev, myInfo=SimpleNamespace(my_node_num=1), nodes={}, localNode=None, close=lambda: None)


def _attach(rm, monkeypatch, iface):
    monkeypatch.setattr(rm, "_read_local_info_from_iface", lambda: {})
    rm.transport = "serial"
    rm.connection_target = "COM98"
    rm.iface = iface


# ---------- #20: a lost connection must show as disconnected ----------

def test_status_drops_to_disconnected_when_link_is_lost(rm, monkeypatch):
    _attach(rm, monkeypatch, _live_iface())
    assert rm.status()["connected"] is True
    rm._on_conn_lost()
    assert rm.status()["connected"] is False


def test_closed_interface_reports_disconnected(rm, monkeypatch):
    _attach(rm, monkeypatch, _live_iface(link_up=False))
    assert rm.status()["connected"] is False


def test_link_reported_connected_again_after_reestablish(rm, monkeypatch):
    _attach(rm, monkeypatch, _live_iface())
    rm._on_conn_lost()
    rm._on_conn_established()
    assert rm.status()["connected"] is True


def test_late_lost_event_from_replaced_interface_is_ignored(rm, monkeypatch):
    _attach(rm, monkeypatch, _live_iface())
    rm._on_conn_lost(interface=_live_iface(link_up=False))
    assert rm.status()["connected"] is True
    rm._on_conn_lost(interface=rm.iface)
    assert rm.status()["connected"] is False


# ---------- #21: an RF ACK must come from the node that was pinged ----------

@pytest.mark.parametrize("sender,expected_ok", [("!relay999", False), ("!dest0001", True)])
def test_rf_exercise_ack_must_come_from_target(rm, monkeypatch, sender, expected_ok):
    rm.transport = "serial"
    rm.iface = SimpleNamespace()
    monkeypatch.setattr(rm, "_read_local_info_from_iface", lambda: {"node_id": "!local001"})
    monkeypatch.setattr(rm, "request_telemetry", lambda *a, **k: {})
    monkeypatch.setattr(rm, "send_text", lambda *a, **k: {"packet_id": "42"})
    monkeypatch.setattr("app.mesh_service.time.sleep", lambda _s: None)
    ack_payload = {"requestId": 42, "routing": {"errorReason": "NONE"}}
    monkeypatch.setattr(
        rm.live_db,
        "get_packets",
        lambda limit=80: [{"portnum": "ROUTING_APP", "from_id": sender, "payload_json": json.dumps(ack_payload)}],
    )

    res = rm.run_convoy_exercise(node_ids=["!dest0001"])

    assert res["targets"][0]["ack_ok"] is expected_ok


def test_admin_confirmation_from_relay_is_ignored(rm, monkeypatch):
    monkeypatch.setattr("app.mesh_service._REMOTE_ADMIN_TIMEOUT_SECS", 0.05)
    rm.iface = SimpleNamespace(localNode=SimpleNamespace(nodeNum=0x1))
    node = SimpleNamespace(nodeNum=0x1234)
    relay_ack = {"from": 0x9999, "decoded": {"routing": {"errorReason": "NONE"}}}
    node._sendAdmin = lambda msg, wantResponse, onResponse: onResponse(relay_ack)

    with pytest.raises(RuntimeError, match="no acknowledgement"):
        rm._remote_admin_request(node, object(), "Write LoRa config")


def test_admin_confirmation_from_target_is_accepted(rm, monkeypatch):
    monkeypatch.setattr("app.mesh_service._REMOTE_ADMIN_TIMEOUT_SECS", 0.05)
    rm.iface = SimpleNamespace(localNode=SimpleNamespace(nodeNum=0x1))
    node = SimpleNamespace(nodeNum=0x1234)
    relay_ack = {"from": 0x9999, "decoded": {"routing": {"errorReason": "NONE"}}}
    target_ack = {"from": 0x1234, "decoded": {"routing": {"errorReason": "NONE"}}}
    node._sendAdmin = lambda msg, wantResponse, onResponse: (onResponse(relay_ack), onResponse(target_ack))

    assert rm._remote_admin_request(node, object(), "Write LoRa config") is None


# ---------- #22: mutually exclusive radio operations must not overlap ----------

def _call_from_other_thread(fn):
    out = {}

    def target():
        try:
            out["result"] = fn()
        except RuntimeError as exc:
            out["error"] = str(exc)

    t = threading.Thread(target=target)
    t.start()
    t.join(5)
    return out


def test_overlapping_radio_ops_fail_fast_with_busy_error(rm):
    rm._radio_op_lock.acquire()
    try:
        calls = [
            lambda: rm.disconnect(),
            lambda: rm.provision("lead_base"),
            lambda: rm.restore_backup("x.yaml", "settings_only", False),
            lambda: rm.mode_switch("local", "public_convoy"),
        ]
        for call in calls:
            out = _call_from_other_thread(call)
            assert "busy" in out.get("error", "").lower(), out
    finally:
        rm._radio_op_lock.release()

    rm.disconnect()  # the lock is free again once the running operation is gone


def test_radio_op_lock_is_released_after_a_failed_op(rm):
    for _ in range(2):
        with pytest.raises(RuntimeError, match="No radio connected"):
            rm.mode_switch("local", "public_convoy")


def test_busy_radio_returns_409_from_api(tmp_path):
    app = create_app(data_dir=tmp_path)
    with TestClient(app) as client:
        radio = app.state.radio
        radio._radio_op_lock.acquire()
        try:
            responses = [
                client.post("/api/disconnect"),
                client.post(
                    "/api/backups/restore",
                    json={"filename": "x.yaml", "mode": "settings_only", "confirm_key_overwrite": False},
                ),
            ]
        finally:
            radio._radio_op_lock.release()

        for res in responses:
            assert res.status_code == 409, res.text
            assert "busy" in res.json()["detail"].lower()


# ---------- #23: secrets import must back up the blueprint it replaces ----------

def test_secrets_import_backs_up_blueprint_before_overwrite(tmp_path):
    app = create_app(data_dir=tmp_path)
    with TestClient(app) as client:
        bp_file = tmp_path / "fleet_blueprint.json"
        before = bp_file.read_bytes()
        bp = client.get("/api/blueprint").json()["blueprint"]
        bp["convoy_channel_name"] = "Imported"

        res = client.post("/api/secrets/import", json={"blueprint": bp})

        assert res.status_code == 200, res.text
        backups = list(tmp_path.glob("fleet_blueprint.json.bak.*"))
        assert len(backups) == 1
        assert backups[0].read_bytes() == before
        assert b"Imported" in bp_file.read_bytes()


# ---------- #24: guest invites must not carry the admin public key ----------

def test_guest_invite_omits_admin_key_but_keeps_psk_and_pin(tmp_path):
    app = create_app(data_dir=tmp_path)
    with TestClient(app) as client:
        bp = client.get("/api/blueprint").json()["blueprint"]
        bp["admin_public_key"] = base64.b64encode(bytes(range(32))).decode()
        assert client.put("/api/blueprint", json=bp).status_code == 200

        guest = client.get("/api/secrets/export-guest").json()["blueprint"]

        assert guest["admin_public_key"] == ""
        assert guest["convoy_psk"] == bp["convoy_psk"]
        assert guest["fixed_ble_pin"] == bp["fixed_ble_pin"]
