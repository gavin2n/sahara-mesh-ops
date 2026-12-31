"""Default Sahara 5-radio fleet blueprint, 2.8 config builder, QR URL encoder, and auditor."""
from __future__ import annotations

import base64
import json
import secrets
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from meshtastic.protobuf import apponly_pb2, channel_pb2, config_pb2

from .models import FleetBlueprint, GpsPinConfig, NodeProfile, OperatingMode
from .paths import DATA_DIR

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


def default_profiles() -> Dict[str, NodeProfile]:
    return {
        "lead_v4": NodeProfile(
            key="lead_v4",
            label="Heltec V4 (Lead Base)",
            hw_summary="ESP32-S3 • 2MB PSRAM • GC1109 PA (28 dBm) • L76K GPS • Wi-Fi",
            vehicle_role="Lead / Command Vehicle Base Relay & Store-Forward Server",
            hardware_class="pa_base",
            role_preset="client_base",
            cadence="normal",
            long_name="SC Excess Thermal Margin",
            short_name="SCV4",
            role="CLIENT_BASE",
            rebroadcast_mode="ALL",
            secure_rebroadcast_mode="LOCAL_ONLY",
            tx_power=22,
            rx_boosted_gain=True,
            has_gps=True,
            gps_mode="ENABLED",
            gps_update_interval=30,
            smart_min_dist=100,
            smart_min_interval=30,
            position_broadcast_secs=900,
            device_telemetry_interval=1800,
            neighbor_info_lora=True,
            neighbor_info_interval=14400,
            store_forward_server=True,
            sf_records=200,
            sf_history_return_max=25,
            sf_history_return_window=240,
            sf_heartbeat=False,
            tak_role="TeamLead",
            tak_team="Blue",
            screen_on_secs=60,
            wifi_enabled_default=False,
            range_test_supported=True,
            gps_pins=GpsPinConfig(rx_gpio=39, tx_gpio=38, gps_en_gpio=34),
            favorite_other_convoy_nodes=True,
            advisories=[
                "Never power on without an 868 MHz antenna attached (GC1109 PA risk).",
                "tx_power capped at 22 dBm for roof-antenna ERP compliance & lower heat in 50°C+ cab.",
                "Mount shaded with airflow; keep Wi-Fi OFF while driving (enable at camp to pull rangetest.csv).",
                "Mark all other 4 convoy nodes as Favorites so CLIENT_BASE prioritizes relaying them.",
            ],
        ),
        "veh2_t114": NodeProfile(
            key="veh2_t114",
            label="Heltec T114 #1 (Vehicle 2)",
            hw_summary="nRF52840 • SX1262 (22 dBm) • TFT • L76K GPS",
            vehicle_role="Vehicle #2 • Paired to Android ATAK EUD",
            hardware_class="gps_handheld",
            role_preset="client",
            cadence="normal",
            long_name="SC Minimal Current Draw",
            short_name="SCT1",
            role="CLIENT",
            rebroadcast_mode="ALL",
            secure_rebroadcast_mode="LOCAL_ONLY",
            tx_power=0,
            rx_boosted_gain=True,
            has_gps=True,
            gps_mode="ENABLED",
            gps_update_interval=30,
            smart_min_dist=100,
            smart_min_interval=30,
            position_broadcast_secs=900,
            device_telemetry_interval=1800,
            neighbor_info_lora=True,
            neighbor_info_interval=14400,
            store_forward_server=False,
            tak_role="TeamMember",
            tak_team="Blue",
            screen_on_secs=60,
            wifi_enabled_default=False,
            range_test_supported=False,
            advisories=[
                "Run an external mag-mount or window-edge 868 MHz antenna outside the steel cab (+10–15 dB).",
                "CLIENT role keeps NodeInfo & onboard L76K GPS active even without a phone; pairs with Meshtastic Android 2.8 Local TAK Server (127.0.0.1:8089, Mesh to CoT Converter = ON).",
                "On-flash rangetest.csv is ESP32-only; use Android Debug Log or this laptop logger for SNR logs.",
            ],
        ),
        "veh3_t114": NodeProfile(
            key="veh3_t114",
            label="Heltec T114 #2 (Tail / Veh 3)",
            hw_summary="nRF52840 • SX1262 (22 dBm) • TFT • L76K GPS",
            vehicle_role="Vehicle #3 / Tail-End Charlie • Paired to ATAK EUD",
            hardware_class="gps_handheld",
            role_preset="client",
            cadence="normal",
            long_name="SC Last Over The Dune",
            short_name="SCT2",
            role="CLIENT",
            rebroadcast_mode="ALL",
            secure_rebroadcast_mode="LOCAL_ONLY",
            tx_power=0,
            rx_boosted_gain=True,
            has_gps=True,
            gps_mode="ENABLED",
            gps_update_interval=30,
            smart_min_dist=100,
            smart_min_interval=30,
            position_broadcast_secs=900,
            device_telemetry_interval=1800,
            neighbor_info_lora=True,
            neighbor_info_interval=14400,
            store_forward_server=False,
            tak_role="TeamMember",
            tak_team="Blue",
            screen_on_secs=60,
            wifi_enabled_default=False,
            range_test_supported=False,
            advisories=[
                "CLIENT role keeps onboard L76K GPS & NodeInfo active even if Vehicle #3 runs unattended without a phone.",
                "External 868 MHz antenna strongly recommended when trailing across dune crests.",
                "Pair USB-OTG to ATAK tablet on bumpy pistes to avoid Bluetooth disconnects.",
            ],
        ),
        "nav_pocket": NodeProfile(
            key="nav_pocket",
            label="Heltec MeshPocket (Navigator)",
            hw_summary="nRF52840 • SX1262 • E-ink • Qi2 Powerbank • NO GPS",
            vehicle_role="Lead Navigator / Camp Walkabout (snapped to phone)",
            hardware_class="no_gps",
            role_preset="client_mute",
            cadence="normal",
            long_name="SC No Fixed Coordinates",
            short_name="SCPK",
            role="CLIENT_MUTE",
            rebroadcast_mode="ALL",
            secure_rebroadcast_mode="LOCAL_ONLY",
            tx_power=0,
            rx_boosted_gain=True,
            has_gps=False,
            gps_mode="NOT_PRESENT",
            gps_update_interval=0,
            smart_min_dist=100,
            smart_min_interval=30,
            position_broadcast_secs=900,
            device_telemetry_interval=1800,
            neighbor_info_lora=False,
            neighbor_info_interval=14400,
            store_forward_server=False,
            tak_role="TeamLead",
            tak_team="Cyan",
            screen_on_secs=60,
            wifi_enabled_default=False,
            range_test_supported=False,
            advisories=[
                "No onboard GPS: set gps_mode=NOT_PRESENT and enable phone location sharing ('Allow all the time' + Precise).",
                "CLIENT_MUTE prevents fighting the V4 roof antenna; LEAD-V4 relays it automatically via CLIENT_BASE.",
                "Desert heat warning: LiPo rated to 45°C max — avoid Qi2 wireless charging in hot cab/sun; use USB-C.",
            ],
        ),
        "scout_tag": NodeProfile(
            key="scout_tag",
            label="RAK WisMesh Tag (Scout Beacon)",
            hw_summary="nRF52840 • SX1262 • IP66 • 1000mAh • AT6558R GPS",
            vehicle_role="Standalone Unattended Beacon (foot scout / recovery / moto)",
            hardware_class="compact_tracker",
            role_preset="tracker_beacon",
            cadence="battery_saver",
            long_name="SC Quietly Confident",
            short_name="SCTK",
            role="CLIENT_MUTE",
            rebroadcast_mode="NONE",
            secure_rebroadcast_mode="NONE",
            tx_power=0,
            rx_boosted_gain=False,
            has_gps=True,
            gps_mode="ENABLED",
            gps_update_interval=60,
            smart_min_dist=100,
            smart_min_interval=120,
            position_broadcast_secs=1800,
            device_telemetry_interval=3600,
            neighbor_info_lora=False,
            neighbor_info_interval=14400,
            store_forward_server=False,
            tak_role="ForwardObserver",
            tak_team="Yellow",
            screen_on_secs=0,
            wifi_enabled_default=False,
            range_test_supported=False,
            advisories=[
                "Screenless device: ALWAYS replace default BLE PIN 123456 with your fleet Fixed PIN.",
                "Rebroadcast NONE + RX boosted gain OFF stretches the 1000 mAh battery to 2–3 days.",
                "Uses proprietary magnetic charging cable — pack a spare cable inside your charging roll!",
            ],
        ),
    }


def create_default_blueprint() -> FleetBlueprint:
    return FleetBlueprint(
        convoy_psk=generate_psk_b64(),
        fixed_ble_pin=generate_ble_pin(),
        profiles=default_profiles(),
    )


def load_blueprint(path: Optional[Path] = None) -> FleetBlueprint:
    target = Path(path) if path else BLUEPRINT_PATH
    if target.exists():
        try:
            data = json.loads(target.read_text(encoding="utf-8"))
            bp = FleetBlueprint.model_validate(data)
            if not bp.convoy_psk:
                bp.convoy_psk = generate_psk_b64()
            if not bp.profiles:
                bp.profiles = default_profiles()
            return bp
        except Exception:
            pass
    bp = create_default_blueprint()
    save_blueprint(bp, target)
    return bp


def save_blueprint(bp: FleetBlueprint, path: Optional[Path] = None) -> FleetBlueprint:
    target = Path(path) if path else BLUEPRINT_PATH
    target.parent.mkdir(parents=True, exist_ok=True)
    if not bp.convoy_psk:
        bp.convoy_psk = generate_psk_b64()
    target.write_text(bp.model_dump_json(indent=2), encoding="utf-8")
    return bp


def apply_profile_tuning(
    profile: NodeProfile,
    *,
    label: Optional[str] = None,
    hardware_class: Optional[str] = None,
    role_preset: Optional[str] = None,
    long_name: Optional[str] = None,
    short_name: Optional[str] = None,
    role: Optional[str] = None,
    rebroadcast_mode: Optional[str] = None,
    tx_power: Optional[int] = None,
    rx_boosted_gain: Optional[bool] = None,
    has_gps: Optional[bool] = None,
    cadence: Optional[str] = None,
    store_forward_server: Optional[bool] = None,
) -> NodeProfile:
    """Return an updated copy of ``profile`` with tuning overrides applied, preserving bindings."""
    from .device_catalog import (
        CADENCE_PRESETS,
        HARDWARE_PRESETS,
        ROLE_PRESETS,
        compose_node_profile,
        infer_hardware_class,
        infer_role_preset,
    )

    p = profile.model_copy(deep=True)
    hw_changed = hardware_class is not None and hardware_class in HARDWARE_PRESETS and hardware_class != infer_hardware_class(p)
    rp_changed = role_preset is not None and role_preset in ROLE_PRESETS and role_preset != infer_role_preset(p)

    if hw_changed or rp_changed:
        eff_hw = hardware_class if (hardware_class and hardware_class in HARDWARE_PRESETS) else infer_hardware_class(p)
        eff_rp = role_preset if (role_preset and role_preset in ROLE_PRESETS) else infer_role_preset(p)
        rebuilt = compose_node_profile(
            key=p.key,
            hardware_class=eff_hw,
            role_preset=eff_rp,
            long_name=long_name if long_name is not None else p.long_name,
            short_name=short_name if short_name is not None else p.short_name,
            label=label if label is not None else p.label,
            tx_power=tx_power,
            rx_boosted_gain=rx_boosted_gain,
            has_gps=has_gps,
            cadence=cadence,
            rebroadcast_mode=rebroadcast_mode,
            store_forward_server=store_forward_server,
        )
        rebuilt.bound_node_id = p.bound_node_id
        rebuilt.bound_public_key_sha256 = p.bound_public_key_sha256
        rebuilt.last_verified_at = p.last_verified_at
        rebuilt.last_audit_ready = p.last_audit_ready
        p = rebuilt
    else:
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
                p.neighbor_info_lora = False
            elif p.gps_update_interval == 0:
                cad = CADENCE_PRESETS.get(cadence or p.cadence or "normal", CADENCE_PRESETS["normal"])
                p.gps_update_interval = int(cad["gps_update_interval"])
        if cadence is not None and cadence in CADENCE_PRESETS:
            cad = CADENCE_PRESETS[cadence]
            p.cadence = cadence
            p.gps_update_interval = int(cad["gps_update_interval"]) if p.has_gps else 0
            p.smart_min_dist = int(cad["smart_min_dist"])
            p.smart_min_interval = int(cad["smart_min_interval"])
            p.position_broadcast_secs = int(cad["position_broadcast_secs"])
            p.device_telemetry_interval = int(cad["device_telemetry_interval"])
        if rebroadcast_mode in ("ALL", "LOCAL_ONLY", "NONE"):
            p.rebroadcast_mode = rebroadcast_mode
            if rebroadcast_mode == "NONE":
                p.secure_rebroadcast_mode = "NONE"
            elif p.secure_rebroadcast_mode == "NONE":
                p.secure_rebroadcast_mode = "LOCAL_ONLY"
        if store_forward_server is not None:
            p.store_forward_server = bool(store_forward_server)

    if role:
        p.role = role
    return p


def psk_fingerprint(psk_str: str) -> str:
    """Short SHA-256 fingerprint of a base64 PSK (safe to display/log; not reversible)."""
    import hashlib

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
    """Build structured Meshtastic 2.8 configuration dict for a given hardware profile & mode."""
    if profile_key not in blueprint.profiles:
        raise KeyError(f"Unknown hardware profile: {profile_key}")
    p = blueprint.profiles[profile_key]
    active_mode: OperatingMode = mode or blueprint.mode
    is_secure = active_mode == "offgrid_secure"

    preset = blueprint.secure_preset if is_secure else blueprint.public_preset
    rebroadcast = p.secure_rebroadcast_mode if is_secure else p.rebroadcast_mode
    if p.role in ("CLIENT_MUTE",) and rebroadcast != "NONE":
        rebroadcast = "ALL"  # mute ignores rebroadcasting regardless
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
                "use_aead": bool(blueprint.use_aead) if is_secure else bool(blueprint.use_aead),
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

    pos_cfg: Dict[str, Any] = {
        "gps_mode": p.gps_mode,
        "gps_update_interval": p.gps_update_interval,
        "fixed_position": False,
        "position_broadcast_smart_enabled": True if p.has_gps else False,
        "broadcast_smart_minimum_distance": p.smart_min_dist,
        "broadcast_smart_minimum_interval_secs": p.smart_min_interval,
        "position_broadcast_secs": p.position_broadcast_secs,
        "position_flags": compute_position_flags_mask(),
    }
    if apply_v4_gps_pins and p.gps_pins:
        pos_cfg["rx_gpio"] = p.gps_pins.rx_gpio
        pos_cfg["tx_gpio"] = p.gps_pins.tx_gpio
        pos_cfg["gps_en_gpio"] = p.gps_pins.gps_en_gpio

    if profile_key == "lead_v4" or p.hardware_class == "pa_base":
        wifi_en = blueprint.v4_wifi_enabled if v4_wifi_enabled is None else bool(v4_wifi_enabled)
        wifi_ssid = (blueprint.v4_wifi_ssid if v4_wifi_ssid is None else v4_wifi_ssid).strip()
        wifi_psk = blueprint.v4_wifi_psk if v4_wifi_psk is None else v4_wifi_psk
        net_cfg: Dict[str, Any] = {"wifi_enabled": wifi_en}
        if wifi_ssid:
            net_cfg["wifi_ssid"] = wifi_ssid
        if wifi_psk:
            net_cfg["wifi_psk"] = wifi_psk
    else:
        net_cfg = {"wifi_enabled": p.wifi_enabled_default}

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
        },
        "position": pos_cfg,
        "display": {
            "screen_on_secs": p.screen_on_secs,
        },
        "bluetooth": {
            "enabled": True,
            "mode": "FIXED_PIN",
            "fixed_pin": int(blueprint.fixed_ble_pin),
        },
        "network": net_cfg,
        "security": {
            "admin_channel_enabled": False,
            "admin_keys": [blueprint.admin_public_key] if blueprint.admin_public_key else [],
        },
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
    """Audit live/exported radio config against Sahara Meshtastic 2.8 rules."""
    p = blueprint.profiles[profile_key]
    active_mode: OperatingMode = mode or blueprint.mode
    desired = build_desired_config(blueprint, profile_key, active_mode)
    is_secure = active_mode == "offgrid_secure"

    lora = actual.get("lora") or {}
    dev = actual.get("device") or {}
    pos = actual.get("position") or {}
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
            "Must pin slot 1 on EU_868 LONG_FAST when Ch 0 has a custom name.",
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
    # Show a short, non-reversible fingerprint so a PSK mismatch between radios is visible
    # (radios with different Ch 0 PSKs silently cannot decode each other).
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
        # Name + PSK must match the public mesh or this radio will never see public nodes.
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
                "Position precision MUST be 0 on public LongFast; name+PSK must match the public mesh to see public nodes.",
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

    # 7. Role & rebroadcast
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
    if p.role not in ("CLIENT_MUTE",):
        exp_rb = desired["device"]["rebroadcast_mode"]
        act_rb = dev.get("rebroadcast_mode")
        checks.append(
            _chk(
                "rebroadcast",
                "Rebroadcast Mode",
                exp_rb,
                act_rb,
                "pass" if act_rb == exp_rb else "warn",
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

    # 9. GPS mode
    act_gps = pos.get("gps_mode")
    checks.append(
        _chk(
            "gps_mode",
            "GPS Mode",
            p.gps_mode,
            act_gps,
            "pass" if act_gps == p.gps_mode else "fail",
            "MeshPocket has no GPS (NOT_PRESENT); V4/T114/Tag should be ENABLED.",
        )
    )

    # 10. BLE PIN
    bt_mode = bt.get("mode")
    bt_pin = bt.get("fixed_pin")
    pin_ok = bt_mode == "FIXED_PIN" and bt_pin == blueprint.fixed_ble_pin and bt_pin != 123456
    strict_pin = p.key == "scout_tag" or p.hardware_class in ("compact_tracker", "solar_relay") or p.screen_on_secs == 0
    checks.append(
        _chk(
            "ble_pin",
            "Bluetooth Security PIN",
            f"FIXED_PIN ({blueprint.fixed_ble_pin})",
            f"{bt_mode} ({bt_pin})",
            "pass" if pin_ok else ("fail" if strict_pin else "warn"),
            "Critical on screenless devices (RAK WisMesh Tag, T1000-E, solar relays) to replace default 123456.",
        )
    )

    # 11. Hardware & tuning-specific checks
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

    if p.key == "lead_v4":
        txp = lora.get("tx_power")
        tx_status = "pass" if (txp is not None and 1 <= txp <= 24) else "warn"
        checks.append(
            _chk(
                "v4_tx_power",
                "V4 PA Thermal & ERP Cap",
                "22–24 dBm",
                f"{txp} dBm",
                tx_status,
                "Limits GC1109 PA heat inside hot 4x4 cab & keeps roof-antenna ERP ≤27 dBm.",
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
                "Caps external PA heat and keeps antenna ERP within regional limits.",
            )
        )

    if p.key == "lead_v4" or (p.hardware_class == "pa_base" and (blueprint.v4_wifi_enabled or p.wifi_enabled_default)):
        net = actual.get("network") or {}
        act_wifi = bool(net.get("wifi_enabled", False))
        act_ssid = str(net.get("wifi_ssid") or "")
        exp_wifi = bool(blueprint.v4_wifi_enabled)
        exp_ssid = (blueprint.v4_wifi_ssid or "").strip()
        if exp_wifi:
            if not act_wifi:
                wifi_status = "fail"
                wifi_note = "Blueprint expects V4 Wi-Fi ON for TCP access / rangetest.csv pull."
            elif exp_ssid and act_ssid and act_ssid != exp_ssid:
                wifi_status = "warn"
                wifi_note = f"Wi-Fi is ON, but saved SSID '{act_ssid}' differs from blueprint '{exp_ssid}'."
            else:
                wifi_status = "pass"
                wifi_note = "Wi-Fi is ON (note: disables BLE on ESP32-S3)."
            exp_label = f"ON ({exp_ssid})" if exp_ssid else "ON"
        else:
            if not act_wifi:
                wifi_status = "pass"
                wifi_note = "Wi-Fi OFF saves cab heat & keeps BLE active while driving."
            else:
                wifi_status = "warn"
                wifi_note = "Wi-Fi is ON (disables BLE on ESP32-S3). Tick 'Enable / Keep V4 Wi-Fi ON' in Fleet Setup to opt in."
            exp_label = "OFF"
        act_label = f"ON ({act_ssid})" if (act_wifi and act_ssid) else ("ON" if act_wifi else "OFF")
        checks.append(
            _chk(
                "v4_wifi",
                "V4 Wi-Fi / TCP Access",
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
                "Builds 0-hop SNR link matrix between vehicles.",
            )
        )

    if p.key == "scout_tag":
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
    elif p.rx_boosted_gain is False:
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

# Fields we actively manage and can reliably read back with the installed SDK.
# (tx_power is deliberately excluded: 0 = "region max" and firmware substitutes its own value;
#  the 2.8 'tak' module is excluded: the pinned SDK wheel cannot read it back.)
_DIFF_FIELDS: Dict[str, Tuple[str, ...]] = {
    "lora": ("region", "use_preset", "modem_preset", "channel_num", "hop_limit", "sx126x_rx_boosted_gain", "ignore_mqtt", "config_ok_to_mqtt"),
    "device": ("role", "rebroadcast_mode"),
    "position": (
        "gps_mode",
        "gps_update_interval",
        "fixed_position",
        "position_broadcast_smart_enabled",
        "broadcast_smart_minimum_distance",
        "broadcast_smart_minimum_interval_secs",
        "position_broadcast_secs",
        "position_flags",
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


def _same_value(want: Any, got: Any) -> bool:
    """Compare a desired value with a read-back value (protobuf JSON omits default values)."""
    if got is None:
        return want in (None, 0, 0.0, "", False, [])
    if isinstance(want, bool) or isinstance(got, bool):
        return bool(want) == bool(got)
    if isinstance(want, (int, float)) and isinstance(got, (int, float)):
        return float(want) == float(got)
    return want == got


def diff_config_for_rewrite(desired: Dict[str, Any], actual: Dict[str, Any]) -> Dict[str, Any]:
    """Return a patch (same shape as a desired config) containing only the parts the radio did not keep.

    ``actual`` MUST come from a fresh read of the radio (after a reconnect), never from the SDK's
    in-memory copy that we just mutated ourselves. An empty dict means everything stuck.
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
        # Optional GPS pin overrides (Heltec V4) are only compared when requested.
        if section == "position":
            check_fields += [f for f in ("rx_gpio", "tx_gpio", "gps_en_gpio") if f in want_sec and want_sec.get(f)]
        if section == "network" and want_sec.get("wifi_ssid"):
            check_fields.append("wifi_ssid")
        if any(f in want_sec and not _same_value(want_sec.get(f), got_sec.get(f)) for f in check_fields):
            patch[section] = want_sec

    want_keys = (desired.get("security") or {}).get("admin_keys") or []
    if want_keys:
        got_keys = (actual.get("security") or {}).get("admin_keys") or []
        if set(want_keys) - set(got_keys):
            patch["security"] = desired["security"]

    mods_patch: Dict[str, Any] = {}
    for m_name, fields in _DIFF_MODULE_FIELDS.items():
        want_mod = (desired.get("modules") or {}).get(m_name)
        if not isinstance(want_mod, dict):
            continue
        got_mod = (actual.get("modules") or {}).get(m_name) or {}
        if any(f in want_mod and not _same_value(want_mod.get(f), got_mod.get(f)) for f in fields):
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
        if mismatch:
            ch_patch.append(want_ch)
    if ch_patch:
        patch["channels"] = ch_patch

    return patch
