"""Generic off-grid convoy fleet blueprints, Sahara starter pack, 2.8 config builder, QR URL encoder, and auditor."""
from __future__ import annotations

import base64
import copy
import hashlib
import json
import os
import secrets
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from meshtastic.protobuf import apponly_pb2, channel_pb2, config_pb2
from pydantic import ValidationError

from .models import FleetBlueprint, NodeProfile, OperatingMode
from .paths import DATA_DIR, atomic_write_text

DEFAULT_DATA_DIR = DATA_DIR
BLUEPRINT_PATH = DATA_DIR / "fleet_blueprint.json"

# Meshtastic 2.8 PositionFlags bitmask: ALTITUDE | ALTITUDE_MSL | SATINVIEW | TIMESTAMP | HEADING | SPEED
POSITION_FLAGS_LIST = ["ALTITUDE", "ALTITUDE_MSL", "SATINVIEW", "TIMESTAMP", "HEADING", "SPEED"]


def compute_position_flags_mask() -> int:
    mask = 0
    for name in POSITION_FLAGS_LIST:
        val = config_pb2.Config.PositionConfig.PositionFlags.Value(name)
        mask |= int(val)
    return mask


def generate_psk_b64() -> str:
    return base64.b64encode(secrets.token_bytes(32)).decode("ascii")


def generate_ble_pin() -> int:
    # Avoid trivial 123456 / 000000
    while True:
        pin = secrets.randbelow(899999) + 100000
        if pin not in (123456, 654321, 111111, 222222, 333333, 444444, 555555, 666666, 777777, 888888, 999999):
            return pin


def default_profiles(region: str = "EU_868") -> Dict[str, NodeProfile]:
    """Generic 5-use-case off-grid convoy starter fleet."""
    from .device_catalog import compose_node_profile

    return {
        "lead_base": compose_node_profile(
            key="lead_base",
            device_id="heltec_v4",
            use_case="car_powered",
            region=region,
            label="Vehicle Base Relay (Heltec V4)",
            long_name="Convoy Base",
            short_name="BASE",
        ),
        "mobile_gps": compose_node_profile(
            key="mobile_gps",
            device_id="wio_tracker_l1_pro",
            use_case="phone_client",
            region=region,
            label="Mobile GPS Node (Wio Tracker L1 Pro)",
            long_name="Convoy Mobile 1",
            short_name="MOB1",
        ),
        "battery_handheld": compose_node_profile(
            key="battery_handheld",
            device_id="heltec_t114",
            use_case="battery_saving",
            region=region,
            label="Handheld Saver (Heltec T114)",
            long_name="Convoy Handheld",
            short_name="HND1",
        ),
        "standalone_beacon": compose_node_profile(
            key="standalone_beacon",
            device_id="rak_wismesh_tag",
            use_case="standalone_tracker",
            region=region,
            label="Standalone Beacon (RAK WisMesh Tag)",
            long_name="Convoy Tracker",
            short_name="TRK1",
        ),
        "camp_solar": compose_node_profile(
            key="camp_solar",
            device_id="seeed_solar_node",
            use_case="solar",
            region=region,
            label="Camp Solar Relay (Solar Node)",
            long_name="Camp Solar Relay",
            short_name="SOLR",
        ),
    }


def sahara_starter_profiles(region: str = "EU_868") -> Dict[str, NodeProfile]:
    """Classic 5-radio Sahara Expedition starter pack (compatible with demo simulator)."""
    from .device_catalog import compose_node_profile

    lead_v4 = compose_node_profile(
        key="lead_v4",
        device_id="heltec_v4",
        use_case="car_powered",
        region=region,
        label="Heltec V4 (Lead Base)",
        long_name="SC Excess Thermal Margin",
        short_name="SCV4",
    )
    veh2_t114 = compose_node_profile(
        key="veh2_t114",
        device_id="heltec_t114",
        use_case="car_powered",
        region=region,
        label="Heltec T114 #1 (Vehicle 2)",
        long_name="SC Minimal Current Draw",
        short_name="SCT1",
    )
    veh3_t114 = compose_node_profile(
        key="veh3_t114",
        device_id="heltec_t114",
        use_case="car_powered",
        region=region,
        label="Heltec T114 #2 (Tail / Veh 3)",
        long_name="SC Last Over The Dune",
        short_name="SCT2",
    )
    nav_pocket = compose_node_profile(
        key="nav_pocket",
        device_id="heltec_mesh_pocket",
        use_case="phone_client",
        region=region,
        label="Heltec MeshPocket (Navigator)",
        long_name="SC No Fixed Coordinates",
        short_name="SCPK",
    )
    nav_pocket.tak_role = "TeamLead"
    nav_pocket.tak_team = "Cyan"
    scout_tag = compose_node_profile(
        key="scout_tag",
        device_id="rak_wismesh_tag",
        use_case="standalone_tracker",
        region=region,
        label="RAK WisMesh Tag (Scout Beacon)",
        long_name="SC Quietly Confident",
        short_name="SCTK",
    )
    return {
        "lead_v4": lead_v4,
        "veh2_t114": veh2_t114,
        "veh3_t114": veh3_t114,
        "nav_pocket": nav_pocket,
        "scout_tag": scout_tag,
    }


def create_default_blueprint(pack: str = "generic", region: str = "EU_868") -> FleetBlueprint:
    from .device_catalog import get_region_defaults

    reg = get_region_defaults(region)
    profiles = sahara_starter_profiles(region) if pack == "sahara" else default_profiles(region)
    return FleetBlueprint(
        region=region,
        channel_num=int(reg["default_slot"]),
        convoy_psk=generate_psk_b64(),
        fixed_ble_pin=generate_ble_pin(),
        profiles=profiles,
    )


def load_blueprint(path: Optional[Path] = None) -> FleetBlueprint:
    target = Path(path) if path else BLUEPRINT_PATH
    if not target.exists():
        return save_blueprint(create_default_blueprint(), target)
    try:
        raw = target.read_bytes()
    except OSError as exc:
        # A file that merely could not be read must never be replaced
        raise OSError(exc.errno, f"Cannot read fleet blueprint (left untouched): {exc.strerror}", str(target)) from exc

    data: Any = None
    try:
        data = json.loads(raw.decode("utf-8-sig"))
        if isinstance(data, dict):
            bp = FleetBlueprint.model_validate(data)
            if not bp.convoy_psk or not bp.profiles:
                save_blueprint(_fill_blanks(bp), target)
            return bp
    except (UnicodeDecodeError, json.JSONDecodeError, ValidationError):
        pass

    # Damaged: the original bytes must be safely on disk before the live file is replaced
    _keep_damaged_copy(target, raw)
    bp = _salvage_blueprint(data) if isinstance(data, dict) else create_default_blueprint()
    return save_blueprint(bp, target)


def save_blueprint(bp: FleetBlueprint, path: Optional[Path] = None) -> FleetBlueprint:
    target = Path(path) if path else BLUEPRINT_PATH
    if not bp.convoy_psk:
        bp.convoy_psk = generate_psk_b64()
    atomic_write_text(target, bp.model_dump_json(indent=2))
    return bp


def _fill_blanks(bp: FleetBlueprint) -> FleetBlueprint:
    if not bp.convoy_psk:
        bp.convoy_psk = generate_psk_b64()
    if not bp.profiles:
        bp.profiles = default_profiles(bp.region)
    return bp


def _keep_damaged_copy(target: Path, raw: bytes) -> None:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    copy_path = target.with_name(f"{target.stem}.corrupt-{stamp}-{secrets.token_hex(3)}.json")
    _write_new_file(copy_path, raw)


def _write_new_file(path: Path, data: bytes) -> None:
    """Create a file that must not exist yet, durably, leaving nothing behind on failure."""
    fh = path.open("xb")
    try:
        with fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
    except BaseException:
        path.unlink(missing_ok=True)
        raise


def backup_blueprint(bp: FleetBlueprint, path: Optional[Path] = None) -> Path:
    """Keep a copy of ``bp`` beside the live file before it is replaced."""
    target = Path(path) if path else BLUEPRINT_PATH
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    copy_path = target.with_name(f"{target.stem}.before-{stamp}-{secrets.token_hex(3)}.json")
    _write_new_file(copy_path, bp.model_dump_json(indent=2).encode("utf-8"))
    return copy_path


def _salvage_blueprint(data: Dict[str, Any]) -> FleetBlueprint:
    """Repair only the invalid parts, so valid keys, PIN, Wi-Fi creds and bindings survive."""
    d = copy.deepcopy(data)
    for _ in range(20):
        try:
            return _fill_blanks(FleetBlueprint.model_validate(d))
        except ValidationError as exc:
            for err in exc.errors():
                loc = err["loc"]
                if not loc:
                    return create_default_blueprint()
                if loc[0] != "profiles" or len(loc) == 1:
                    d.pop(loc[0], None)
                    continue
                key = loc[1]
                prof = d["profiles"].get(key)
                if prof is None:
                    d["profiles"].pop(key, None)
                    continue
                if len(loc) == 2 or not isinstance(prof, dict):
                    del d["profiles"][key]
                    continue
                name = loc[2]
                limits = {"long_name": 24, "short_name": 4}
                defaults = {
                    "key": str(key),
                    "label": str(key),
                    "long_name": str(key)[:24],
                    "short_name": str(key)[:4],
                    "hw_summary": "",
                    "vehicle_role": "",
                }
                if name in limits and err["type"] == "string_too_long" and isinstance(prof.get(name), str):
                    prof[name] = prof[name][: limits[name]]
                elif name in defaults:
                    if prof.get(name) == defaults[name]:
                        del d["profiles"][key]
                    else:
                        prof[name] = defaults[name]
                else:
                    prof.pop(name, None)
    return create_default_blueprint()


def blueprint_recovery_notice(path: Optional[Path] = None) -> str:
    """Warning text while a damaged blueprint copy sits beside the live file ('' otherwise)."""
    target = Path(path) if path else BLUEPRINT_PATH
    copies = sorted(target.parent.glob(f"{target.stem}.corrupt-*.json"))
    if not copies:
        return ""
    return (
        f"The fleet blueprint was damaged. The original was kept as {copies[-1].name}. "
        "Provisioning and mode switching are blocked. Check or import the correct fleet key, check the region and "
        "frequency slot, then move that copy out of the data folder to unblock them."
    )


def profile_coordinates(p: NodeProfile) -> Optional[Dict[str, Any]]:
    """The profile's surveyed fixed position, or None when it has none."""
    lat, lon = p.fixed_latitude, p.fixed_longitude
    if lat is None or lon is None or (lat == 0 and lon == 0):
        return None
    return {"latitude": lat, "longitude": lon, "altitude": p.fixed_altitude}


def same_coordinates(a: Optional[Dict[str, Any]], b: Optional[Dict[str, Any]]) -> bool:
    if not a or not b:
        return False
    return (
        abs(float(a["latitude"]) - float(b["latitude"])) <= 1e-6
        and abs(float(a["longitude"]) - float(b["longitude"])) <= 1e-6
        and abs(float(a.get("altitude") or 0) - float(b.get("altitude") or 0)) <= 1
    )


def apply_profile_tuning(
    profile: NodeProfile,
    *,
    label: Optional[str] = None,
    device_id: Optional[str] = None,
    use_case: Optional[str] = None,
    hardware_class: Optional[str] = None,
    role_preset: Optional[str] = None,
    region: str = "EU_868",
    long_name: Optional[str] = None,
    short_name: Optional[str] = None,
    role: Optional[str] = None,
    rebroadcast_mode: Optional[str] = None,
    tx_power: Optional[int] = None,
    rx_boosted_gain: Optional[bool] = None,
    has_gps: Optional[bool] = None,
    fixed_position: Optional[bool] = None,
    gps_attempt_time: Optional[int] = None,
    cadence: Optional[str] = None,
    store_forward_server: Optional[bool] = None,
    is_power_saving: Optional[bool] = None,
    on_battery_shutdown_after_secs: Optional[int] = None,
    screen_on_secs: Optional[int] = None,
    led_heartbeat_disabled: Optional[bool] = None,
    node_info_broadcast_secs: Optional[int] = None,
    fixed_coordinates: Optional[tuple] = None,
) -> NodeProfile:
    """Return an updated copy of ``profile`` with tuning overrides applied, preserving bindings & Wi-Fi creds."""
    from .device_catalog import (
        CADENCE_PRESETS,
        DEVICE_CATALOG,
        HARDWARE_PRESETS,
        ROLE_PRESETS,
        USE_CASE_PRESETS,
        compose_node_profile,
        evaluate_compatibility,
        get_device_spec,
        infer_device_id,
        infer_hardware_class,
        infer_role_preset,
        infer_use_case,
    )

    p = profile.model_copy(deep=True)
    cur_dev_id = infer_device_id(p)
    cur_uc = infer_use_case(p)
    cur_hw = infer_hardware_class(p)
    cur_rp = infer_role_preset(p)

    dev_changed = device_id is not None and device_id in DEVICE_CATALOG and device_id != cur_dev_id
    uc_changed = use_case is not None and use_case in USE_CASE_PRESETS and use_case != cur_uc
    hw_changed = hardware_class is not None and hardware_class in HARDWARE_PRESETS and hardware_class != cur_hw and device_id is None
    rp_changed = role_preset is not None and role_preset in ROLE_PRESETS and role_preset != cur_rp and use_case is None

    if dev_changed or uc_changed or hw_changed or rp_changed:
        eff_dev_id = device_id if (device_id and device_id in DEVICE_CATALOG) else (None if hw_changed else cur_dev_id)
        eff_hw = hardware_class if (hardware_class and hardware_class in HARDWARE_PRESETS) else cur_hw
        eff_uc = use_case if (use_case and use_case in USE_CASE_PRESETS) else (None if rp_changed else cur_uc)
        eff_rp = role_preset if (role_preset and role_preset in ROLE_PRESETS and eff_uc is None) else None
        rebuilt = compose_node_profile(
            key=p.key,
            hardware_class=eff_hw,
            role_preset=eff_rp,
            device_id=eff_dev_id,
            use_case=eff_uc,
            region=region,
            long_name=long_name if long_name is not None else p.long_name,
            short_name=short_name if short_name is not None else p.short_name,
            label=label if label is not None else p.label,
            role=role,
            tx_power=tx_power,
            rx_boosted_gain=rx_boosted_gain,
            has_gps=has_gps,
            fixed_position=fixed_position,
            gps_attempt_time=gps_attempt_time,
            cadence=cadence,
            rebroadcast_mode=rebroadcast_mode,
            store_forward_server=store_forward_server,
            is_power_saving=is_power_saving,
            on_battery_shutdown_after_secs=on_battery_shutdown_after_secs,
            screen_on_secs=screen_on_secs,
            led_heartbeat_disabled=led_heartbeat_disabled,
            node_info_broadcast_secs=node_info_broadcast_secs,
        )
        # Preserve identity bindings and per-profile Wi-Fi settings
        rebuilt.bound_node_id = p.bound_node_id
        rebuilt.bound_public_key_sha256 = p.bound_public_key_sha256
        rebuilt.last_verified_at = p.last_verified_at
        rebuilt.last_audit_ready = p.last_audit_ready
        rebuilt.wifi_enabled_default = p.wifi_enabled_default
        rebuilt.wifi_ssid = p.wifi_ssid
        rebuilt.wifi_psk = p.wifi_psk
        rebuilt.fixed_latitude, rebuilt.fixed_longitude, rebuilt.fixed_altitude = (
            fixed_coordinates
            if fixed_coordinates is not None
            else (p.fixed_latitude, p.fixed_longitude, p.fixed_altitude)
        )
        return rebuilt

    if device_id and device_id in DEVICE_CATALOG:
        p.device_id = device_id
    if use_case and use_case in USE_CASE_PRESETS:
        p.use_case = use_case
    if hardware_class and hardware_class in HARDWARE_PRESETS:
        p.hardware_class = hardware_class
    if role_preset and role_preset in ROLE_PRESETS:
        p.role_preset = role_preset
    if label is not None and label.strip():
        p.label = label.strip()
    if long_name is not None and long_name.strip():
        p.long_name = long_name.strip().encode("utf-8")[:24].decode("utf-8", errors="ignore")
    if short_name is not None and short_name.strip():
        p.short_name = short_name.strip()[:4]
    if tx_power is not None:
        p.tx_power = int(tx_power)
    if rx_boosted_gain is not None:
        p.rx_boosted_gain = bool(rx_boosted_gain)
    if has_gps is not None:
        p.has_gps = bool(has_gps)
        p.gps_mode = "ENABLED" if p.has_gps else "NOT_PRESENT"
        if not p.has_gps:
            p.gps_update_interval = 0
            p.gps_attempt_time = 0
        elif p.gps_update_interval == 0:
            cad = CADENCE_PRESETS.get(cadence or p.cadence or "normal", CADENCE_PRESETS["normal"])
            p.gps_update_interval = int(cad["gps_update_interval"])
            if p.gps_attempt_time == 0:
                p.gps_attempt_time = int(cad["gps_attempt_time"])
    if fixed_position is not None:
        p.fixed_position = bool(fixed_position)
    if gps_attempt_time is not None:
        p.gps_attempt_time = int(gps_attempt_time) if p.has_gps else 0
    if cadence is not None and cadence in CADENCE_PRESETS:
        cad = CADENCE_PRESETS[cadence]
        p.cadence = cadence
        p.gps_update_interval = int(cad["gps_update_interval"]) if p.has_gps else 0
        if gps_attempt_time is None:
            p.gps_attempt_time = int(cad["gps_attempt_time"]) if p.has_gps else 0
        p.smart_min_dist = int(cad["smart_min_dist"])
        p.smart_min_interval = int(cad["smart_min_interval"])
        p.position_broadcast_secs = int(cad["position_broadcast_secs"])
        p.device_telemetry_interval = int(cad["device_telemetry_interval"])
        if node_info_broadcast_secs is None:
            p.node_info_broadcast_secs = int(cad["node_info_broadcast_secs"])
    if node_info_broadcast_secs is not None:
        p.node_info_broadcast_secs = int(node_info_broadcast_secs)
    if rebroadcast_mode in ("ALL", "LOCAL_ONLY", "NONE"):
        p.rebroadcast_mode = rebroadcast_mode
        if rebroadcast_mode == "NONE":
            p.secure_rebroadcast_mode = "NONE"
        elif p.secure_rebroadcast_mode == "NONE":
            p.secure_rebroadcast_mode = "LOCAL_ONLY"
    if store_forward_server is not None:
        p.store_forward_server = bool(store_forward_server)
    if is_power_saving is not None:
        p.is_power_saving = bool(is_power_saving)
        dev_spec = get_device_spec(p)
        is_esp32 = str(dev_spec.get("mcu") or "").lower() in ("esp32", "esp32s3")
        if p.is_power_saving and is_esp32:
            p.wait_bluetooth_secs = p.wait_bluetooth_secs or 60
            p.ls_secs = p.ls_secs or 300
            p.min_wake_secs = p.min_wake_secs or 10
        elif not p.is_power_saving:
            p.wait_bluetooth_secs = 0
            p.ls_secs = 0
            p.min_wake_secs = 0
    if on_battery_shutdown_after_secs is not None:
        p.on_battery_shutdown_after_secs = int(on_battery_shutdown_after_secs)
    if screen_on_secs is not None:
        p.screen_on_secs = int(screen_on_secs)
    if led_heartbeat_disabled is not None:
        p.led_heartbeat_disabled = bool(led_heartbeat_disabled)
    if role:
        p.role = role
    if fixed_coordinates is not None:
        p.fixed_latitude, p.fixed_longitude, p.fixed_altitude = fixed_coordinates

    p.compatibility_warnings = evaluate_compatibility(
        get_device_spec(p),
        infer_use_case(p),
        role=p.role,
        has_gps=p.has_gps,
        region=region,
    )
    return p


def psk_fingerprint(psk_str: str) -> str:
    """Short SHA-256 fingerprint of a base64 PSK (safe to display/log; not reversible)."""
    s = (psk_str or "").strip()
    if not s:
        return "none"
    return hashlib.sha256(s.encode("utf-8")).hexdigest()[:8]


def _decode_psk_bytes(psk_str: str) -> bytes:
    s = (psk_str or "").strip()
    if s.startswith("base64:"):
        s = s[7:]
    if s.lower() == "none" or s == "":
        return b""
    if s.lower() == "default":
        return b"\x01"
    return base64.b64decode(s)


def build_desired_config(
    blueprint: FleetBlueprint,
    profile_key: str,
    mode: Optional[OperatingMode] = None,
    override_long_name: Optional[str] = None,
    override_short_name: Optional[str] = None,
    apply_v4_gps_pins: bool = False,
    v4_wifi_enabled: Optional[bool] = None,
    v4_wifi_ssid: Optional[str] = None,
    v4_wifi_psk: Optional[str] = None,
) -> Dict[str, Any]:
    """Build structured Meshtastic 2.8 configuration dict for a given profile & operating mode."""
    from .device_catalog import device_supports_v4_pins, device_supports_wifi

    if profile_key not in blueprint.profiles:
        raise KeyError(f"Unknown hardware profile: {profile_key}")
    p = blueprint.profiles[profile_key]
    active_mode: OperatingMode = mode or blueprint.mode
    is_secure = active_mode == "offgrid_secure"

    preset = blueprint.secure_preset if is_secure else blueprint.public_preset
    rebroadcast = p.secure_rebroadcast_mode if is_secure else p.rebroadcast_mode
    if p.role == "TAK_TRACKER":
        rebroadcast = "NONE"

    long_name = (override_long_name or p.long_name).encode("utf-8")[:24].decode("utf-8", errors="ignore")
    short_name = (override_short_name or p.short_name)[:4]

    channels: List[Dict[str, Any]] = [
        {
            "index": 0,
            "role": "PRIMARY",
            "settings": {
                "name": blueprint.convoy_channel_name[:11],
                "psk": blueprint.convoy_psk,
                "uplink_enabled": False,
                "downlink_enabled": False,
                "use_aead": bool(blueprint.use_aead),
                "module_settings": {
                    "position_precision": 32,
                    "is_muted": False,
                },
            },
        }
    ]
    if is_secure:
        channels.append(
            {
                "index": 1,
                "role": "DISABLED",
                "settings": {
                    "name": "",
                    "psk": "",
                    "uplink_enabled": False,
                    "downlink_enabled": False,
                    "module_settings": {"position_precision": 0, "is_muted": True},
                },
            }
        )
    else:
        channels.append(
            {
                "index": 1,
                "role": "SECONDARY",
                "settings": {
                    "name": blueprint.public_channel_name[:11],
                    "psk": blueprint.public_psk or "AQ==",
                    "uplink_enabled": False,
                    "downlink_enabled": False,
                    "module_settings": {
                        "position_precision": 0,
                        "is_muted": True,
                    },
                },
            }
        )

    smart_enabled = bool(p.has_gps and not p.fixed_position)
    pos_cfg: Dict[str, Any] = {
        "gps_mode": p.gps_mode,
        "gps_update_interval": p.gps_update_interval,
        "gps_attempt_time": int(p.gps_attempt_time) if p.has_gps else 0,
        "fixed_position": bool(p.fixed_position),
        "position_broadcast_smart_enabled": smart_enabled,
        "broadcast_smart_minimum_distance": p.smart_min_dist,
        "broadcast_smart_minimum_interval_secs": p.smart_min_interval,
        "position_broadcast_secs": p.position_broadcast_secs,
        "position_flags": compute_position_flags_mask(),
    }
    if apply_v4_gps_pins and p.gps_pins and device_supports_v4_pins(p):
        pos_cfg["rx_gpio"] = p.gps_pins.rx_gpio
        pos_cfg["tx_gpio"] = p.gps_pins.tx_gpio
        pos_cfg["gps_en_gpio"] = p.gps_pins.gps_en_gpio

    is_legacy_pa = profile_key == "lead_v4" or p.hardware_class == "pa_base"
    if device_supports_wifi(p):
        if v4_wifi_enabled is not None:
            wifi_en = bool(v4_wifi_enabled)
        elif p.wifi_enabled_default:
            wifi_en = True
        elif is_legacy_pa:
            wifi_en = bool(blueprint.v4_wifi_enabled)
        else:
            wifi_en = False

        raw_ssid = v4_wifi_ssid if v4_wifi_ssid is not None else (p.wifi_ssid or (blueprint.v4_wifi_ssid if is_legacy_pa else ""))
        raw_psk = v4_wifi_psk if v4_wifi_psk is not None else (p.wifi_psk or (blueprint.v4_wifi_psk if is_legacy_pa else ""))
        wifi_ssid = (raw_ssid or "").strip()
        wifi_psk = raw_psk or ""
        net_cfg: Dict[str, Any] = {"wifi_enabled": wifi_en}
        if wifi_ssid:
            net_cfg["wifi_ssid"] = wifi_ssid
        if wifi_psk:
            net_cfg["wifi_psk"] = wifi_psk
    else:
        net_cfg = {"wifi_enabled": False}

    cfg: Dict[str, Any] = {
        "profile_key": profile_key,
        "mode": active_mode,
        "owner": long_name,
        "owner_short": short_name,
        "lora": {
            "region": blueprint.region,
            "use_preset": True,
            "modem_preset": preset,
            "channel_num": blueprint.channel_num,
            "hop_limit": blueprint.hop_limit,
            "tx_enabled": True,
            "tx_power": p.tx_power,
            "sx126x_rx_boosted_gain": p.rx_boosted_gain,
            "override_duty_cycle": blueprint.override_duty_cycle,
            "ignore_mqtt": blueprint.ignore_mqtt,
            "config_ok_to_mqtt": blueprint.config_ok_to_mqtt,
        },
        "device": {
            "role": p.role,
            "rebroadcast_mode": rebroadcast,
            "node_info_broadcast_secs": int(p.node_info_broadcast_secs),
            "led_heartbeat_disabled": bool(p.led_heartbeat_disabled),
        },
        "position": pos_cfg,
        "power": {
            "is_power_saving": bool(p.is_power_saving),
            "on_battery_shutdown_after_secs": int(p.on_battery_shutdown_after_secs),
            "wait_bluetooth_secs": int(p.wait_bluetooth_secs),
            "ls_secs": int(p.ls_secs),
            "min_wake_secs": int(p.min_wake_secs),
        },
        "display": {
            "screen_on_secs": p.screen_on_secs,
        },
        "bluetooth": {
            "enabled": True,
            "mode": "FIXED_PIN",
            "fixed_pin": int(blueprint.fixed_ble_pin),
        },
        "network": net_cfg,
        # No admin_keys unless a key is set: an empty list would wipe the radio's keys
        "security": {"admin_channel_enabled": False},
        "channels": channels,
        "modules": {
            "telemetry": {
                "device_telemetry_enabled": True,
                "device_update_interval": p.device_telemetry_interval,
            },
            "neighbor_info": {
                "enabled": p.neighbor_info_lora,
                "transmit_over_lora": p.neighbor_info_lora,
                "update_interval": p.neighbor_info_interval,
            },
            "store_forward": {
                "enabled": p.store_forward_server,
                "is_server": p.store_forward_server,
                "records": p.sf_records if p.store_forward_server else 0,
                "history_return_max": p.sf_history_return_max if p.store_forward_server else 0,
                "history_return_window": p.sf_history_return_window if p.store_forward_server else 0,
                "heartbeat": p.sf_heartbeat,
            },
            "tak": {
                "role": p.tak_role,
                "team": p.tak_team,
            },
        },
    }
    if blueprint.admin_public_key.strip():
        cfg["security"]["admin_keys"] = [blueprint.admin_public_key]
    coords = profile_coordinates(p) if p.fixed_position else None
    if coords:
        cfg["fixed_coordinates"] = coords
    return cfg


def encode_channel_url(
    blueprint: FleetBlueprint,
    mode: OperatingMode = "public_convoy",
    include_public: bool = True,
) -> str:
    """Encode Meshtastic ChannelSet protobuf URL suitable for phone QR scanning."""
    cs = apponly_pb2.ChannelSet()

    c0 = channel_pb2.ChannelSettings()
    c0.name = blueprint.convoy_channel_name[:11]
    c0.psk = _decode_psk_bytes(blueprint.convoy_psk)
    c0.uplink_enabled = False
    c0.downlink_enabled = False
    c0.module_settings.position_precision = 32
    c0.module_settings.is_muted = False
    cs.settings.append(c0)

    if mode == "public_convoy" and include_public:
        c1 = channel_pb2.ChannelSettings()
        c1.name = blueprint.public_channel_name[:11]
        c1.psk = _decode_psk_bytes(blueprint.public_psk or "AQ==")
        c1.uplink_enabled = False
        c1.downlink_enabled = False
        c1.module_settings.position_precision = 0
        c1.module_settings.is_muted = True
        cs.settings.append(c1)

    preset = blueprint.secure_preset if mode == "offgrid_secure" else blueprint.public_preset
    cs.lora_config.use_preset = True
    cs.lora_config.region = config_pb2.Config.LoRaConfig.RegionCode.Value(blueprint.region)
    cs.lora_config.modem_preset = config_pb2.Config.LoRaConfig.ModemPreset.Value(preset)
    cs.lora_config.channel_num = blueprint.channel_num
    cs.lora_config.hop_limit = blueprint.hop_limit
    cs.lora_config.ignore_mqtt = blueprint.ignore_mqtt
    cs.lora_config.config_ok_to_mqtt = blueprint.config_ok_to_mqtt

    raw = cs.SerializeToString()
    encoded = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    return f"https://meshtastic.org/e/#{encoded}"


def _chk(
    key: str,
    label: str,
    expected: Any,
    actual: Any,
    status: str,
    note: str = "",
) -> Dict[str, Any]:
    return {
        "key": key,
        "label": label,
        "expected": expected,
        "actual": actual,
        "status": status,  # pass | warn | fail
        "note": note,
    }


def audit_node_config(
    actual: Dict[str, Any],
    blueprint: FleetBlueprint,
    profile_key: str,
    mode: Optional[OperatingMode] = None,
) -> Dict[str, Any]:
    """Audit live/exported radio config against Meshtastic 2.8 convoy rules."""
    from .device_catalog import (
        device_supports_wifi,
        get_device_spec,
        get_region_defaults,
        infer_use_case,
    )

    p = blueprint.profiles[profile_key]
    dev_spec = get_device_spec(p)
    use_case = infer_use_case(p)
    reg_info = get_region_defaults(blueprint.region)
    active_mode: OperatingMode = mode or blueprint.mode
    desired = build_desired_config(blueprint, profile_key, active_mode)
    is_secure = active_mode == "offgrid_secure"

    lora = actual.get("lora") or {}
    dev = actual.get("device") or {}
    pos = actual.get("position") or {}
    pwr = actual.get("power") or {}
    bt = actual.get("bluetooth") or {}
    ch_list = actual.get("channels") or []
    mods = actual.get("modules") or {}
    tel = mods.get("telemetry") or {}
    ni = mods.get("neighbor_info") or {}
    sf = mods.get("store_forward") or {}
    owner = actual.get("owner") or ""

    ch0 = next((c for c in ch_list if c.get("index") == 0), {})
    ch0_s = ch0.get("settings") or {}
    ch0_ms = ch0_s.get("module_settings") or {}
    ch1 = next((c for c in ch_list if c.get("index") == 1), {})
    ch1_s = ch1.get("settings") or {}
    ch1_ms = ch1_s.get("module_settings") or {}

    checks: List[Dict[str, Any]] = []

    # 1. Region
    reg = lora.get("region")
    checks.append(
        _chk(
            "region",
            "LoRa Region",
            blueprint.region,
            reg,
            "pass" if reg == blueprint.region else "fail",
            "Radios remain silent until region is set on 2.8.",
        )
    )

    # 2. Modem preset & slot
    exp_preset = desired["lora"]["modem_preset"]
    act_preset = lora.get("modem_preset")
    checks.append(
        _chk(
            "modem_preset",
            "Modem Preset",
            exp_preset,
            act_preset,
            "pass" if act_preset == exp_preset else "fail",
        )
    )
    act_slot = lora.get("channel_num")
    checks.append(
        _chk(
            "channel_num",
            "Frequency Slot Pin",
            blueprint.channel_num,
            act_slot,
            "pass" if act_slot == blueprint.channel_num else "fail",
            f"Pin slot {reg_info['default_slot']} ({reg_info['default_freq_mhz']} MHz) on {blueprint.region} LONG_FAST when Ch 0 has a custom name.",
        )
    )

    # 3. Primary private channel
    ch0_psk_len = 0
    try:
        ch0_psk_len = len(_decode_psk_bytes(ch0_s.get("psk", "")))
    except Exception:
        ch0_psk_len = 0
    ch0_ok = (
        ch0_s.get("name") == blueprint.convoy_channel_name[:11]
        and ch0_psk_len == 32
        and ch0_s.get("psk") == blueprint.convoy_psk
    )
    ch0_note = "Private Ch 0 encrypts telemetry, Neighbor Info, and Store & Forward."
    if not ch0_ok and ch0_s.get("name") == blueprint.convoy_channel_name[:11] and ch0_psk_len == 32:
        ch0_note = (
            "PSK DIFFERS from the blueprint — this radio cannot decode the rest of the convoy. "
            "Re-provision (or paste the same PSK on every radio)."
        )
    checks.append(
        _chk(
            "ch0_private",
            "Ch 0 Private Convoy (AES-256)",
            f"{blueprint.convoy_channel_name} (32B PSK #{psk_fingerprint(blueprint.convoy_psk)})",
            f"{ch0_s.get('name') or '(empty)'} ({ch0_psk_len}B PSK #{psk_fingerprint(ch0_s.get('psk', ''))})",
            "pass" if ch0_ok else "fail",
            ch0_note,
        )
    )
    prec0 = ch0_ms.get("position_precision")
    checks.append(
        _chk(
            "ch0_precision",
            "Ch 0 Position Precision",
            32,
            prec0,
            "pass" if prec0 == 32 else "fail",
            "Full 32-bit exact coordinates required for convoy tracking & rangetest.",
        )
    )

    # 4. Secondary public channel
    if is_secure:
        ch1_disabled = ch1.get("role", "DISABLED") == "DISABLED"
        checks.append(
            _chk(
                "ch1_public",
                "Ch 1 Public Channel (Secure Mode)",
                "DISABLED",
                ch1.get("role", "DISABLED"),
                "pass" if ch1_disabled else "fail",
                "Off-grid secure mode disables LongFast for zero public attack surface.",
            )
        )
    else:
        want_pub_psk = blueprint.public_psk or "AQ=="
        ch1_ok = (
            ch1.get("role") == "SECONDARY"
            and ch1_s.get("name") == blueprint.public_channel_name[:11]
            and ch1_s.get("psk") == want_pub_psk
            and ch1_ms.get("position_precision") in (0, None)
        )
        checks.append(
            _chk(
                "ch1_public",
                "Ch 1 Public LongFast Leak Guard",
                f"SECONDARY '{blueprint.public_channel_name[:11]}' PSK #{psk_fingerprint(want_pub_psk)}, precision=0",
                (
                    f"{ch1.get('role', 'MISSING')} '{ch1_s.get('name', '')}' "
                    f"PSK #{psk_fingerprint(ch1_s.get('psk', ''))}, precision={ch1_ms.get('position_precision')}"
                ),
                "pass" if ch1_ok else "fail",
                "Position precision MUST be 0 on public LongFast; name+PSK must match the public mesh to hear public nodes.",
            )
        )

    # 5. MQTT isolation
    ig = lora.get("ignore_mqtt")
    okm = lora.get("config_ok_to_mqtt")
    checks.append(
        _chk(
            "mqtt_guard",
            "MQTT Off-Grid Isolation",
            "ignore=true, ok_to_mqtt=false",
            f"ignore={ig}, ok_to_mqtt={okm}",
            "pass" if (ig is True and okm is False) else "warn",
        )
    )

    # 6. 2.8 Device Telemetry opt-in
    tel_en = tel.get("device_telemetry_enabled")
    checks.append(
        _chk(
            "device_telemetry",
            "2.8 Device Telemetry Opt-In",
            True,
            tel_en,
            "pass" if tel_en is True else "fail",
            "Meshtastic 2.8 disables device telemetry by default after reset.",
        )
    )

    # 7. Role & rebroadcast (audit NONE even on CLIENT_MUTE!)
    act_role = dev.get("role")
    role_note = "Stationary hilltop/camp relay only — do not use in a moving vehicle." if p.role == "ROUTER_LATE" else ""
    checks.append(
        _chk(
            "role",
            "Device Role",
            p.role,
            act_role,
            "pass" if act_role == p.role else "fail",
            role_note,
        )
    )
    exp_rb = desired["device"]["rebroadcast_mode"]
    if p.role not in ("CLIENT_MUTE",) or exp_rb == "NONE":
        act_rb = dev.get("rebroadcast_mode")
        rb_note = "Rebroadcast NONE stops relay drain on battery/tracker nodes." if exp_rb == "NONE" else ""
        checks.append(
            _chk(
                "rebroadcast",
                "Rebroadcast Mode",
                exp_rb,
                act_rb,
                "pass" if act_rb == exp_rb else "warn",
                rb_note,
            )
        )

    # 8. Long name <= 24 UTF-8 bytes
    name_bytes = len(owner.encode("utf-8"))
    checks.append(
        _chk(
            "long_name_len",
            "Long Name (≤24 UTF-8 bytes)",
            "≤24 bytes",
            f"{owner} ({name_bytes}B)",
            "pass" if 1 <= name_bytes <= 24 else "fail",
        )
    )

    # 9. GPS mode & optional Fixed Position check
    act_gps = pos.get("gps_mode")
    checks.append(
        _chk(
            "gps_mode",
            "GPS Mode",
            p.gps_mode,
            act_gps,
            "pass" if act_gps == p.gps_mode else "fail",
            "No-GPS boards should use NOT_PRESENT (paired phone GNSS); GPS-equipped boards use ENABLED.",
        )
    )
    if p.fixed_position:
        act_fixed = bool(pos.get("fixed_position", False))
        act_smart = bool(pos.get("position_broadcast_smart_enabled", False))
        checks.append(
            _chk(
                "fixed_position",
                "Stationary Fixed Position",
                "fixed=true, smart=false",
                f"fixed={act_fixed}, smart={act_smart}",
                "pass" if (act_fixed and not act_smart) else "warn",
                "Stationary solar relays should use Fixed Position to stop continuous GNSS polling.",
            )
        )
        want_coords = profile_coordinates(p)
        got_coords = actual.get("fixed_coordinates")
        coords_ok = same_coordinates(want_coords, got_coords) if want_coords else bool(got_coords)

        def coords_label(c: Optional[Dict[str, Any]]) -> str:
            if not c:
                return "not set"
            return f"{c['latitude']:.6f}, {c['longitude']:.6f}, {int(c.get('altitude') or 0)} m"

        checks.append(
            _chk(
                "fixed_coordinates",
                "Fixed Position Coordinates",
                coords_label(want_coords) if want_coords else "any location",
                coords_label(got_coords),
                "pass" if coords_ok else "warn",
                "" if coords_ok else "Enter the mast coordinates in the profile, then provision again.",
            )
        )

    # 10. Power Saving Sleep check
    act_ps = bool(pwr.get("is_power_saving", False))
    exp_ps = bool(p.is_power_saving)
    ps_note = (
        "ESP32 sleep cuts idle draw significantly on battery/solar."
        if exp_ps
        else "Sleep OFF keeps BLE/USB/LoRa RX instantly responsive (nRF52840 idles at low mA)."
    )
    checks.append(
        _chk(
            "power_saving",
            "Power Saving Sleep",
            exp_ps,
            act_ps,
            "pass" if act_ps == exp_ps else "warn",
            ps_note,
        )
    )

    # 11. BLE PIN
    bt_mode = bt.get("mode")
    bt_pin = bt.get("fixed_pin")
    pin_ok = bt_mode == "FIXED_PIN" and bt_pin == blueprint.fixed_ble_pin and bt_pin != 123456
    strict_pin = (
        p.key == "scout_tag"
        or use_case in ("solar", "standalone_tracker")
        or p.hardware_class in ("compact_tracker", "solar_relay")
        or p.screen_on_secs == 0
    )
    checks.append(
        _chk(
            "ble_pin",
            "Bluetooth Security PIN",
            f"FIXED_PIN ({blueprint.fixed_ble_pin})",
            f"{bt_mode} ({bt_pin})",
            "pass" if pin_ok else ("fail" if strict_pin else "warn"),
            "Critical on screenless or unattended devices (trackers, solar relays) to replace default 123456.",
        )
    )

    # 12. Capability & tuning-specific checks
    if p.store_forward_server:
        sf_ok = bool(sf.get("enabled")) and bool(sf.get("is_server"))
        checks.append(
            _chk(
                "store_forward",
                "Store & Forward Server",
                "enabled=true, is_server=true",
                f"enabled={sf.get('enabled')}, is_server={sf.get('is_server')}",
                "pass" if sf_ok else "fail",
                "Uses ESP32 PSRAM to buffer missed group messages.",
            )
        )

    if p.key == "lead_v4" or (bool(dev_spec.get("has_external_pa")) and p.tx_power > 0):
        txp = lora.get("tx_power")
        tx_cap_max = max(p.tx_power + 2, 24) if p.key == "lead_v4" else p.tx_power + 2
        tx_cap_max = min(tx_cap_max, int(reg_info["max_erp_dbm"]))
        tx_status = "pass" if (txp is not None and 1 <= txp <= tx_cap_max) else "warn"
        checks.append(
            _chk(
                "v4_tx_power" if p.key == "lead_v4" else "tx_power_cap",
                "External PA Thermal & ERP Cap",
                f"1–{tx_cap_max} dBm (target {p.tx_power})",
                f"{txp} dBm",
                tx_status,
                f"Limits external PA heat and keeps {blueprint.region} ERP ≤{reg_info['max_erp_dbm']} dBm.",
            )
        )
    elif p.tx_power > 0:
        txp = lora.get("tx_power")
        tx_cap_max = p.tx_power + 2
        tx_status = "pass" if (txp is not None and 1 <= txp <= tx_cap_max) else "warn"
        checks.append(
            _chk(
                "tx_power_cap",
                "TX Power Thermal / ERP Cap",
                f"1–{tx_cap_max} dBm (target {p.tx_power})",
                f"{txp} dBm",
                tx_status,
                "Caps transmit power for battery life, thermals, or regional ERP compliance.",
            )
        )

    is_legacy_pa = p.key == "lead_v4" or p.hardware_class == "pa_base"
    if device_supports_wifi(p):
        net = actual.get("network") or {}
        act_wifi = bool(net.get("wifi_enabled", False))
        act_ssid = str(net.get("wifi_ssid") or "")
        exp_wifi = bool(p.wifi_enabled_default or (blueprint.v4_wifi_enabled if is_legacy_pa else False))
        exp_ssid = (p.wifi_ssid or (blueprint.v4_wifi_ssid if is_legacy_pa else "")).strip()
        if is_legacy_pa or exp_wifi or act_wifi:
            if exp_wifi:
                if not act_wifi:
                    wifi_status = "fail"
                    wifi_note = "Profile expects Wi-Fi ON for TCP access / rangetest.csv pull."
                elif exp_ssid and act_ssid and act_ssid != exp_ssid:
                    wifi_status = "warn"
                    wifi_note = f"Wi-Fi is ON, but saved SSID '{act_ssid}' differs from expected '{exp_ssid}'."
                else:
                    wifi_status = "pass"
                    wifi_note = "Wi-Fi is ON (note: disables BLE on ESP32)."
                exp_label = f"ON ({exp_ssid})" if exp_ssid else "ON"
            else:
                if not act_wifi:
                    wifi_status = "pass"
                    wifi_note = "Wi-Fi OFF saves heat/power & keeps BLE active while mobile."
                else:
                    wifi_status = "warn"
                    wifi_note = "Wi-Fi is ON (disables BLE & adds draw on ESP32). Opt in via Fleet Setup if using TCP."
                exp_label = "OFF"
            act_label = f"ON ({act_ssid})" if (act_wifi and act_ssid) else ("ON" if act_wifi else "OFF")
            checks.append(
                _chk(
                    "v4_wifi",
                    "Wi-Fi / TCP Access",
                    exp_label,
                    act_label,
                    wifi_status,
                    wifi_note,
                )
            )

    if p.neighbor_info_lora:
        ni_ok = bool(ni.get("enabled")) and bool(ni.get("transmit_over_lora"))
        checks.append(
            _chk(
                "neighbor_info",
                "Neighbor Info over LoRa",
                True,
                ni_ok,
                "pass" if ni_ok else "warn",
                "Builds 0-hop SNR link matrix between convoy nodes.",
            )
        )

    if p.rx_boosted_gain is False and bool(dev_spec.get("supports_rx_boost", True)):
        rx_boost = lora.get("sx126x_rx_boosted_gain")
        checks.append(
            _chk(
                "rx_boost_battery",
                "Battery Tuning (RX Boost OFF)",
                False,
                rx_boost,
                "pass" if rx_boost is False else "warn",
                "Keeping SX126x RX boosted gain OFF reduces idle draw on compact batteries.",
            )
        )
    elif p.key == "scout_tag":
        rx_boost = lora.get("sx126x_rx_boosted_gain")
        checks.append(
            _chk(
                "tag_rx_boost",
                "RAK Tag Battery Tuning (RX Boost)",
                False,
                rx_boost,
                "pass" if rx_boost is False else "warn",
                "Keeping RX boost OFF maximizes 1000 mAh Tag battery life.",
            )
        )

    passed = sum(1 for c in checks if c["status"] == "pass")
    failed = sum(1 for c in checks if c["status"] == "fail")
    warned = sum(1 for c in checks if c["status"] == "warn")
    return {
        "profile_key": profile_key,
        "mode": active_mode,
        "passed": passed,
        "warned": warned,
        "failed": failed,
        "total": len(checks),
        "ready": failed == 0,
        "checks": checks,
    }


# ---------------------------------------------------------------------------
# Write-verification diff: which sections did the radio NOT keep?
# ---------------------------------------------------------------------------

_DIFF_FIELDS: Dict[str, Tuple[str, ...]] = {
    "lora": ("region", "use_preset", "modem_preset", "channel_num", "hop_limit", "sx126x_rx_boosted_gain", "ignore_mqtt", "config_ok_to_mqtt"),
    "device": ("role", "rebroadcast_mode", "node_info_broadcast_secs", "led_heartbeat_disabled"),
    "position": (
        "gps_mode",
        "gps_update_interval",
        "gps_attempt_time",
        "fixed_position",
        "position_broadcast_smart_enabled",
        "broadcast_smart_minimum_distance",
        "broadcast_smart_minimum_interval_secs",
        "position_broadcast_secs",
        "position_flags",
    ),
    "power": (
        "is_power_saving",
        "on_battery_shutdown_after_secs",
        "wait_bluetooth_secs",
        "ls_secs",
        "min_wake_secs",
    ),
    "display": ("screen_on_secs",),
    "bluetooth": ("enabled", "mode", "fixed_pin"),
    "network": ("wifi_enabled",),
}
_DIFF_MODULE_FIELDS: Dict[str, Tuple[str, ...]] = {
    "telemetry": ("device_telemetry_enabled", "device_update_interval"),
    "neighbor_info": ("enabled", "transmit_over_lora", "update_interval"),
    "store_forward": ("enabled", "is_server"),
}
# Firmware replaces values below these minimums (including 0) with its own default,
# so the exact value never reads back.
_FIRMWARE_MODULE_MINIMUMS: Dict[Tuple[str, str], int] = {("neighbor_info", "update_interval"): 14400}


def _same_value(want: Any, got: Any) -> bool:
    """Compare a desired value with a read-back value (protobuf JSON omits default values)."""
    if got is None:
        return want in (None, 0, 0.0, "", False, [])
    if isinstance(want, bool) or isinstance(got, bool):
        return bool(want) == bool(got)
    if isinstance(want, (int, float)) and isinstance(got, (int, float)):
        return float(want) == float(got)
    return want == got


def _same_nested(want: Any, got: Any) -> bool:
    """Full comparison of a value; dicts recurse and missing nested values count as defaults."""
    if isinstance(want, dict):
        got = got if isinstance(got, dict) else {}
        return all(_same_nested(v, got.get(k)) for k, v in want.items())
    return _same_value(want, got)


def _same_module_field(module: str, field: str, want: Any, got: Any) -> bool:
    """Like _same_nested, but allows for a firmware minimum replacing a lower desired value."""
    minimum = _FIRMWARE_MODULE_MINIMUMS.get((module, field))
    if minimum is not None:
        below = want is None or (isinstance(want, (int, float)) and not isinstance(want, bool) and want < minimum)
        if below and isinstance(got, (int, float)) and not isinstance(got, bool) and got >= minimum:
            return True
    return _same_nested(want, got)


def diff_config_for_rewrite(desired: Dict[str, Any], actual: Dict[str, Any], full: bool = False) -> Dict[str, Any]:
    """Return a patch containing only the parts the radio did not keep after a fresh read.

    ``full`` (restore) compares every desired value the read-back can report.
    """
    patch: Dict[str, Any] = {}

    if desired.get("owner") and (actual.get("owner") != desired.get("owner") or actual.get("owner_short") != desired.get("owner_short")):
        patch["owner"] = desired.get("owner")
        patch["owner_short"] = desired.get("owner_short")

    for section, fields in _DIFF_FIELDS.items():
        want_sec = desired.get(section)
        if not isinstance(want_sec, dict):
            continue
        got_sec = actual.get(section) or {}
        check_fields = list(fields)
        if section == "position":
            check_fields += [f for f in ("rx_gpio", "tx_gpio", "gps_en_gpio") if f in want_sec and want_sec.get(f)]
        if section == "network" and want_sec.get("wifi_ssid"):
            check_fields.append("wifi_ssid")
        if full:
            check_fields = [f for f in want_sec if f in got_sec]
        if any(f in want_sec and not _same_value(want_sec.get(f), got_sec.get(f)) for f in check_fields):
            patch[section] = want_sec

    want_sec = desired.get("security") or {}
    got_sec = actual.get("security") or {}
    want_keys = want_sec.get("admin_keys") or []
    if want_keys and set(want_keys) - set(got_sec.get("admin_keys") or []):
        patch["security"] = desired["security"]
    if full and any(
        f in want_sec and not _same_value(want_sec.get(f), got_sec.get(f))
        for f in ("admin_channel_enabled", "private_key")
    ):
        patch["security"] = desired["security"]

    coords = desired.get("fixed_coordinates")
    if coords and not same_coordinates(coords, actual.get("fixed_coordinates")):
        patch["fixed_coordinates"] = coords

    mods_patch: Dict[str, Any] = {}
    want_mods = desired.get("modules") or {}
    got_mods = actual.get("modules") or {}
    if full:
        for m_name, want_mod in want_mods.items():
            if not isinstance(want_mod, dict) or m_name not in got_mods:
                continue
            got_mod = got_mods[m_name] if isinstance(got_mods[m_name], dict) else {}
            if any(not _same_module_field(m_name, f, v, got_mod.get(f)) for f, v in want_mod.items()):
                mods_patch[m_name] = want_mod
    else:
        for m_name, fields in _DIFF_MODULE_FIELDS.items():
            want_mod = want_mods.get(m_name)
            if not isinstance(want_mod, dict):
                continue
            got_mod = got_mods.get(m_name) or {}
            if any(f in want_mod and not _same_module_field(m_name, f, want_mod.get(f), got_mod.get(f)) for f in fields):
                mods_patch[m_name] = want_mod
    if mods_patch:
        patch["modules"] = mods_patch

    ch_patch: List[Dict[str, Any]] = []
    got_channels = {c.get("index"): c for c in (actual.get("channels") or [])}
    for want_ch in desired.get("channels") or []:
        idx = want_ch.get("index")
        got_ch = got_channels.get(idx) or {}
        w, g = want_ch.get("settings") or {}, got_ch.get("settings") or {}
        w_ms, g_ms = w.get("module_settings") or {}, g.get("module_settings") or {}
        mismatch = want_ch.get("role") != got_ch.get("role", "DISABLED")
        if want_ch.get("role") != "DISABLED":
            mismatch = (
                mismatch
                or w.get("name", "") != g.get("name", "")
                or (w.get("psk", "") or "") != (g.get("psk", "") or "")
                or not _same_value(w_ms.get("position_precision", 0), g_ms.get("position_precision"))
                or not _same_value(w_ms.get("is_muted", False), g_ms.get("is_muted"))
            )
        if full:
            mismatch = mismatch or any(
                f in w and not _same_value(w[f], g.get(f)) for f in ("uplink_enabled", "downlink_enabled")
            )
        if mismatch:
            ch_patch.append(want_ch)
    if ch_patch:
        patch["channels"] = ch_patch

    return patch
