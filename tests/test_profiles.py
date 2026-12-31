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

    t114 = build_desired_config(bp, "veh2_t114", mode="public_convoy")
    assert t114["device"]["role"] == "CLIENT"

    tag = build_desired_config(bp, "scout_tag", mode="offgrid_secure")
    assert tag["device"]["role"] == "CLIENT_MUTE"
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


def test_v4_wifi_config_and_audit():
    bp = create_default_blueprint()

    # Default: Wi-Fi OFF, credentials omitted
    v4_off = build_desired_config(bp, "lead_v4")
    assert v4_off["network"] == {"wifi_enabled": False}
    assert "wifi_ssid" not in v4_off["network"]
    assert "wifi_psk" not in v4_off["network"]

    # Wi-Fi ON with blank creds: MUST omit wifi_ssid and wifi_psk
    v4_on_blank = build_desired_config(bp, "lead_v4", v4_wifi_enabled=True, v4_wifi_ssid="  ", v4_wifi_psk="")
    assert v4_on_blank["network"] == {"wifi_enabled": True}
    assert "wifi_ssid" not in v4_on_blank["network"]
    assert "wifi_psk" not in v4_on_blank["network"]

    # Wi-Fi ON with explicit creds: includes both
    v4_on_creds = build_desired_config(bp, "lead_v4", v4_wifi_enabled=True, v4_wifi_ssid="SaharaCamp", v4_wifi_psk="dune2027")
    assert v4_on_creds["network"] == {
        "wifi_enabled": True,
        "wifi_ssid": "SaharaCamp",
        "wifi_psk": "dune2027",
    }

    # Non-V4 profile ignores V4 Wi-Fi overrides
    t114 = build_desired_config(bp, "veh2_t114", v4_wifi_enabled=True, v4_wifi_ssid="SaharaCamp", v4_wifi_psk="dune2027")
    assert t114["network"] == {"wifi_enabled": False}

    # Audit state 1: exp OFF, act OFF -> pass
    a1 = audit_node_config(v4_off, bp, "lead_v4")
    c1 = next(c for c in a1["checks"] if c["key"] == "v4_wifi")
    assert c1["status"] == "pass"

    # Audit state 2: exp OFF, act ON -> warn
    a2 = audit_node_config(v4_on_creds, bp, "lead_v4")
    c2 = next(c for c in a2["checks"] if c["key"] == "v4_wifi")
    assert c2["status"] == "warn"

    # Audit state 3: exp ON (SaharaCamp) -> fail when OFF, warn when SSID mismatch, pass when match/blank
    bp.v4_wifi_enabled = True
    bp.v4_wifi_ssid = "SaharaCamp"
    a3 = audit_node_config(v4_off, bp, "lead_v4")
    assert next(c for c in a3["checks"] if c["key"] == "v4_wifi")["status"] == "fail"

    wrong_ssid = build_desired_config(bp, "lead_v4", v4_wifi_enabled=True, v4_wifi_ssid="OtherNet", v4_wifi_psk="x")
    a4 = audit_node_config(wrong_ssid, bp, "lead_v4")
    assert next(c for c in a4["checks"] if c["key"] == "v4_wifi")["status"] == "warn"

    a5 = audit_node_config(v4_on_creds, bp, "lead_v4")
    assert next(c for c in a5["checks"] if c["key"] == "v4_wifi")["status"] == "pass"

    # Actual SSID empty while blueprint has SSID -> still pass (keeps saved credential / non-exported)
    a6 = audit_node_config(v4_on_blank, bp, "lead_v4")
    assert next(c for c in a6["checks"] if c["key"] == "v4_wifi")["status"] == "pass"



def test_psk_fingerprints_and_diff_config_for_rewrite():
    import base64
    from app.profiles import diff_config_for_rewrite, psk_fingerprint

    bp = create_default_blueprint()
    desired = build_desired_config(bp, "veh2_t114", mode="public_convoy")

    # Fingerprints surfaced on ch0_private and ch1_public
    a_ok = audit_node_config(desired, bp, "veh2_t114", mode="public_convoy")
    c0_ok = next(c for c in a_ok["checks"] if c["key"] == "ch0_private")
    c1_ok = next(c for c in a_ok["checks"] if c["key"] == "ch1_public")
    assert psk_fingerprint(bp.convoy_psk) in c0_ok["expected"]
    assert psk_fingerprint(bp.convoy_psk) in c0_ok["actual"]
    assert psk_fingerprint(bp.public_psk or "AQ==") in c1_ok["expected"]

    # Different 32B PSK fails ch0_private with explicit mismatch guidance
    wrong_psk = base64.b64encode(b"\x42" * 32).decode("ascii")
    mismatched = build_desired_config(bp, "veh2_t114", mode="public_convoy")
    mismatched["channels"][0]["settings"]["psk"] = wrong_psk
    a_bad = audit_node_config(mismatched, bp, "veh2_t114", mode="public_convoy")
    c0_bad = next(c for c in a_bad["checks"] if c["key"] == "ch0_private")
    assert c0_bad["status"] == "fail"
    assert "DIFFERS" in c0_bad["note"]
    assert psk_fingerprint(wrong_psk) in c0_bad["actual"]

    # diff_config_for_rewrite ignores protobuf-omitted defaults (None vs False/0)
    actual_same = build_desired_config(bp, "veh2_t114", mode="public_convoy")
    actual_same["lora"]["override_duty_cycle"] = None
    actual_same["channels"][1]["settings"]["module_settings"]["position_precision"] = None
    assert diff_config_for_rewrite(desired, actual_same) == {}

    # diff_config_for_rewrite flags only the sections the radio failed to persist
    actual_partial = build_desired_config(bp, "veh2_t114", mode="public_convoy")
    actual_partial["device"]["role"] = "TAK"
    actual_partial["bluetooth"]["mode"] = "RANDOM_PIN"
    actual_partial["channels"][1]["settings"]["name"] = ""
    patch = diff_config_for_rewrite(desired, actual_partial)
    assert set(patch.keys()) == {"device", "bluetooth", "channels"}
    assert [c["index"] for c in patch["channels"]] == [1]


def test_device_catalog_detection_and_all_hw_role_combinations_audit():
    from app.device_catalog import (
        HARDWARE_PRESETS,
        ROLE_PRESETS,
        compose_node_profile,
        detect_hardware_class,
    )

    cases = [
        ("HELTEC_V4", "pa_base", True),
        ("STATION_G2", "pa_base", True),
        ("TBEAM", "gps_handheld", True),
        ("T_ECHO", "gps_handheld", True),
        ("HELTEC_MESH_NODE_T114", "gps_handheld", True),
        ("WISMESH_POCKET", "gps_handheld", True),
        ("HELTEC_MESH_POCKET", "no_gps", True),
        ("TLORA_V2_1_1P6", "no_gps", True),
        ("T3S3", "no_gps", True),
        ("WISMESH_TAG", "compact_tracker", True),
        ("TRACKER_T1000_E", "compact_tracker", True),
        ("UNKNOWN_BOARD", "gps_handheld", False),
    ]
    for hw_model, want_class, want_detected in cases:
        res = detect_hardware_class(hw_model)
        assert res["hardware_class"] == want_class, f"{hw_model} -> {res}"
        assert res["detected"] is want_detected, f"{hw_model} -> {res}"

    bp = create_default_blueprint()
    for hw_key in HARDWARE_PRESETS:
        for rp_key in ROLE_PRESETS:
            pkey = f"{hw_key}__{rp_key}"
            prof = compose_node_profile(key=pkey, hardware_class=hw_key, role_preset=rp_key)
            bp.profiles[pkey] = prof
            for mode in ("public_convoy", "offgrid_secure"):
                cfg = build_desired_config(bp, pkey, mode=mode)
                audit = audit_node_config(cfg, bp, pkey, mode=mode)
                assert audit["failed"] == 0, f"{pkey} failed in {mode}: {audit['checks']}"
                assert audit["ready"] is True

    # Spot-check key tuning defaults
    pa = compose_node_profile("pa_test", "pa_base")
    assert pa.tx_power == 22 and pa.store_forward_server is True
    gps = compose_node_profile("gps_test", "gps_handheld")
    assert gps.tx_power == 0 and gps.has_gps is True and gps.gps_mode == "ENABLED"
    nogps = compose_node_profile("nogps_test", "no_gps")
    assert nogps.has_gps is False and nogps.gps_mode == "NOT_PRESENT" and nogps.role == "CLIENT_MUTE"
    tag = compose_node_profile("tag_test", "compact_tracker")
    assert tag.rx_boosted_gain is False and tag.rebroadcast_mode == "NONE" and tag.screen_on_secs == 0
    rl = compose_node_profile("rl_test", "solar_relay", "router_late")
    assert rl.role == "ROUTER_LATE"

    # Strict BLE PIN fail on compact_tracker and solar_relay
    for strict_key in ("tag_test", "rl_test"):
        p_strict = compose_node_profile(strict_key, "compact_tracker" if strict_key == "tag_test" else "solar_relay")
        bp.profiles[strict_key] = p_strict
        bad_pin_cfg = build_desired_config(bp, strict_key, mode="public_convoy")
        bad_pin_cfg["bluetooth"]["fixed_pin"] = 123456
        a = audit_node_config(bad_pin_cfg, bp, strict_key, mode="public_convoy")
        assert next(c for c in a["checks"] if c["key"] == "ble_pin")["status"] == "fail"
