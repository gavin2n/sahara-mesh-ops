"""Mode switch tests against a real MeshInterface with a fake radio behind _sendToRadioImpl."""
from __future__ import annotations

import base64
import logging
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from meshtastic.mesh_interface import MeshInterface
from meshtastic.protobuf import admin_pb2, channel_pb2, config_pb2, mesh_pb2, portnums_pb2

from app import mesh_service
from app.database import MeshDatabase
from app.main import create_app
from app.mesh_service import RadioManager
from app.profiles import create_default_blueprint

LOCAL = 0xAAAA0001
REMOTE = 0xBBBB0002
REMOTE_ID = "!bbbb0002"
ROLE = config_pb2.Config.DeviceConfig.Role
REBROADCAST = config_pb2.Config.DeviceConfig.RebroadcastMode
PRESET = config_pb2.Config.LoRaConfig.ModemPreset


def _node_state(role: str = "CLIENT", rebroadcast: str = "ALL") -> dict:
    lora = config_pb2.Config.LoRaConfig(
        region=config_pb2.Config.LoRaConfig.RegionCode.Value("US"),
        tx_enabled=True,
        hop_limit=5,
        tx_power=17,
        ignore_mqtt=True,
        config_ok_to_mqtt=True,
        use_preset=True,
        modem_preset=PRESET.Value("LONG_FAST"),
        channel_num=3,
    )
    device = config_pb2.Config.DeviceConfig(
        role=ROLE.Value(role),
        rebroadcast_mode=REBROADCAST.Value(rebroadcast),
        node_info_broadcast_secs=7200,
    )
    channels = [channel_pb2.Channel(index=i) for i in range(2)]
    channels[0].role = channel_pb2.Channel.Role.PRIMARY
    return {"lora": lora, "device": device, "channels": channels}


class FakeRadio(MeshInterface):
    def __init__(self) -> None:
        super().__init__()
        self.myInfo = mesh_pb2.MyNodeInfo(my_node_num=LOCAL)
        self.nodes = {}
        self.nodesByNum = {LOCAL: {"num": LOCAL, "user": {"id": "!aaaa0001"}}}
        self.localNode.nodeNum = LOCAL
        self.isConnected.set()
        self.state = {REMOTE: _node_state()}
        self.script = {}  # admin variant -> "nak" | "undelivered" | "lossy" | "silent" | "implicit" | "implicit_then_real"
        self.sent = []

    def _sendToRadioImpl(self, toRadio) -> None:
        if not toRadio.HasField("packet"):
            return
        packet = toRadio.packet
        msg = admin_pb2.AdminMessage()
        msg.ParseFromString(packet.decoded.payload)
        what = msg.WhichOneof("payload_variant")
        self.sent.append((packet.to, what, msg))
        behaviour = self.script.get(what)
        if behaviour == "silent":
            return
        if behaviour == "nak":
            return self._routing(packet, packet.to, mesh_pb2.Routing.Error.NOT_AUTHORIZED)
        # Our own radio reports that nobody answered; "lossy" does so for every first attempt only
        if behaviour == "undelivered" or (behaviour == "lossy" and self.kinds().count(what) % 2):
            return self._routing(packet, LOCAL, mesh_pb2.Routing.Error.MAX_RETRANSMIT)
        if behaviour in ("implicit", "implicit_then_real"):
            self._routing(packet, LOCAL)
            if behaviour == "implicit":
                return
        state = self.state[packet.to]
        reply = admin_pb2.AdminMessage(session_passkey=b"passkey!")
        if what == "get_config_request":
            section = "lora" if msg.get_config_request == admin_pb2.AdminMessage.ConfigType.Value("LORA_CONFIG") else "device"
            getattr(reply.get_config_response, section).CopyFrom(state[section])
        elif what == "get_channel_request":
            reply.get_channel_response.CopyFrom(state["channels"][msg.get_channel_request - 1])
        else:
            if what == "set_config":
                section = msg.set_config.WhichOneof("payload_variant")
                state[section].CopyFrom(getattr(msg.set_config, section))
            elif what == "set_channel":
                state["channels"][msg.set_channel.index].CopyFrom(msg.set_channel)
            return self._routing(packet, packet.to)
        self._reply(packet, packet.to, portnums_pb2.PortNum.ADMIN_APP, reply)

    def _routing(self, request, sender, error=mesh_pb2.Routing.Error.NONE) -> None:
        self._reply(request, sender, portnums_pb2.PortNum.ROUTING_APP, mesh_pb2.Routing(error_reason=error))

    def _reply(self, request, sender, portnum, payload) -> None:
        packet = mesh_pb2.MeshPacket(to=LOCAL, id=request.id ^ 0x5A5A)
        setattr(packet, "from", sender)
        packet.decoded.portnum = portnum
        packet.decoded.request_id = request.id
        packet.decoded.payload = payload.SerializeToString()
        self._handlePacketFromRadio(packet)

    def kinds(self) -> list:
        return [what for _, what, _ in self.sent]


@pytest.fixture
def env(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(mesh_service, "_OTA_ACK_TIMEOUT_SECS", 0.3)
    db = MeshDatabase(db_path=tmp_path / "ms.db", logs_dir=tmp_path / "logs")
    bp = create_default_blueprint()
    radio = FakeRadio()
    rm = RadioManager(db=db, blueprint_getter=lambda: bp)
    rm.iface = radio
    rm.transport = "serial"
    rm.connection_target = "COM_TEST"
    yield rm, radio, bp
    radio.close()
    db.close()


def _switch(rm, mode="offgrid_secure", **kwargs):
    kwargs.setdefault("node_ids", [REMOTE_ID])
    kwargs.setdefault("preset", "MEDIUM_FAST")
    return rm.mode_switch(target="ota_fleet", mode=mode, **kwargs)


def test_remote_switch_preserves_unrelated_settings(env):
    rm, radio, _bp = env
    res = _switch(rm)
    assert res["ok"] is True and res["results"][0]["verified"] is True
    lora = radio.state[REMOTE]["lora"]
    assert lora.region == config_pb2.Config.LoRaConfig.RegionCode.Value("US")
    assert lora.tx_enabled and lora.ignore_mqtt and lora.config_ok_to_mqtt
    assert (lora.hop_limit, lora.tx_power) == (5, 17)
    assert lora.modem_preset == PRESET.Value("MEDIUM_FAST")
    device = radio.state[REMOTE]["device"]
    assert device.role == ROLE.Value("CLIENT")
    assert device.node_info_broadcast_secs == 7200
    assert device.rebroadcast_mode == REBROADCAST.Value("LOCAL_ONLY")
    assert radio.kinds()[-1] == "commit_edit_settings"


def test_public_mode_restores_rebroadcast_all(env):
    rm, radio, _bp = env
    radio.state[REMOTE] = _node_state(rebroadcast="LOCAL_ONLY")
    assert _switch(rm, mode="public_convoy", preset="LONG_FAST")["ok"] is True
    assert radio.state[REMOTE]["device"].rebroadcast_mode == REBROADCAST.Value("ALL")


@pytest.mark.parametrize("bound", [False, True])
def test_none_tracker_stays_none(env, bound):
    rm, radio, bp = env
    radio.state[REMOTE] = _node_state(role="TAK_TRACKER", rebroadcast="NONE")
    if bound:
        profile = bp.profiles["mobile_gps"]
        profile.bound_node_id = REMOTE_ID
        profile.role = "TAK_TRACKER"
    assert _switch(rm)["ok"] is True
    assert radio.state[REMOTE]["device"].rebroadcast_mode == REBROADCAST.Value("NONE")


@pytest.mark.parametrize("behaviour", ["nak", "silent"])
def test_failed_read_sends_no_writes(env, behaviour):
    rm, radio, _bp = env
    radio.script["get_config_request"] = behaviour
    res = _switch(rm)
    assert res["ok"] is False and res["failed_node_ids"] == [REMOTE_ID]
    assert set(radio.kinds()) == {"get_config_request"}


def test_write_nak_sends_no_commit(env):
    rm, radio, _bp = env
    radio.script["set_config"] = "nak"
    res = _switch(rm)
    assert res["ok"] is False and "not committed" in res["results"][0]["error"]
    assert "commit_edit_settings" not in radio.kinds()


def test_lost_messages_are_retried(env):
    rm, radio, _bp = env
    for kind in ("get_config_request", "get_channel_request", "begin_edit_settings", "set_config", "set_channel"):
        radio.script[kind] = "lossy"
    assert _switch(rm)["ok"] is True
    assert radio.state[REMOTE]["lora"].modem_preset == PRESET.Value("MEDIUM_FAST")
    assert radio.kinds().count("begin_edit_settings") == 2
    assert radio.kinds().count("commit_edit_settings") == 1


def test_undelivered_retries_are_bounded(env):
    rm, radio, _bp = env
    radio.script["get_config_request"] = "undelivered"
    res = _switch(rm)
    assert res["ok"] is False and "MAX_RETRANSMIT" in res["results"][0]["error"]
    assert radio.kinds() == ["get_config_request"] * mesh_service._OTA_ATTEMPTS


def test_refusal_is_not_retried(env):
    rm, radio, _bp = env
    radio.script["begin_edit_settings"] = "nak"
    assert _switch(rm)["ok"] is False
    assert radio.kinds().count("begin_edit_settings") == 1


def test_undelivered_commit_is_uncertain_and_not_resent(env):
    rm, radio, _bp = env
    radio.script["commit_edit_settings"] = "undelivered"
    res = _switch(rm)
    assert res["ok"] is False and res["results"][0]["uncertain"] is True
    assert radio.kinds().count("commit_edit_settings") == 1


def test_implicit_ack_alone_fails(env):
    rm, radio, _bp = env
    radio.script["begin_edit_settings"] = "implicit"
    assert _switch(rm)["ok"] is False
    assert "commit_edit_settings" not in radio.kinds()


def test_implicit_then_real_ack_succeeds(env):
    rm, radio, _bp = env
    for kind in ("get_config_request", "begin_edit_settings", "set_config", "commit_edit_settings"):
        radio.script[kind] = "implicit_then_real"
    assert _switch(rm)["ok"] is True


def test_commit_timeout_is_uncertain(env):
    rm, radio, _bp = env
    radio.script["commit_edit_settings"] = "silent"
    res = _switch(rm)
    assert res["ok"] is False and res["results"][0]["uncertain"] is True
    assert radio.kinds().count("commit_edit_settings") == 1


def test_disconnect_mid_wait_returns_promptly(env, monkeypatch):
    rm, radio, _bp = env
    monkeypatch.setattr(mesh_service, "_OTA_ACK_TIMEOUT_SECS", 30.0)
    radio.script["get_config_request"] = "silent"
    timer = threading.Timer(0.3, radio.isConnected.clear)
    timer.start()
    started = time.monotonic()
    res = _switch(rm)
    timer.join()
    assert res["ok"] is False
    assert time.monotonic() - started < 5


def test_remotes_run_first_and_local_id_maps_to_local(env, monkeypatch):
    rm, _radio, _bp = env
    order = []
    monkeypatch.setattr(rm, "_switch_remote_mode", lambda _i, dest, _bp, _m: order.append(dest) or {"ok": True})
    monkeypatch.setattr(rm, "_switch_local_mode", lambda _bp, _m: order.append("^local") or {"ok": True})
    res = _switch(rm, node_ids=["!aaaa0001", REMOTE_ID, REMOTE_ID, "^local"])
    assert order == [REMOTE_ID, "^local"]
    assert res["ok"] is True


def test_failed_remote_skips_local(env, monkeypatch):
    rm, radio, _bp = env
    radio.script["get_config_request"] = "nak"
    monkeypatch.setattr(rm, "_switch_local_mode", lambda *_a: pytest.fail("local must not be switched"))
    res = _switch(rm, node_ids=["^local", REMOTE_ID])
    assert res["failed_node_ids"] == [REMOTE_ID, "^local"]
    assert res["results"][1]["skipped"] is True


def test_empty_target_list_errors(env):
    rm, _radio, _bp = env
    with pytest.raises(RuntimeError, match="no target"):
        _switch(rm, node_ids=None)
    assert rm.get_ops_state()["status"] == "error"


def test_requested_aead_is_reported_not_applied(env):
    rm, radio, _bp = env
    res = _switch(rm, use_aead=True)
    assert res["ok"] is True and res["aead_applied"] is False
    assert [m.set_channel.index for _, what, m in radio.sent if what == "set_channel"] == [1]
    assert rm.get_ops_state()["status"] == "warn"


def _loaded_local_node(radio):
    node = radio.localNode
    state = _node_state()
    node.localConfig.lora.CopyFrom(state["lora"])
    node.localConfig.device.CopyFrom(state["device"])
    node.channels = state["channels"]


def test_serial_switch_fails_when_reread_does_not_match(env, monkeypatch):
    rm, radio, _bp = env
    _loaded_local_node(radio)
    monkeypatch.setattr(rm, "_apply_config_to_node", lambda *_a, **_k: None)
    monkeypatch.setattr(rm, "_reread_and_heal", lambda *_a, **_k: [])
    monkeypatch.setattr(rm, "export_current_config", lambda: {})
    res = rm.mode_switch(target="local", mode="offgrid_secure")
    assert res["ok"] is False and "did not keep" in res["results"][0]["error"]


def test_reopen_does_not_reconnect_after_user_disconnect(env, monkeypatch):
    rm, _radio, _bp = env
    monkeypatch.setattr(rm, "iface", None)
    monkeypatch.setattr("app.mesh_service.time.sleep", lambda _s: rm.disconnect(silent=True))
    monkeypatch.setattr(
        "meshtastic.serial_interface.SerialInterface", lambda **_k: pytest.fail("must not reconnect")
    )
    with pytest.raises(RuntimeError, match="cancelled"):
        rm._reopen_iface()


class PingRadio(FakeRadio):
    """Answers convoy pings with routing ACKs from scripted senders; telemetry requests get no reply."""

    def __init__(self, acks, noise: int = 0) -> None:
        super().__init__()
        self.acks = acks  # [(sender, error)]
        self.noise = noise

    def _sendToRadioImpl(self, toRadio) -> None:
        if not toRadio.HasField("packet"):
            return
        packet = toRadio.packet
        if packet.decoded.portnum != portnums_pb2.PortNum.TEXT_MESSAGE_APP:
            return
        for sender, error in self.acks:
            self._routing(packet, sender, error)
        for i in range(self.noise):
            other = mesh_pb2.MeshPacket(to=LOCAL, id=1000 + i)
            setattr(other, "from", REMOTE + 1)
            other.decoded.portnum = portnums_pb2.PortNum.PRIVATE_APP
            other.decoded.payload = b"x"
            self._handlePacketFromRadio(other)


_NONE = mesh_pb2.Routing.Error.NONE
_NAK = mesh_pb2.Routing.Error.MAX_RETRANSMIT


@pytest.mark.parametrize(
    "acks,noise,ok,error",
    [
        ([(LOCAL, _NONE)], 0, False, "RELAY_ONLY"),
        ([(LOCAL, _NONE), (REMOTE, _NONE)], 0, True, "NONE"),
        ([(REMOTE, _NONE), (LOCAL, _NONE)], 0, True, "NONE"),
        ([(REMOTE + 1, _NONE)], 0, False, "RELAY_ONLY"),
        ([(REMOTE, _NAK)], 0, False, "MAX_RETRANSMIT"),
        ([(REMOTE, _NONE)], 90, True, "NONE"),
        ([], 0, False, "TIMEOUT"),
    ],
)
def test_exercise_counts_only_the_destinations_ack(env, monkeypatch, acks, noise, ok, error):
    rm, _radio, _bp = env
    monkeypatch.setattr(mesh_service, "_EXERCISE_GAP_SECS", 0.05)
    monkeypatch.setattr(mesh_service, "_EXERCISE_COLLECT_SECS", 1.5)
    radio = PingRadio(acks, noise)
    rm.iface = radio
    rm._ensure_pubsub()
    try:
        started = time.monotonic()
        res = rm.run_convoy_exercise([REMOTE_ID])
        assert time.monotonic() - started < 10
    finally:
        radio.close()
    target = res["targets"][0]
    assert (target["ack_ok"], target["ack_error"]) == (ok, error)


def test_abandoned_operation_cannot_touch_a_new_link(env, monkeypatch):
    rm, _radio, _bp = env
    monkeypatch.setattr(mesh_service, "_CANCEL_WAIT_SECS", 0.2)
    entered, release = threading.Event(), threading.Event()
    errors = []

    def hung() -> None:
        try:
            with rm.operation("Provision"):
                rm._begin_op("provision", "Old", [("one", "One")])
                entered.set()
                release.wait(10)
                rm._step_done("one", "done", "late")
                rm._finish_op("success", "late")
                rm._require_link()
        except RuntimeError as exc:
            errors.append(exc)

    thread = threading.Thread(target=hung)
    thread.start()
    assert entered.wait(5)
    with pytest.raises(mesh_service.RadioBusy):
        rm.factory_reset()
    rm.disconnect()
    second = FakeRadio()
    rm.iface, rm.transport = second, "serial"
    with rm.operation("Audit"):
        rm._begin_op("audit", "New", [("one", "One")])
        release.set()
        thread.join(5)
        state = rm.get_ops_state()
        assert state["title"] == "New" and state["status"] == "running"
    assert len(errors) == 1 and isinstance(errors[0], mesh_service.OperationCancelled)
    assert second.sent == []
    second.close()


def _test_key(marker: bytes, start: int) -> bytes:
    return marker + bytes(range(start, start + 32 - len(marker)))


# Printable markers with quotes, spaces, commas and braces survive every escaped rendering
PSK = _test_key(b"Zq7' \"{x}, Wv9", 200)
PRIVATE_KEY = _test_key(b"Jm4\" '}{, Hn6", 150)


def _assert_no_keys(text: str) -> None:
    for marker in ("Zq7", "Wv9", "Jm4", "Hn6"):
        assert marker not in text
    for key in (PSK, PRIVATE_KEY):
        assert base64.b64encode(key).decode() not in text
        assert key.hex() not in text
        assert key.hex(" ") not in text


def test_sdk_debug_log_has_no_keys(env):
    rm, radio, _bp = env
    rm._attach_sdk_logging()
    try:
        reply = admin_pb2.AdminMessage(session_passkey=b"passkey!")
        reply.get_channel_response.CopyFrom(
            channel_pb2.Channel(index=0, settings=channel_pb2.ChannelSettings(psk=PSK))
        )
        packet = mesh_pb2.MeshPacket(to=LOCAL, id=99)
        setattr(packet, "from", REMOTE)
        packet.decoded.portnum = portnums_pb2.PortNum.ADMIN_APP
        packet.decoded.payload = reply.SerializeToString()
        radio._handlePacketFromRadio(packet)

        security = config_pb2.Config.SecurityConfig(private_key=PRIVATE_KEY)
        from_radio = mesh_pb2.FromRadio(config=config_pb2.Config(security=security)).SerializeToString()
        radio._handleFromRadio(from_radio)

        logging.getLogger("meshtastic.ble_interface").debug(f"FROMRADIO read: {from_radio.hex()}")
        logging.getLogger("meshtastic.stream_interface").debug(f"sending header:{b'xx'!r} b:{from_radio!r}")

        rm._begin_op("test", "Test", [("one", "One")])
        rm._step_start("one", f"psk={base64.b64encode(PSK).decode()}")
        rm._step_done("one", "done", f"private_key: {PRIVATE_KEY!r}")
    finally:
        rm._detach_sdk_logging()

    text = rm.format_ops_log_text()
    assert "Received from radio" in text and "FROMRADIO read" in text
    _assert_no_keys(text)
    _assert_no_keys(str(rm.get_ops_state()))


def test_admin_packet_is_not_stored_with_keys(env, tmp_path: Path):
    rm, _radio, _bp = env
    events = []
    rm.set_event_callback(events.append)
    raw = admin_pb2.AdminMessage()
    raw.get_channel_response.settings.psk = PSK
    decoded = {
        "portnum": "ADMIN_APP",
        "payload": raw.SerializeToString(),
        "requestId": 7,
        "admin": {"getChannelResponse": {"settings": {"psk": base64.b64encode(PSK).decode()}}, "raw": raw},
    }
    rm._on_receive({"from": REMOTE, "fromId": REMOTE_ID, "toId": "!aaaa0001", "id": 1, "decoded": decoded})

    rows = rm.db.get_packets()
    assert len(rows) == 1 and "get_channel_response" in rows[0]["payload_json"]
    jsonl = next((tmp_path / "logs").glob("packets_*.jsonl")).read_text(encoding="utf-8")
    assert any(e["type"] == "packet" for e in events)
    for text in (str(rows), jsonl, rm.db.export_packets_csv(), str(events)):
        _assert_no_keys(text)
    assert decoded["admin"]["raw"].get_channel_response.settings.psk == PSK


def test_api_persists_mode_only_on_full_success(tmp_path: Path, monkeypatch):
    app = create_app(start_demo=True, data_dir=tmp_path)
    with TestClient(app) as client:

        def saved():
            bp = client.get("/api/blueprint").json()["blueprint"]
            return bp["mode"], bp["secure_preset"], bp["use_aead"]

        before = saved()
        body = {"target": "ota_fleet", "mode": "offgrid_secure", "preset": "MEDIUM_FAST", "use_aead": True}
        res = client.post("/api/mode-switch", json={**body, "node_ids": ["!00000000"]}).json()
        assert res["ok"] is False and res["blueprint_saved"] is False
        assert saved() == before

        res = client.post("/api/mode-switch", json=body).json()
        assert res["ok"] is True and res["blueprint_saved"] is True
        assert res["blueprint_mode"] == "offgrid_secure"
        assert saved() == ("offgrid_secure", "MEDIUM_FAST", True)

        monkeypatch.setattr(
            RadioManager, "mode_switch", lambda self, **_k: {"ok": True, "aead_applied": False, "results": []}
        )
        client.post("/api/mode-switch", json={**body, "use_aead": False})
        client.post("/api/mode-switch", json=body)
        assert saved()[2] is False
