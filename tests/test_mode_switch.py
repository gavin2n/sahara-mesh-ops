"""OTA mode switch: read-modify-write, confirmed remote writes and honest results."""
from pathlib import Path

import pytest
from helpers import AuthedTestClient as TestClient
from meshtastic.protobuf import admin_pb2, channel_pb2, config_pb2, localonly_pb2

from app import mesh_service
from app.database import MeshDatabase
from app.main import create_app
from app.mesh_service import RadioManager
from app.profiles import create_default_blueprint

LOCAL_NUM = 0xAAAA0001
REMOTE_ID = "!bbbb0002"
REMOTE_NUM = 0xBBBB0002
AEAD_SUPPORTED = "use_aead" in channel_pb2.ChannelSettings.DESCRIPTOR.fields_by_name
REBROADCAST = config_pb2.Config.DeviceConfig.RebroadcastMode


@pytest.fixture(autouse=True)
def _short_timeout(monkeypatch):
    monkeypatch.setattr(mesh_service, "_REMOTE_ADMIN_TIMEOUT_SECS", 0.01)


def _kind(msg):
    which = msg.WhichOneof("payload_variant")
    if which == "get_config_request":
        return "read_lora" if msg.get_config_request == admin_pb2.AdminMessage.LORA_CONFIG else "read_device"
    if which == "set_config":
        return "set_" + msg.set_config.WhichOneof("payload_variant")
    return which


class FakeRemoteNode:
    """Script maps a message kind to 'timeout', 'nak', 'implicit' or 'implicit_then_ack'."""

    def __init__(self, iface, script=None):
        self.iface = iface
        self.script = script or {}
        self.sent = []
        self.localConfig = localonly_pb2.LocalConfig()
        self.channels = [channel_pb2.Channel(index=i) for i in range(8)]
        self.channels[0].role = channel_pb2.Channel.Role.PRIMARY
        self.channels[0].settings.name = "Convoy"
        self.channels[0].settings.psk = b"k" * 32

        self.remote = localonly_pb2.LocalConfig()
        lora = self.remote.lora
        lora.region = config_pb2.Config.LoRaConfig.RegionCode.EU_868
        lora.tx_enabled = True
        lora.hop_limit = 5
        lora.tx_power = 17
        lora.sx126x_rx_boosted_gain = True
        device = self.remote.device
        device.role = config_pb2.Config.DeviceConfig.Role.TAK
        device.node_info_broadcast_secs = 3600
        device.led_heartbeat_disabled = True

    def kinds(self):
        return [_kind(m) for m in self.sent]

    def writes(self):
        return [m for m in self.sent if m.WhichOneof("payload_variant") != "get_config_request"]

    def written(self, kind):
        return next(m for m in self.sent if _kind(m) == kind)

    def _sendAdmin(self, msg, wantResponse=True, onResponse=None):
        copy = admin_pb2.AdminMessage()
        copy.CopyFrom(msg)
        self.sent.append(copy)
        kind = _kind(msg)
        action = self.script.get(kind, "ok")
        request_id = len(self.sent)

        def packet(sender, error="NONE"):
            return {"from": sender, "decoded": {"requestId": request_id, "routing": {"errorReason": error}}}

        if action == "timeout":
            return
        if action == "nak":
            onResponse(packet(REMOTE_NUM, "NOT_AUTHORIZED"))
        elif action in ("implicit", "implicit_then_ack"):
            onResponse(packet(LOCAL_NUM))
            if action == "implicit_then_ack":
                self.iface.handlers.pop(request_id)(packet(REMOTE_NUM))
        elif kind.startswith("read_"):
            name = kind[len("read_"):]
            reply = admin_pb2.AdminMessage()
            getattr(reply.get_config_response, name).CopyFrom(getattr(self.remote, name))
            onResponse({"from": REMOTE_NUM, "decoded": {"requestId": request_id, "admin": {"raw": reply}}})
        else:
            onResponse(packet(REMOTE_NUM))


class FakeLocalNode:
    nodeNum = LOCAL_NUM


class FakeIface:
    def __init__(self):
        self.localNode = FakeLocalNode()
        self.nodes = {}
        self.handlers = {}

    def add(self, node_id, script=None):
        self.nodes[node_id] = FakeRemoteNode(self, script)
        return self.nodes[node_id]

    def getNode(self, node_id):
        return self.nodes[node_id]

    def _addResponseHandler(self, request_id, callback, ackPermitted=False):
        self.handlers[request_id] = callback

    def close(self):
        pass


def _manager(tmp_path: Path, bp=None):
    bp = bp or create_default_blueprint()
    db = MeshDatabase(db_path=tmp_path / "ms.db", logs_dir=tmp_path / "logs")
    rm = RadioManager(db=db, blueprint_getter=lambda: bp)
    rm.iface = FakeIface()
    rm.transport = "serial"
    return rm, db


def _switch(rm, mode="offgrid_secure", **kwargs):
    return rm.mode_switch(target="ota_fleet", mode=mode, node_ids=[REMOTE_ID], **kwargs)


def test_remote_lora_is_read_first_and_preserved(tmp_path: Path):
    rm, db = _manager(tmp_path)
    try:
        node = rm.iface.add(REMOTE_ID)
        res = _switch(rm, preset="MEDIUM_FAST")
        assert res["ok"] is True
        kinds = node.kinds()
        assert kinds[:2] == ["read_lora", "read_device"]
        assert not any(k.startswith("read_") for k in kinds[2:])
        assert kinds[-1] == "commit_edit_settings"
        lora = node.written("set_lora").set_config.lora
        for field in ("region", "tx_enabled", "hop_limit", "tx_power", "sx126x_rx_boosted_gain"):
            assert getattr(lora, field) == getattr(node.remote.lora, field)
        assert lora.use_preset is True
        assert lora.modem_preset == config_pb2.Config.LoRaConfig.ModemPreset.MEDIUM_FAST
        assert lora.channel_num == create_default_blueprint().channel_num
    finally:
        db.close()


@pytest.mark.parametrize("case", ["timeout", "nak", "region_unset", "tx_disabled"])
def test_unreadable_or_incomplete_lora_config_writes_nothing(tmp_path: Path, case):
    rm, db = _manager(tmp_path)
    try:
        node = rm.iface.add(REMOTE_ID, {"read_lora": case} if case in ("timeout", "nak") else None)
        if case == "region_unset":
            node.remote.lora.region = 0
        if case == "tx_disabled":
            node.remote.lora.tx_enabled = False
        res = _switch(rm)
        assert res["ok"] is False
        assert res["results"][0]["ok"] is False
        assert node.writes() == []
    finally:
        db.close()


def test_mode_b_sets_local_only_without_clearing_device_fields(tmp_path: Path):
    rm, db = _manager(tmp_path)
    try:
        node = rm.iface.add(REMOTE_ID)
        assert _switch(rm)["ok"] is True
        assert node.kinds().index("read_device") < node.kinds().index("set_device")
        device = node.written("set_device").set_config.device
        assert device.rebroadcast_mode == REBROADCAST.LOCAL_ONLY
        assert device.role == node.remote.device.role
        assert device.node_info_broadcast_secs == 3600
        assert device.led_heartbeat_disabled is True
    finally:
        db.close()


def test_mode_b_keeps_profile_rebroadcast_none(tmp_path: Path):
    bp = create_default_blueprint()
    profile = bp.profiles["mobile_gps"]
    profile.bound_node_id = REMOTE_ID
    profile.secure_rebroadcast_mode = "NONE"
    rm, db = _manager(tmp_path, bp)
    try:
        node = rm.iface.add(REMOTE_ID)
        assert _switch(rm)["ok"] is True
        assert node.written("set_device").set_config.device.rebroadcast_mode == REBROADCAST.NONE
    finally:
        db.close()


def test_mode_b_aead_is_applied_or_refused(tmp_path: Path):
    rm, db = _manager(tmp_path)
    try:
        node = rm.iface.add(REMOTE_ID)
        res = _switch(rm, use_aead=True)
        if AEAD_SUPPORTED:
            assert res["ok"] is True
            primary = next(m.set_channel for m in node.writes() if m.HasField("set_channel") and m.set_channel.index == 0)
            assert primary.settings.use_aead is True
            assert primary.settings.name == "Convoy"
            assert primary.settings.psk == b"k" * 32
            assert primary.role == channel_pb2.Channel.Role.PRIMARY
        else:
            assert res["ok"] is False
            assert "use_aead" in res["results"][0]["error"]
            assert node.writes() == []
    finally:
        db.close()


@pytest.mark.parametrize("action", ["timeout", "nak", "implicit"])
def test_unconfirmed_staged_write_fails_without_commit(tmp_path: Path, action):
    rm, db = _manager(tmp_path)
    try:
        node = rm.iface.add(REMOTE_ID, {"set_device": action})
        res = _switch(rm)
        assert res["ok"] is False
        assert "commit_edit_settings" not in node.kinds()
    finally:
        db.close()


def test_missing_commit_ack_is_unconfirmed(tmp_path: Path):
    rm, db = _manager(tmp_path)
    try:
        rm.iface.add(REMOTE_ID, {"commit_edit_settings": "timeout"})
        res = _switch(rm)
        assert res["ok"] is False
        assert "unconfirmed" in res["results"][0]["error"]
    finally:
        db.close()


def test_implicit_ack_followed_by_remote_ack_succeeds(tmp_path: Path):
    rm, db = _manager(tmp_path)
    try:
        rm.iface.add(REMOTE_ID, {"set_lora": "implicit_then_ack"})
        assert _switch(rm)["ok"] is True
    finally:
        db.close()


def test_local_write_notes_are_a_failure(tmp_path: Path, monkeypatch):
    rm, db = _manager(tmp_path)
    try:
        monkeypatch.setattr(rm, "_apply_config_to_node", lambda node, patch, notes: notes.append("Commit note: boom"))
        res = rm.mode_switch(target="local", mode="offgrid_secure")
        assert res["ok"] is False
        assert "boom" in res["results"][0]["error"]
    finally:
        db.close()


@pytest.mark.parametrize("outcome", ["total_failure", "partial_failure", "success"])
def test_api_saves_fleet_mode_only_on_full_success(tmp_path: Path, outcome):
    app = create_app(data_dir=tmp_path)
    with TestClient(app) as client:
        iface = FakeIface()
        app.state.radio.iface = iface
        app.state.radio.transport = "serial"
        bad = {"set_lora": "timeout"}
        iface.add(REMOTE_ID, bad if outcome == "total_failure" else None)
        iface.add("!cccc0003", bad if outcome != "success" else None)
        before = client.get("/api/blueprint").json()["blueprint"]
        # Mode A, so use_aead=True is accepted even when the SDK cannot set it.
        app.state.blueprint_holder["bp"].mode = "offgrid_secure"

        resp = client.post("/api/mode-switch", json={
            "target": "ota_fleet",
            "mode": "public_convoy",
            "preset": "MEDIUM_FAST",
            "use_aead": True,
            "node_ids": [REMOTE_ID, "!cccc0003"],
        })
        assert resp.status_code == 200
        body = resp.json()
        expected = {
            "total_failure": [False, False],
            "partial_failure": [True, False],
            "success": [True, True],
        }[outcome]
        assert [r["ok"] for r in body["results"]] == expected
        assert body["ok"] is all(expected)
        assert body["partial"] is (outcome == "partial_failure")

        held = app.state.blueprint_holder["bp"]
        saved = client.get("/api/blueprint").json()["blueprint"]
        if outcome == "success":
            assert (held.mode, held.public_preset, held.use_aead) == ("public_convoy", "MEDIUM_FAST", True)
            assert saved["public_preset"] == "MEDIUM_FAST"
        else:
            assert (held.mode, held.public_preset, held.use_aead) == (
                "offgrid_secure", before["public_preset"], before["use_aead"],
            )
            assert saved["public_preset"] == before["public_preset"]
            assert saved["use_aead"] == before["use_aead"]
