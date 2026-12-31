"""Tests for Sahara 5-radio fleet profiles, 2.8 config builder, QR ChannelSet URL, and auditor."""
from app.profiles import (
    audit_node_config,
    build_desired_config,
    create_default_blueprint,
    encode_channel_url,
)


def test_all_five_profiles_pass_audit_in_both_modes():
    bp = create_default_blueprint()
    expected_keys = {"lead_v4", "veh2_t114", "veh3_t114", "nav_pocket", "scout_tag"}
    assert set(bp.profiles.keys()) == expected_keys

    for mode in ("public_convoy", "offgrid_secure"):
        for key in expected_keys:
            cfg = build_desired_config(bp, key, mode=mode)
            audit = audit_node_config(cfg, bp, key, mode=mode)
            assert audit["failed"] == 0, f"{key} failed in {mode}: {audit['checks']}"
            assert audit["ready"] is True


def test_hardware_specific_rules_and_audit_catches_28_gotchas():
    bp = create_default_blueprint()
    v4 = build_desired_config(bp, "lead_v4", mode="public_convoy")
    assert v4["device"]["role"] == "CLIENT_BASE"
    assert v4["modules"]["store_forward"]["is_server"] is True
    assert v4["lora"]["tx_power"] == 22

    pocket = build_desired_config(bp, "nav_pocket", mode="public_convoy")
    assert pocket["position"]["gps_mode"] == "NOT_PRESENT"
    assert pocket["device"]["role"] == "CLIENT_MUTE"

    tag = build_desired_config(bp, "scout_tag", mode="offgrid_secure")
    assert tag["device"]["role"] == "TAK_TRACKER"
    assert tag["device"]["rebroadcast_mode"] == "NONE"
    assert tag["lora"]["sx126x_rx_boosted_gain"] is False
    assert tag["bluetooth"]["fixed_pin"] != 123456

    # Deliberately introduce 2.8 gotchas and verify audit fails
    broken = build_desired_config(bp, "veh2_t114", mode="public_convoy")
    broken["lora"]["region"] = "UNSET"
    broken["modules"]["telemetry"]["device_telemetry_enabled"] = False
    broken["channels"][1]["settings"]["module_settings"]["position_precision"] = 15
    audit = audit_node_config(broken, bp, "veh2_t114", mode="public_convoy")
    failed_keys = {c["key"] for c in audit["checks"] if c["status"] == "fail"}
    assert {"region", "device_telemetry", "ch1_public"}.issubset(failed_keys)


def test_channel_url_roundtrip():
    import base64
    from meshtastic.protobuf import apponly_pb2

    bp = create_default_blueprint()
    url_pub = encode_channel_url(bp, mode="public_convoy", include_public=True)
    assert url_pub.startswith("https://meshtastic.org/e/#")
    raw_b64 = url_pub.split("#", 1)[1]
    padded = raw_b64 + "=" * (-len(raw_b64) % 4)
    cs = apponly_pb2.ChannelSet()
    cs.ParseFromString(base64.urlsafe_b64decode(padded))
    assert len(cs.settings) == 2
    assert cs.settings[0].name == bp.convoy_channel_name
    assert cs.settings[0].module_settings.position_precision == 32
    assert cs.settings[1].module_settings.position_precision == 0
    assert cs.lora_config.channel_num == 1

    url_sec = encode_channel_url(bp, mode="offgrid_secure", include_public=False)
    raw_sec = url_sec.split("#", 1)[1]
    cs_sec = apponly_pb2.ChannelSet()
    cs_sec.ParseFromString(base64.urlsafe_b64decode(raw_sec + "=" * (-len(raw_sec) % 4)))
    assert len(cs_sec.settings) == 1
