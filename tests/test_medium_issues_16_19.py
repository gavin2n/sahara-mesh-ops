"""Regression tests for Medium issues #16-#19: admin keys, read-only audit, solar fixed position, module restore."""
import base64
import copy
from types import SimpleNamespace

import pytest
from helpers import AuthedTestClient as TestClient
from meshtastic.protobuf import localonly_pb2

from app.database import MeshDatabase
from app.main import create_app
from app.mesh_service import RadioManager, _module_dict
from app.profiles import create_default_blueprint

ADMIN = bytes(range(150, 182))
OTHER = bytes(range(10, 42))


@pytest.fixture
def rm(tmp_path):
    db = MeshDatabase(db_path=tmp_path / "t.db", logs_dir=tmp_path / "logs")
    bp = create_default_blueprint()
    manager = RadioManager(db=db, blueprint_getter=lambda: bp)
    yield manager
    manager.disconnect(silent=True)
    db.close()


def _fake_node():
    writes = []
    return SimpleNamespace(
        localConfig=localonly_pb2.LocalConfig(),
        moduleConfig=localonly_pb2.LocalModuleConfig(),
        channels=[],
        writeConfig=lambda section: writes.append(section),
        setOwner=lambda **_k: None,
        _sendAdmin=lambda *_a, **_k: None,
        writes=writes,
    )


# ---------- #16: provisioning must not wipe admin keys ----------

def test_empty_admin_keys_keep_existing_radio_keys(rm):
    node = _fake_node()
    node.localConfig.security.admin_key.append(ADMIN)
    rm._apply_config_to_node(node, {"security": {"admin_keys": [], "admin_channel_enabled": False}}, [])
    assert list(node.localConfig.security.admin_key) == [ADMIN]


def test_explicit_admin_key_is_still_written(rm):
    node = _fake_node()
    node.localConfig.security.admin_key.append(OTHER)
    rm._apply_config_to_node(node, {"security": {"admin_keys": [base64.b64encode(ADMIN).decode()]}}, [])
    assert list(node.localConfig.security.admin_key) == [ADMIN]


# ---------- #17: audit is read-only ----------

def test_audit_never_rebinds_profiles(tmp_path, monkeypatch):
    app = create_app(data_dir=tmp_path)
    with TestClient(app) as client:
        radio = app.state.radio
        radio.transport = "serial"
        monkeypatch.setattr(radio, "status", lambda: {"local_node": {"node_id": "!aaaa0001", "public_key": "abc"}})
        monkeypatch.setattr(radio, "audit", lambda **_k: {"verified": True, "ready": True, "passed": 1})
        before = client.get("/api/blueprint").json()["blueprint"]

        res = client.post("/api/audit", json={"profile_key": "lead_base"})

        assert res.status_code == 200, res.text
        assert client.get("/api/blueprint").json()["blueprint"] == before


# ---------- #18: solar fixed position must send coordinates ----------

def _position_node(calls):
    node = _fake_node()
    node.setFixedPosition = lambda lat, lon, alt: calls.append((lat, lon, alt))
    return node


def test_fixed_position_sends_configured_coordinates(rm):
    calls = []
    node = _position_node(calls)
    rm._apply_config_to_node(
        node,
        {"position": {"fixed_position": True, "fixed_latitude": 30.5, "fixed_longitude": -9.75, "fixed_altitude": 120}},
        [],
    )
    assert calls == [(30.5, -9.75, 120.0)]
    assert node.localConfig.position.fixed_position is True


def test_fixed_position_without_coordinates_is_not_claimed(rm):
    calls = []
    node = _position_node(calls)
    notes = []
    rm._apply_config_to_node(node, {"position": {"fixed_position": True}}, notes)
    assert calls == []
    assert node.localConfig.position.fixed_position is False
    assert any("Fixed position NOT set" in n for n in notes)


def test_missing_coordinates_keep_radios_existing_fixed_position(rm):
    calls = []
    node = _position_node(calls)
    node.localConfig.position.fixed_position = True
    rm._apply_config_to_node(node, {"position": {"fixed_position": True}}, [])
    assert calls == []
    assert node.localConfig.position.fixed_position is True


def test_fractional_altitude_is_sent_as_whole_metres(rm):
    calls = []
    node = _position_node(calls)
    rm._apply_config_to_node(
        node,
        {"position": {"fixed_position": True, "fixed_latitude": 30.5, "fixed_longitude": -9.75, "fixed_altitude": 120.6}},
        [],
    )
    assert isinstance(calls[0][2], int) and calls[0][2] == 121


# ---------- #19: backups keep falsy values and restores can turn modules off ----------

def test_restore_verifies_values_outside_the_provisioning_diff(rm, monkeypatch):
    rm.transport = "serial"
    rm.connection_target = "COM98"
    rm.iface = SimpleNamespace(localNode=_fake_node(), close=lambda: None)
    cfg = {"modules": {"range_test": {"enabled": False}}}
    reopened = []
    monkeypatch.setattr(
        "app.mesh_service.prepare_restore",
        lambda **_k: (True, "ok", copy.deepcopy(cfg), {"identity_match": True}),
    )
    monkeypatch.setattr(rm, "status", lambda: {"local_node": {}})
    monkeypatch.setattr(rm, "_apply_config_to_node", lambda *_a, **_k: None)
    monkeypatch.setattr(rm, "_reopen_iface", lambda *_a, **_k: reopened.append(True) or True)
    monkeypatch.setattr(rm, "export_current_config", lambda: {"modules": {"range_test": {"enabled": True}}})

    res = rm.restore_backup("backup.yaml", "settings_only", False)

    assert reopened == [True]
    assert any("did not keep restored sections: modules" in n for n in res["notes"])

def test_module_backup_keeps_explicit_false_and_zero():
    data = _module_dict(localonly_pb2.LocalModuleConfig().store_forward)
    assert data["enabled"] is False
    assert data["is_server"] is False
    assert data["records"] == 0


def test_restore_can_turn_module_off(rm):
    node = _fake_node()
    node.moduleConfig.store_forward.enabled = True
    node.moduleConfig.store_forward.is_server = True
    rm._apply_config_to_node(node, {"modules": {"store_forward": {"enabled": False, "is_server": False}}}, [])
    assert node.moduleConfig.store_forward.enabled is False
    assert node.moduleConfig.store_forward.is_server is False


def test_restore_reports_sections_radio_did_not_keep(rm, monkeypatch):
    rm.transport = "serial"
    rm.iface = SimpleNamespace(localNode=_fake_node())
    cfg = {"modules": {"store_forward": {"enabled": True}}}
    monkeypatch.setattr(
        "app.mesh_service.prepare_restore",
        lambda **_k: (True, "ok", copy.deepcopy(cfg), {"identity_match": True}),
    )
    monkeypatch.setattr(rm, "status", lambda: {"local_node": {}})
    monkeypatch.setattr(rm, "_apply_config_to_node", lambda *_a, **_k: None)
    monkeypatch.setattr(rm, "export_current_config", lambda: {"modules": {"store_forward": {"enabled": False}}})

    res = rm.restore_backup("backup.yaml", "settings_only", False)

    assert res["ok"] is True
    assert any("did not keep restored sections: modules" in n for n in res["notes"])
