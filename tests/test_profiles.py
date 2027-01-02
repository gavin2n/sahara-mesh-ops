"""Tests for Convoy Mesh Ops 3-axis Device x Use Case x Region profiles, 2.8 config builder, QR ChannelSet URL, and auditor."""
import base64
import json
from pathlib import Path

import pytest

from app.models import FleetBlueprint
from app.profiles import blueprint_recovery_notice, load_blueprint, save_blueprint
from app.device_catalog import (
    DEVICE_CATALOG,
    HARDWARE_PRESETS,
    REGION_DEFAULTS,
    ROLE_PRESETS,
    USE_CASE_PRESETS,
    compose_node_profile,
    detect_device,
    detect_hardware_class,
    evaluate_compatibility,
)
from app.profiles import (
    apply_profile_tuning,
    audit_node_config,
    build_desired_config,
    create_default_blueprint,
    diff_config_for_rewrite,
    encode_channel_url,
    psk_fingerprint,
)


@pytest.mark.parametrize(
    "field,value",
    [("region", "MARS_1"), ("convoy_psk", "not base64!"), ("public_psk", base64.b64encode(b"x" * 5).decode())],
)
def test_invalid_region_or_psk_is_rejected_and_salvaged(tmp_path: Path, field, value):
    data = create_default_blueprint().model_dump()
    data[field] = value
    with pytest.raises(ValueError) as exc:
        FleetBlueprint.model_validate(data)
    assert value not in str(exc.value)

    target = tmp_path / "fleet_blueprint.json"
    target.write_text(json.dumps(data), encoding="utf-8")
    loaded = load_blueprint(target)
    assert getattr(loaded, field) != value
    assert loaded.fixed_ble_pin == data["fixed_ble_pin"]
    assert "region" in blueprint_recovery_notice(target)


def test_region_and_psk_are_normalised(tmp_path: Path):
    key = bytes(range(224, 256))
    std = base64.b64encode(key).decode()
    data = create_default_blueprint().model_dump()
    for variant in (f"base64:{std}", std.rstrip("="), base64.urlsafe_b64encode(key).decode()):
        data.update(region=" eu_868 ", convoy_psk=variant, public_psk="default")
        target = tmp_path / "fleet_blueprint.json"
        target.write_text(json.dumps(data), encoding="utf-8")
        bp = load_blueprint(target)
        assert (bp.region, bp.convoy_psk, bp.public_psk) == ("EU_868", std, "AQ==")
        assert blueprint_recovery_notice(target) == ""


def test_save_is_atomic(tmp_path: Path, monkeypatch):
    target = tmp_path / "fleet_blueprint.json"
    bp = create_default_blueprint()
    save_blueprint(bp, target)
    assert load_blueprint(target) == bp
    assert [p.name for p in tmp_path.iterdir()] == [target.name]

    before = target.read_bytes()

    def fail(*_args):
        raise OSError("power cut")

    monkeypatch.setattr("app.paths.os.replace", fail)
    with pytest.raises(OSError):
        save_blueprint(create_default_blueprint(), target)
    assert target.read_bytes() == before
    assert [p.name for p in tmp_path.iterdir()] == [target.name]


def test_truncated_blueprint_is_kept(tmp_path: Path):
    target = tmp_path / "fleet_blueprint.json"
    save_blueprint(create_default_blueprint(), target)
    damaged = target.read_bytes()[:200]
    target.write_bytes(damaged)
    assert blueprint_recovery_notice(target) == ""

    load_blueprint(target)
    copies = list(tmp_path.glob("fleet_blueprint.corrupt-*.json"))
    assert len(copies) == 1 and copies[0].read_bytes() == damaged
    assert copies[0].name in blueprint_recovery_notice(target)


def test_unreadable_blueprint_is_not_overwritten(tmp_path: Path, monkeypatch):
    target = tmp_path / "fleet_blueprint.json"
    target.write_text("{}", encoding="utf-8")

    def deny(_self):
        raise PermissionError(13, "denied")

    with monkeypatch.context() as patch:
        patch.setattr(Path, "read_bytes", deny)
        with pytest.raises(OSError):
            load_blueprint(target)
    assert target.read_text(encoding="utf-8") == "{}"


def test_bom_blueprint_loads_with_same_psk(tmp_path: Path):
    target = tmp_path / "fleet_blueprint.json"
    bp = create_default_blueprint()
    target.write_text(bp.model_dump_json(), encoding="utf-8-sig")
    assert load_blueprint(target).convoy_psk == bp.convoy_psk
    assert blueprint_recovery_notice(target) == ""


def test_invalid_field_preserves_keys_and_bindings(tmp_path: Path):
    target = tmp_path / "fleet_blueprint.json"
    bp = create_default_blueprint()
    bp.profiles["lead_base"].bound_node_id = "!11223344"
    data = bp.model_dump()
    data["secure_preset"] = "NOT_A_PRESET"
    data["profiles"]["lead_base"]["long_name"] = "x" * 40
    data["profiles"]["lead_base"]["tx_power"] = "loud"
    del data["profiles"]["lead_base"]["label"]
    target.write_text(json.dumps(data), encoding="utf-8")

    loaded = load_blueprint(target)
    assert loaded.convoy_psk == bp.convoy_psk
    assert loaded.fixed_ble_pin == bp.fixed_ble_pin
    assert loaded.profiles["lead_base"].bound_node_id == "!11223344"
    assert loaded.profiles["lead_base"].long_name == "x" * 24
    assert blueprint_recovery_notice(target)


def test_blank_psk_stays_stable(tmp_path: Path):
    target = tmp_path / "fleet_blueprint.json"
    data = create_default_blueprint().model_dump()
    data["convoy_psk"] = ""
    target.write_text(json.dumps(data), encoding="utf-8")
    first = load_blueprint(target).convoy_psk
    assert first and load_blueprint(target).convoy_psk == first


def test_all_default_profiles_pass_audit_in_both_modes():
    bp = create_default_blueprint()
    expected_generic = {"lead_base", "mobile_gps", "battery_handheld", "standalone_beacon", "camp_solar"}
    assert set(bp.profiles.keys()) == expected_generic

    for mode in ("public_convoy", "offgrid_secure"):
        for key in expected_generic:
            cfg = build_desired_config(bp, key, mode=mode)
            audit = audit_node_config(cfg, bp, key, mode=mode)
            assert audit["failed"] == 0, f"{key} failed in {mode}: {audit['checks']}"
            assert audit["ready"] is True

    bp_sahara = create_default_blueprint(pack="sahara")
    expected_sahara = {"lead_v4", "veh2_t114", "veh3_t114", "nav_pocket", "scout_tag"}
    assert set(bp_sahara.profiles.keys()) == expected_sahara

    for mode in ("public_convoy", "offgrid_secure"):
        for key in expected_sahara:
            cfg = build_desired_config(bp_sahara, key, mode=mode)
            audit = audit_node_config(cfg, bp_sahara, key, mode=mode)
            assert audit["failed"] == 0, f"{key} failed in {mode}: {audit['checks']}"
            assert audit["ready"] is True


def test_hardware_specific_rules_and_audit_catches_28_gotchas():
    bp = create_default_blueprint(pack="sahara")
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

    # Wio Tracker L1 Pro composed with default phone_client + tuned to standalone_tracker
    bp.profiles["wio_l1_pro"] = compose_node_profile(
        key="wio_l1_pro",
        device_id="wio_tracker_l1_pro",
        use_case="phone_client",
        long_name="SC Wio Tracker L1",
        short_name="SCWL",
    )
    wio = build_desired_config(bp, "wio_l1_pro", mode="public_convoy")
    assert wio["device"]["role"] == "CLIENT"
    assert wio["position"]["gps_mode"] == "ENABLED"
    assert wio["lora"]["tx_power"] == 0
    assert wio["lora"]["sx126x_rx_boosted_gain"] is True
    assert wio["display"]["screen_on_secs"] == 60
    assert wio["power"]["is_power_saving"] is False
    assert wio["modules"]["store_forward"]["is_server"] is False

    bp.profiles["wio_l1_pro"] = apply_profile_tuning(
        bp.profiles["wio_l1_pro"],
        use_case="standalone_tracker",
        long_name="SC Wio Scout",
        short_name="SCWS",
    )
    wio_tuned = build_desired_config(bp, "wio_l1_pro", mode="public_convoy")
    assert wio_tuned["device"]["role"] == "CLIENT_MUTE"
    assert wio_tuned["device"]["rebroadcast_mode"] == "NONE"
    assert wio_tuned["owner"] == "SC Wio Scout"
    assert wio_tuned["owner_short"] == "SCWS"
    wio_audit = audit_node_config(wio_tuned, bp, "wio_l1_pro", mode="public_convoy")
    assert wio_audit["failed"] == 0
    assert wio_audit["ready"] is True

    # CLIENT_MUTE + rebroadcast_mode=NONE is audited: drift to ALL triggers warn
    drifted_rb = build_desired_config(bp, "wio_l1_pro", mode="public_convoy")
    drifted_rb["device"]["rebroadcast_mode"] = "ALL"
    rb_audit = audit_node_config(drifted_rb, bp, "wio_l1_pro", mode="public_convoy")
    rb_chk = next(c for c in rb_audit["checks"] if c["key"] == "rebroadcast")
    assert rb_chk["status"] == "warn"

    # Optional V4 GPS pin overrides apply ONLY on heltec_v4, never on station_g2
    v4_pins = build_desired_config(bp, "lead_v4", apply_v4_gps_pins=True)
    assert v4_pins["position"]["rx_gpio"] == 39
    assert v4_pins["position"]["tx_gpio"] == 38
    assert v4_pins["position"]["gps_en_gpio"] == 34

    bp.profiles["g2_test"] = compose_node_profile(key="g2_test", device_id="station_g2", use_case="car_powered")
    g2_pins = build_desired_config(bp, "g2_test", apply_v4_gps_pins=True)
    assert "rx_gpio" not in g2_pins["position"]
    assert "tx_gpio" not in g2_pins["position"]
    assert "gps_en_gpio" not in g2_pins["position"]

    # Deliberately introduce 2.8 gotchas and verify audit fails
    broken = build_desired_config(bp, "veh2_t114", mode="public_convoy")
    broken["lora"]["region"] = "UNSET"
    broken["modules"]["telemetry"]["device_telemetry_enabled"] = False
    broken["channels"][1]["settings"]["module_settings"]["position_precision"] = 15
    audit = audit_node_config(broken, bp, "veh2_t114", mode="public_convoy")
    failed_keys = {c["key"] for c in audit["checks"] if c["status"] == "fail"}
    assert {"region", "device_telemetry", "ch1_public"}.issubset(failed_keys)


def test_channel_url_roundtrip():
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
    bp = create_default_blueprint(pack="sahara")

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

    # Non-Wi-Fi nRF52840 profile ignores Wi-Fi overrides
    t114 = build_desired_config(bp, "veh2_t114", v4_wifi_enabled=True, v4_wifi_ssid="SaharaCamp", v4_wifi_psk="dune2027")
    assert t114["network"] == {"wifi_enabled": False}

    # Generalized per-profile Wi-Fi works on non-lead_v4 Wi-Fi board (lilygo_tbeam)
    tb = compose_node_profile(key="tb_wifi", device_id="lilygo_tbeam", use_case="car_powered")
    tb.wifi_enabled_default = True
    tb.wifi_ssid = "BaseCamp"
    tb.wifi_psk = "camp2027"
    bp.profiles["tb_wifi"] = tb
    tb_cfg = build_desired_config(bp, "tb_wifi")
    assert tb_cfg["network"] == {"wifi_enabled": True, "wifi_ssid": "BaseCamp", "wifi_psk": "camp2027"}
    tb_audit = audit_node_config(tb_cfg, bp, "tb_wifi")
    assert next(c for c in tb_audit["checks"] if c["key"] == "v4_wifi")["status"] == "pass"

    # Audit state 1: exp OFF, act OFF -> pass
    a1 = audit_node_config(v4_off, bp, "lead_v4")
    assert next(c for c in a1["checks"] if c["key"] == "v4_wifi")["status"] == "pass"

    # Audit state 2: exp OFF, act ON -> warn
    a2 = audit_node_config(v4_on_creds, bp, "lead_v4")
    assert next(c for c in a2["checks"] if c["key"] == "v4_wifi")["status"] == "warn"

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
    bp = create_default_blueprint()
    desired = build_desired_config(bp, "mobile_gps", mode="public_convoy")

    # Fingerprints surfaced on ch0_private and ch1_public
    a_ok = audit_node_config(desired, bp, "mobile_gps", mode="public_convoy")
    c0_ok = next(c for c in a_ok["checks"] if c["key"] == "ch0_private")
    c1_ok = next(c for c in a_ok["checks"] if c["key"] == "ch1_public")
    assert psk_fingerprint(bp.convoy_psk) in c0_ok["expected"]
    assert psk_fingerprint(bp.convoy_psk) in c0_ok["actual"]
    assert psk_fingerprint(bp.public_psk or "AQ==") in c1_ok["expected"]

    # Different 32B PSK fails ch0_private with explicit mismatch guidance
    wrong_psk = base64.b64encode(b"\x42" * 32).decode("ascii")
    mismatched = build_desired_config(bp, "mobile_gps", mode="public_convoy")
    mismatched["channels"][0]["settings"]["psk"] = wrong_psk
    a_bad = audit_node_config(mismatched, bp, "mobile_gps", mode="public_convoy")
    c0_bad = next(c for c in a_bad["checks"] if c["key"] == "ch0_private")
    assert c0_bad["status"] == "fail"
    assert "DIFFERS" in c0_bad["note"]
    assert psk_fingerprint(wrong_psk) in c0_bad["actual"]

    # diff_config_for_rewrite ignores protobuf-omitted defaults (None vs False/0)
    actual_same = build_desired_config(bp, "mobile_gps", mode="public_convoy")
    actual_same["lora"]["override_duty_cycle"] = None
    actual_same["channels"][1]["settings"]["module_settings"]["position_precision"] = None
    assert diff_config_for_rewrite(desired, actual_same) == {}

    # diff_config_for_rewrite flags dropped sections incl. power, led_heartbeat_disabled, gps_attempt_time
    actual_partial = build_desired_config(bp, "mobile_gps", mode="public_convoy")
    actual_partial["device"]["role"] = "TAK"
    actual_partial["bluetooth"]["mode"] = "RANDOM_PIN"
    actual_partial["channels"][1]["settings"]["name"] = ""
    patch = diff_config_for_rewrite(desired, actual_partial)
    assert set(patch.keys()) == {"device", "bluetooth", "channels"}
    assert [c["index"] for c in patch["channels"]] == [1]

    actual_new_fields = build_desired_config(bp, "mobile_gps", mode="public_convoy")
    actual_new_fields["power"]["is_power_saving"] = True
    actual_new_fields["device"]["led_heartbeat_disabled"] = True
    actual_new_fields["position"]["gps_attempt_time"] = 30
    patch_new = diff_config_for_rewrite(desired, actual_new_fields)
    assert set(patch_new.keys()) == {"power", "device", "position"}


def test_fixed_coordinates_admin_keys_and_full_diff():
    bp = create_default_blueprint()
    plain = build_desired_config(bp, "camp_solar")
    assert "fixed_coordinates" not in plain and "admin_keys" not in plain["security"]
    audit = audit_node_config(plain, bp, "camp_solar")
    assert next(c for c in audit["checks"] if c["key"] == "fixed_coordinates")["status"] == "warn"
    assert audit["ready"] is True

    tuned = apply_profile_tuning(bp.profiles["camp_solar"], fixed_coordinates=(31.5, -4.25, 700))
    bp.profiles["camp_solar"] = apply_profile_tuning(tuned, use_case="car_powered")
    assert bp.profiles["camp_solar"].fixed_latitude == 31.5  # survives a rebuild
    bp.profiles["camp_solar"] = tuned
    desired = build_desired_config(bp, "camp_solar")
    assert desired["fixed_coordinates"] == {"latitude": 31.5, "longitude": -4.25, "altitude": 700}
    audit = audit_node_config(desired, bp, "camp_solar")
    assert next(c for c in audit["checks"] if c["key"] == "fixed_coordinates")["status"] == "pass"
    assert diff_config_for_rewrite(desired, plain)["fixed_coordinates"] == desired["fixed_coordinates"]

    actual = build_desired_config(bp, "camp_solar")
    actual["modules"]["neighbor_info"]["enabled"] = True
    want = build_desired_config(bp, "camp_solar")
    want["modules"] = {"neighbor_info": {"enabled": False}, "range_test": {"enabled": False}}
    actual["modules"]["range_test"] = {"enabled": True}
    assert set(diff_config_for_rewrite(want, actual, full=True)["modules"]) == {"neighbor_info", "range_test"}
    assert diff_config_for_rewrite(desired, desired, full=True) == {}


@pytest.mark.parametrize("full", [True, False])
@pytest.mark.parametrize(
    "want,got,rewrite",
    [
        (0, 21600, False),
        (3600, 14400, False),
        (0, 0, False),
        (14400, 14400, False),
        (14400, 21600, True),
        (43200, 21600, True),
        (3600, 0, True),
    ],
)
def test_neighbor_interval_firmware_minimum(full, want, got, rewrite):
    def cfg(interval, enabled=False):
        return {"modules": {"neighbor_info": {"enabled": enabled, "update_interval": interval}}}

    patch = diff_config_for_rewrite(cfg(want), cfg(got), full=full)
    assert patch == (cfg(want) if rewrite else {})
    # the interval rule must not hide a module that stayed enabled
    assert diff_config_for_rewrite(cfg(0), cfg(21600, enabled=True), full=full) == cfg(0)


def test_device_catalog_detection_and_all_combinations_audit():
    assert len(DEVICE_CATALOG) == 22
    assert len(USE_CASE_PRESETS) == 5
    assert len(REGION_DEFAULTS) == 13

    cases = [
        ("TBEAM_1_WATT", "tbeam_1w", "pa_base", True),
        ("HELTEC_V4", "heltec_v4", "pa_base", True),
        ("STATION_G2", "station_g2", "pa_base", True),
        ("STATION_G3", "station_g2", "pa_base", True),
        ("SEEED_SOLAR_NODE", "seeed_solar_node", "solar_relay", True),
        ("HELTEC_MESH_SOLAR", "seeed_solar_node", "solar_relay", True),
        ("SEEED_WIO_TRACKER_L1", "wio_tracker_l1_pro", "gps_handheld", True),
        ("SEEED_WIO_TRACKER_L1_EINK", "wio_tracker_l1_eink", "gps_handheld", True),
        ("WISMESH_POCKET", "rak_wismesh_pocket", "gps_handheld", True),
        ("HELTEC_MESH_POCKET", "heltec_mesh_pocket", "no_gps", True),
        ("HELTEC_VISION_MASTER_E213", "heltec_v3_nogps", "no_gps", True),
        ("T_ECHO_PLUS", "lilygo_t_echo", "gps_handheld", True),
        ("T_DECK_PRO", "lilygo_tdeck_plus", "gps_handheld", True),
        ("TBEAM", "lilygo_tbeam", "gps_handheld", True),
        ("HELTEC_MESH_NODE_T114", "heltec_t114", "gps_handheld", True),
        ("TLORA_V2_1_1P6", "lilygo_t3s3", "no_gps", True),
        ("T3S3", "lilygo_t3s3", "no_gps", True),
        ("WISMESH_TAG", "rak_wismesh_tag", "compact_tracker", True),
        ("TRACKER_T1000_E", "seeed_t1000_e", "compact_tracker", True),
        ("UNKNOWN_BOARD", "generic_gps", "gps_handheld", False),
    ]
    for hw_model, want_dev, want_class, want_detected in cases:
        det = detect_device(hw_model)
        assert det["device_id"] == want_dev, f"{hw_model} -> {det}"
        assert det["hardware_class"] == want_class, f"{hw_model} -> {det}"
        assert det["detected"] is want_detected, f"{hw_model} -> {det}"
        res = detect_hardware_class(hw_model)
        assert res["device_id"] == want_dev and res["hardware_class"] == want_class

    bp = create_default_blueprint()

    # Every (device_id, use_case) in DEVICE_CATALOG x USE_CASE_PRESETS audits cleanly in both modes
    for dev_id in DEVICE_CATALOG:
        for uc_key in USE_CASE_PRESETS:
            pkey = f"{dev_id}__{uc_key}"
            bp.profiles[pkey] = compose_node_profile(key=pkey, device_id=dev_id, use_case=uc_key, region="EU_868")
            for mode in ("public_convoy", "offgrid_secure"):
                cfg = build_desired_config(bp, pkey, mode=mode)
                assert "power" in cfg
                audit = audit_node_config(cfg, bp, pkey, mode=mode)
                assert audit["failed"] == 0, f"{pkey} failed in {mode}: {audit['checks']}"
                assert audit["ready"] is True

    # Legacy HARDWARE_PRESETS x ROLE_PRESETS compatibility
    for hw_key in HARDWARE_PRESETS:
        for rp_key in ROLE_PRESETS:
            pkey = f"leg_{hw_key}__{rp_key}"
            bp.profiles[pkey] = compose_node_profile(key=pkey, hardware_class=hw_key, role_preset=rp_key)
            for mode in ("public_convoy", "offgrid_secure"):
                cfg = build_desired_config(bp, pkey, mode=mode)
                audit = audit_node_config(cfg, bp, pkey, mode=mode)
                assert audit["failed"] == 0, f"{pkey} failed in {mode}: {audit['checks']}"


def test_use_case_power_solar_regions_and_compat_warnings():
    # ESP32 enables light-sleep for solar / battery_saving / standalone_tracker; nRF52840 keeps it False
    for dev_id in ("heltec_v4", "lilygo_tbeam"):
        for uc_key in ("solar", "battery_saving", "standalone_tracker"):
            p = compose_node_profile(f"{dev_id}_{uc_key}", device_id=dev_id, use_case=uc_key)
            assert p.is_power_saving is True
            assert p.wait_bluetooth_secs == 60
            assert p.ls_secs == 300
            assert p.min_wake_secs == 10
        p_car = compose_node_profile(f"{dev_id}_car", device_id=dev_id, use_case="car_powered")
        assert p_car.is_power_saving is False

    for dev_id in ("wio_tracker_l1_pro", "heltec_t114", "rak_wismesh_tag", "seeed_solar_node"):
        for uc_key in ("solar", "battery_saving", "standalone_tracker", "phone_client", "car_powered"):
            p = compose_node_profile(f"{dev_id}_{uc_key}", device_id=dev_id, use_case=uc_key)
            assert p.is_power_saving is False

    # Solar settings: ROUTER_LATE, fixed_position, smart=False, 3600s, LED off, strict BLE PIN, neighbor_info kept even without GPS
    bp = create_default_blueprint()
    solar = bp.profiles["camp_solar"]
    assert solar.role == "ROUTER_LATE"
    assert solar.fixed_position is True
    assert solar.gps_update_interval == 0
    assert solar.position_broadcast_secs == 3600
    assert solar.led_heartbeat_disabled is True
    assert solar.neighbor_info_lora is True
    solar_gps = compose_node_profile("solar_gps", device_id="rak4631_gps", use_case="solar")
    assert solar_gps.gps_update_interval == 3600
    assert solar_gps.fixed_position is True
    solar_cfg = build_desired_config(bp, "camp_solar", mode="public_convoy")
    assert solar_cfg["position"]["fixed_position"] is True
    assert solar_cfg["position"]["position_broadcast_smart_enabled"] is False
    assert solar_cfg["modules"]["neighbor_info"]["transmit_over_lora"] is True

    solar_bad_pin = build_desired_config(bp, "camp_solar", mode="public_convoy")
    solar_bad_pin["bluetooth"]["fixed_pin"] = 123456
    a_solar = audit_node_config(solar_bad_pin, bp, "camp_solar", mode="public_convoy")
    assert next(c for c in a_solar["checks"] if c["key"] == "ble_pin")["status"] == "fail"

    # Strict BLE PIN also fails on standalone_tracker and screenless compact_tracker
    tag_bad_pin = build_desired_config(bp, "standalone_beacon", mode="public_convoy")
    tag_bad_pin["bluetooth"]["fixed_pin"] = 123456
    a_tag = audit_node_config(tag_bad_pin, bp, "standalone_beacon", mode="public_convoy")
    assert next(c for c in a_tag["checks"] if c["key"] == "ble_pin")["status"] == "fail"

    # Region-aware PA caps
    for region, want_tx in (("EU_868", 22), ("US", 27), ("ANZ", 27), ("EU_433", 10)):
        p_pa = compose_node_profile(f"v4_{region}", device_id="heltec_v4", use_case="car_powered", region=region)
        assert p_pa.tx_power == want_tx
        p_bat = compose_node_profile(f"v4_bat_{region}", device_id="heltec_v4", use_case="battery_saving", region=region)
        assert p_bat.tx_power == min(want_tx, 20)

    # Compatibility warnings
    pocket_warn = evaluate_compatibility(DEVICE_CATALOG["heltec_mesh_pocket"], "standalone_tracker")
    assert any("no onboard gps" in w.lower() for w in pocket_warn)

    v4_solar_warn = evaluate_compatibility(DEVICE_CATALOG["heltec_v4"], "solar", role="ROUTER_LATE")
    assert any("esp32" in w.lower() for w in v4_solar_warn)
    assert any("router_late" in w.lower() for w in v4_solar_warn)
