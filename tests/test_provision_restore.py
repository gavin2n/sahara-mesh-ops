"""Admin keys, bindings, fixed position and restore, against a real MeshInterface/Node with a fake radio."""
from __future__ import annotations

import base64
import json
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from meshtastic.mesh_interface import MeshInterface
from meshtastic.protobuf import (
    admin_pb2,
    channel_pb2,
    localonly_pb2,
    mesh_pb2,
    portnums_pb2,
)

from app import mesh_service
from app.backups import save_backup
from app.main import create_app

LOCAL = 0xAAAA0001
LOCAL_ID = "!aaaa0001"
# Models the firmware: a neighbor_info interval below the minimum is replaced with its default.
FW_NEIGHBOR_MIN_INTERVAL = 14400
FW_NEIGHBOR_DEFAULT_INTERVAL = 21600


def _key(byte: int) -> bytes:
    return bytes([byte]) * 32


def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


class _Store:
    """What the radio holds in flash; survives re-opening the link."""

    def __init__(self) -> None:
        self.config = localonly_pb2.LocalConfig()
        self.config.security.public_key = _key(9)
        self.config.security.private_key = _key(8)
        self.config.lora.region = 3
        self.modules = localonly_pb2.LocalModuleConfig()
        for field in self.modules.DESCRIPTOR.fields:
            if field.message_type is not None:
                getattr(self.modules, field.name).SetInParent()
        self.channels = [channel_pb2.Channel(index=i) for i in range(8)]
        self.position = None
        self.owner = {"longName": "Radio", "shortName": "RAD"}
        self.sent = []
        self.ignore = set()  # admin variants accepted but not applied
        self.drop_once = set()

    def kinds(self) -> list:
        return [what for what, _ in self.sent]

    def security_writes(self) -> list:
        return [
            m for what, m in self.sent if what == "set_config" and m.set_config.WhichOneof("payload_variant") == "security"
        ]


class FakeRadio(MeshInterface):
    def __init__(self, store: _Store) -> None:
        super().__init__()
        self.store = store
        self.myInfo = mesh_pb2.MyNodeInfo(my_node_num=LOCAL)
        me = {
            "num": LOCAL,
            "user": {"id": LOCAL_ID, "publicKey": _b64(_key(9)), **store.owner},
            "adminSessionPassKey": b"passkey!",
        }
        if store.position is not None:
            pos = {}
            if store.position.latitude_i:
                pos["latitudeI"] = store.position.latitude_i
            if store.position.longitude_i:
                pos["longitudeI"] = store.position.longitude_i
            if store.position.altitude:
                pos["altitude"] = store.position.altitude
            me["position"] = self._fixupPosition(pos)
        self.nodes = {LOCAL_ID: me}
        self.nodesByNum = {LOCAL: me}
        self.localNode.nodeNum = LOCAL
        self.localNode.localConfig.CopyFrom(store.config)
        self.localNode.moduleConfig.CopyFrom(store.modules)
        channels = []
        for ch in store.channels:
            copy_ = channel_pb2.Channel()
            copy_.CopyFrom(ch)
            channels.append(copy_)
        self.localNode.channels = channels
        self.isConnected.set()

    def _sendToRadioImpl(self, toRadio) -> None:
        if not toRadio.HasField("packet") or toRadio.packet.decoded.portnum != portnums_pb2.PortNum.ADMIN_APP:
            return
        msg = admin_pb2.AdminMessage()
        msg.ParseFromString(toRadio.packet.decoded.payload)
        what = msg.WhichOneof("payload_variant")
        store = self.store
        store.sent.append((what, msg))
        if what in store.ignore:
            return
        if what in store.drop_once:
            store.drop_once.discard(what)
            return
        if what == "set_config":
            section = msg.set_config.WhichOneof("payload_variant")
            getattr(store.config, section).CopyFrom(getattr(msg.set_config, section))
        elif what == "set_module_config":
            section = msg.set_module_config.WhichOneof("payload_variant")
            getattr(store.modules, section).CopyFrom(getattr(msg.set_module_config, section))
            if section == "neighbor_info" and store.modules.neighbor_info.update_interval < FW_NEIGHBOR_MIN_INTERVAL:
                store.modules.neighbor_info.update_interval = FW_NEIGHBOR_DEFAULT_INTERVAL
        elif what == "set_owner":
            store.owner = {"longName": msg.set_owner.long_name, "shortName": msg.set_owner.short_name}
        elif what == "set_channel":
            store.channels[msg.set_channel.index].CopyFrom(msg.set_channel)
        elif what == "set_fixed_position":
            store.position = mesh_pb2.Position()
            store.position.CopyFrom(msg.set_fixed_position)
            store.config.position.fixed_position = True


@pytest.fixture
def env(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(mesh_service.time, "sleep", lambda _s: None)
    app = create_app(data_dir=tmp_path)
    store = _Store()
    with TestClient(app) as client:
        rm = app.state.radio

        def reopen(*_a, **_k) -> bool:
            rm.iface = FakeRadio(store)
            return True

        monkeypatch.setattr(rm, "_reopen_iface", reopen)
        rm.iface = FakeRadio(store)
        rm.transport = "serial"
        rm.connection_target = "COM_TEST"
        yield SimpleNamespace(client=client, app=app, rm=rm, store=store, dir=tmp_path / "backups")


def _blueprint(env):
    return env.app.state.blueprint_holder["bp"]


def _provision(env, profile="mobile_gps", **extra):
    return env.client.post("/api/provision", json={"profile_key": profile, "auto_backup": False, **extra})


def _save(env, cfg) -> str:
    return save_backup(cfg, {"node_id": LOCAL_ID}, backups_dir=env.dir)["filename"]


def _restore(env, filename, mode="settings_only"):
    return env.client.post("/api/backups/restore", json={"filename": filename, "mode": mode})


# ---------- admin keys ----------


@pytest.mark.parametrize("blueprint_key,tick", [(_b64(_key(2)), False), ("", True)])
def test_provision_without_a_key_to_add_leaves_security_alone(env, blueprint_key, tick):
    env.store.config.security.admin_key.append(_key(1))
    env.rm.iface = FakeRadio(env.store)
    _blueprint(env).admin_public_key = blueprint_key
    assert _provision(env, set_admin_key=tick).status_code == 200
    assert env.store.security_writes() == []
    assert list(env.store.config.security.admin_key) == [_key(1)]


def test_provision_adds_key_and_keeps_existing(env):
    env.store.config.security.admin_key.append(_key(1))
    env.rm.iface = FakeRadio(env.store)
    _blueprint(env).admin_public_key = _b64(_key(2))
    assert _provision(env).status_code == 200
    assert list(env.store.config.security.admin_key) == [_key(1), _key(2)]
    assert env.store.config.security.private_key == _key(8)


@pytest.mark.parametrize("key,existing", [("not-a-key!", 1), (_b64(_key(2)), 3)])
def test_invalid_or_overflowing_admin_key_writes_nothing(env, key, existing):
    env.store.config.security.admin_key.extend([_key(i) for i in range(10, 10 + existing)])
    env.rm.iface = FakeRadio(env.store)
    _blueprint(env).admin_public_key = key
    assert _provision(env).status_code == 400
    assert not {"set_config", "set_module_config", "set_channel"} & set(env.store.kinds())
    assert len(env.store.config.security.admin_key) == existing


def test_restore_without_admin_keys_keeps_radio_keys(env):
    env.store.config.security.admin_key.append(_key(1))
    env.rm.iface = FakeRadio(env.store)
    res = _restore(env, _save(env, {"security": {"admin_keys": [], "admin_channel_enabled": False}}))
    assert res.status_code == 200 and res.json()["verified"] is True
    assert list(env.store.config.security.admin_key) == [_key(1)]


# ---------- fixed position ----------


def _coords(**extra):
    return {"fixed_latitude": -31.2345678, "fixed_longitude": -4.5, "fixed_altitude": 812, **extra}


def test_fixed_coordinates_are_sent_and_round_trip(env):
    assert _provision(env, "camp_solar", **_coords()).status_code == 200
    sent = [m.set_fixed_position for what, m in env.store.sent if what == "set_fixed_position"][0]
    assert (sent.latitude_i, sent.longitude_i, sent.altitude) == (-312345678, -45000000, 812)

    meta = env.client.post("/api/backups/create", json={"label": "solar"}).json()["backup"]
    env.store.position = None
    env.rm.iface = FakeRadio(env.store)
    res = _restore(env, meta["filename"])
    assert res.status_code == 200, res.text
    assert env.store.position.latitude_i == -312345678


def test_dropped_position_is_healed(env):
    env.store.drop_once.add("set_fixed_position")
    assert _provision(env, "camp_solar", **_coords()).status_code == 200
    assert env.store.kinds().count("set_fixed_position") == 2
    assert env.store.position.latitude_i == -312345678


def test_solar_without_coordinates_still_provisions(env):
    res = _provision(env, "camp_solar")
    assert res.status_code == 200
    assert res.json()["audit"]["failed"] == 0
    assert any("no location" in n for n in res.json()["notes"])
    assert "set_fixed_position" not in env.store.kinds()


# ---------- restore ----------

_OFF = ("neighbor_info", "range_test", "mqtt")


@pytest.mark.parametrize("legacy", [False, True])
def test_restore_turns_modules_off(env, legacy):
    if legacy:
        modules = {name: {} for name in _OFF}
    else:
        modules = env.rm.export_current_config()["modules"]
        modules = {name: modules[name] for name in _OFF}
        assert modules["range_test"]["enabled"] is False
        assert modules["neighbor_info"]["update_interval"] == 0
    for name in _OFF:
        getattr(env.store.modules, name).enabled = True
    env.rm.iface = FakeRadio(env.store)

    res = _restore(env, _save(env, {"modules": modules}))
    assert res.status_code == 200, res.text
    assert res.json()["verified"] is True
    written = [m.set_module_config.WhichOneof("payload_variant") for w, m in env.store.sent if w == "set_module_config"]
    assert [written.count(name) for name in _OFF] == [1] * len(_OFF)  # no heal rewrites
    assert not any(getattr(env.store.modules, name).enabled for name in _OFF)
    assert env.store.modules.neighbor_info.update_interval == FW_NEIGHBOR_DEFAULT_INTERVAL


@pytest.mark.parametrize("module", ["range_test", "neighbor_info"])
def test_restore_that_radio_ignores_is_an_error(env, module):
    getattr(env.store.modules, module).enabled = True
    if module == "neighbor_info":
        env.store.modules.neighbor_info.update_interval = FW_NEIGHBOR_DEFAULT_INTERVAL
    env.store.ignore.add("set_module_config")
    env.rm.iface = FakeRadio(env.store)
    res = _restore(env, _save(env, {"modules": {module: {}}}))
    assert res.status_code == 400 and module in res.json()["detail"]
    assert env.rm.get_ops_state()["active"] is False


def test_bluetooth_restore_is_unverified(env):
    env.rm.transport = "ble"
    res = _restore(env, _save(env, {"modules": {"range_test": {}}}))
    assert res.status_code == 200 and res.json()["verified"] is False


@pytest.mark.parametrize("content", [None, "a: [", "- just\n- a list\n"])
def test_bad_backup_leaves_ops_idle(env, content):
    env.dir.mkdir(parents=True, exist_ok=True)
    if content is not None:
        (env.dir / "bad.yaml").write_text(content, encoding="utf-8")
    assert _restore(env, "bad.yaml").status_code == 400
    assert env.rm.get_ops_state()["active"] is False
    assert env.store.sent == []


def test_tcp_restore_refuses_to_drop_wifi(env):
    env.store.config.network.wifi_enabled = True
    env.rm.iface = FakeRadio(env.store)
    env.rm.transport = "tcp"
    res = _restore(env, _save(env, {"network": {"wifi_enabled": False}}))
    assert res.status_code == 400 and "USB" in res.json()["detail"]
    assert env.store.sent == []


# ---------- overlapping operations ----------


def test_busy_radio_refuses_other_operations_and_disconnect_cancels(env, monkeypatch):
    entered, release = threading.Event(), threading.Event()

    def blocked_pubkey(*_a, **_k) -> bool:
        entered.set()
        release.wait(10)
        return True

    monkeypatch.setattr(env.rm, "_wait_for_local_pubkey", blocked_pubkey)
    results = []
    thread = threading.Thread(target=lambda: results.append(_provision(env)))
    thread.start()
    assert entered.wait(5)
    before = _blueprint(env).model_dump()
    ops_id = env.rm.get_ops_state()["op_id"]

    refused = [
        _provision(env),
        _provision(env, tx_power=5),
        _restore(env, "any.yaml"),
        env.client.post("/api/mode-switch", json={"target": "local", "mode": "offgrid_secure"}),
        env.client.post("/api/reset", json={"confirm_phrase": "RESET"}),
        env.client.post("/api/backups/create", json={"label": "x"}),
        env.client.post("/api/audit", json={"profile_key": "mobile_gps"}),
        env.client.post("/api/connect", json={"transport": "demo"}),
    ]
    assert [r.status_code for r in refused] == [409] * len(refused)
    assert env.client.get("/api/status").status_code == 200
    assert env.rm.get_ops_state()["op_id"] == ops_id
    assert _blueprint(env).model_dump() == before

    timer = threading.Timer(0.3, release.set)
    timer.start()
    env.client.post("/api/disconnect")
    thread.join(10)
    timer.join()
    assert not thread.is_alive() and results[0].status_code == 409
    assert "commit_edit_settings" not in env.store.kinds()
    assert env.client.post("/api/connect", json={"transport": "demo"}).status_code == 200


def test_provision_takes_its_own_backup(env):
    res = _provision(env, auto_backup=True)
    assert res.status_code == 200 and res.json()["backup"]["filename"]


# ---------- bindings & coordinate API ----------


def _bind(env, profile, node_id=LOCAL_ID):
    return env.client.post("/api/blueprint/bind-node", json={"profile_key": profile, "node_id": node_id})


def _bindings(env):
    return {k: p.bound_node_id for k, p in _blueprint(env).profiles.items()}


def test_audit_never_changes_bindings(env):
    before = _bindings(env)
    res = env.client.post("/api/audit", json={"profile_key": "mobile_gps"}).json()
    assert res["binding"] == "unbound" and _bindings(env) == before

    assert _bind(env, "lead_base").status_code == 200
    before = _bindings(env)
    res = env.client.post("/api/audit", json={"profile_key": "mobile_gps"}).json()
    assert res["binding"] == "mismatch" and res["bound_profile_key"] == "lead_base"
    assert _bindings(env) == before

    res = env.client.post("/api/audit", json={"profile_key": "lead_base"}).json()
    assert res["binding"] == "match"
    assert _blueprint(env).profiles["lead_base"].last_audit_ready is not None


def test_binding_a_node_clears_the_old_profile(env):
    _bind(env, "lead_base")
    assert _provision(env).status_code == 200
    assert _bindings(env)["mobile_gps"] == LOCAL_ID and _bindings(env)["lead_base"] == ""
    _bind(env, "lead_base")
    assert _bindings(env)["lead_base"] == LOCAL_ID and _bindings(env)["mobile_gps"] == ""
    assert _blueprint(env).profiles["lead_base"].bound_public_key_sha256


def test_coordinate_requests(env):
    url = "/api/blueprint/profiles/camp_solar"
    assert env.client.put(url, json=_coords()).status_code == 200
    kept = env.client.put(url, json={"label": "Mast"}).json()["profile"]
    assert kept["fixed_latitude"] == -31.2345678
    assert env.client.put(url, json={"fixed_latitude": 1.0}).status_code == 422
    cleared = env.client.put(url, json={"fixed_latitude": None, "fixed_longitude": None}).json()["profile"]
    assert cleared["fixed_latitude"] is None and cleared["fixed_altitude"] == 0


def test_blueprint_without_coordinate_fields_loads_cleanly(tmp_path: Path):
    from app.profiles import blueprint_recovery_notice, create_default_blueprint, load_blueprint

    data = create_default_blueprint().model_dump()
    for profile in data["profiles"].values():
        for name in ("fixed_latitude", "fixed_longitude", "fixed_altitude"):
            del profile[name]
    target = tmp_path / "fleet_blueprint.json"
    target.write_text(json.dumps(data), encoding="utf-8")
    assert load_blueprint(target).profiles["camp_solar"].fixed_latitude is None
    assert blueprint_recovery_notice(target) == ""
