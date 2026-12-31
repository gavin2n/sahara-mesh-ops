"""Generic Meshtastic 2.8 hardware classes, role sub-profiles, auto-detection & profile composer."""
from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List, Optional

from .models import GpsPinConfig, NodeProfile

CADENCE_PRESETS: Dict[str, Dict[str, Any]] = {
    "normal": {
        "label": "Normal Convoy",
        "gps_update_interval": 30,
        "smart_min_dist": 100,
        "smart_min_interval": 30,
        "position_broadcast_secs": 900,
        "device_telemetry_interval": 1800,
    },
    "battery_saver": {
        "label": "Battery Saver",
        "gps_update_interval": 60,
        "smart_min_dist": 100,
        "smart_min_interval": 120,
        "position_broadcast_secs": 1800,
        "device_telemetry_interval": 3600,
    },
}

HARDWARE_PRESETS: Dict[str, Dict[str, Any]] = {
    "gps_handheld": {
        "label": "Standard GPS Radio",
        "examples": "Heltec T114, LilyGO T-Beam / Supreme, T-Echo, T-Deck Plus, RAK4631 (w/ GPS), Heltec V3 (w/ GPS)",
        "hw_summary": "Standard GPS radio (SX1262 / SX1276 • onboard GNSS • region-max TX)",
        "has_gps": True,
        "gps_mode": "ENABLED",
        "default_role_preset": "client",
        "default_tx_power": 0,
        "default_rx_boost": True,
        "supports_store_forward": False,
        "supports_wifi": False,
        "supports_v4_gps_pins": False,
        "range_test_supported": False,
        "screen_on_secs": 60,
        "strict_ble_pin": False,
        "advisories": [
            "Attach an 868 MHz antenna (or matching regional band) before powering on.",
            "Mount an external or window-edge antenna outside the steel cab (+10–15 dB range).",
            "Set a unique callsign and share your !xxxxxxxx Node ID with the group lead for base-relay favorites.",
        ],
    },
    "pa_base": {
        "label": "High-Power PA Base (ESP32 + PA / PSRAM)",
        "examples": "Heltec WiFi LoRa 32 V4 (GC1109 PA), B&Q Station G2",
        "hw_summary": "External-PA ESP32 base (28 dBm PA capped at 22 dBm • PSRAM Store & Forward • Wi-Fi)",
        "has_gps": True,
        "gps_mode": "ENABLED",
        "default_role_preset": "client_base",
        "default_tx_power": 22,
        "default_rx_boost": True,
        "supports_store_forward": True,
        "supports_wifi": True,
        "supports_v4_gps_pins": True,
        "range_test_supported": True,
        "screen_on_secs": 60,
        "strict_ble_pin": False,
        "advisories": [
            "NEVER power on without an antenna attached (external PA burn risk).",
            "TX power capped at 22 dBm for roof-antenna ERP compliance & lower heat in warm cabs.",
            "Keep Wi-Fi OFF while mobile (enable at camp for TCP access / rangetest.csv pull).",
            "Mark other group members as Favorites so CLIENT_BASE prioritizes relaying them.",
        ],
    },
    "no_gps": {
        "label": "No-GPS / Phone-Paired Radio",
        "examples": "Heltec MeshPocket, LilyGO TTGO LoRa32 / T3-S3, Heltec V3 (no GPS), base T-Deck",
        "hw_summary": "No onboard GPS (relies on paired phone GNSS • CLIENT_MUTE default)",
        "has_gps": False,
        "gps_mode": "NOT_PRESENT",
        "default_role_preset": "client_mute",
        "default_tx_power": 0,
        "default_rx_boost": True,
        "supports_store_forward": False,
        "supports_wifi": False,
        "supports_v4_gps_pins": False,
        "range_test_supported": False,
        "screen_on_secs": 60,
        "strict_ble_pin": False,
        "advisories": [
            "No onboard GPS: enable 'Provide phone location to mesh' (Precise + Allow all the time).",
            "CLIENT_MUTE avoids competing with roof-antenna vehicle relays.",
            "Confirm your hardware matches the group's regional frequency band (e.g. 868 MHz for EU_868).",
        ],
    },
    "compact_tracker": {
        "label": "Ultra-Compact / Screenless Tracker",
        "examples": "RAK WisMesh Tag, Seeed SenseCAP Card Tracker T1000-E",
        "hw_summary": "Screenless battery tracker (nRF52840 • onboard GPS • RX boost OFF • mandatory Fixed PIN)",
        "has_gps": True,
        "gps_mode": "ENABLED",
        "default_role_preset": "tracker_beacon",
        "default_tx_power": 0,
        "default_rx_boost": False,
        "supports_store_forward": False,
        "supports_wifi": False,
        "supports_v4_gps_pins": False,
        "range_test_supported": False,
        "screen_on_secs": 0,
        "strict_ble_pin": True,
        "advisories": [
            "Screenless device: ALWAYS enforce the group's non-default Fixed BLE PIN (never 123456).",
            "Rebroadcast NONE + RX boost OFF stretches small batteries to 2–3+ days.",
            "Pack a spare proprietary magnetic charging cable in your gear roll.",
        ],
    },
    "solar_relay": {
        "label": "Fixed Solar / Camp Hilltop Relay",
        "examples": "RAK4631 Solar Box, Mast-Mounted Heltec V3/V4, Pole-Mounted Station G2",
        "hw_summary": "Stationary high-elevation relay (low-power screenless • ROUTER_LATE default)",
        "has_gps": True,
        "gps_mode": "ENABLED",
        "default_role_preset": "router_late",
        "default_tx_power": 0,
        "default_rx_boost": True,
        "supports_store_forward": False,
        "supports_wifi": False,
        "supports_v4_gps_pins": False,
        "range_test_supported": False,
        "screen_on_secs": 0,
        "strict_ble_pin": True,
        "advisories": [
            "Mount stationary at high elevation (camp ridge / dune crest) — NEVER leave a ROUTER_LATE node inside a moving vehicle.",
            "Verify solar charge controller & weatherproofing before unattended deployment.",
            "Replace default BLE PIN 123456 with the group's custom Fixed BLE PIN.",
        ],
    },
}

ROLE_PRESETS: Dict[str, Dict[str, Any]] = {
    "client": {
        "label": "Vehicle / Standard",
        "role": "CLIENT",
        "rebroadcast_mode": "ALL",
        "secure_rebroadcast_mode": "LOCAL_ONLY",
        "neighbor_info_lora": True,
        "store_forward_server": False,
        "favorite_other_convoy_nodes": False,
        "cadence": "normal",
        "rx_boost_override": None,
        "tak_role": "TeamMember",
        "tak_team": "Blue",
        "advanced": False,
        "warning": "",
        "summary": "Standard mobile/vehicle node. Smart-rebroadcasts packets and keeps NodeInfo + GPS active for ATAK.",
    },
    "client_mute": {
        "label": "Pocket / Handheld",
        "role": "CLIENT_MUTE",
        "rebroadcast_mode": "ALL",
        "secure_rebroadcast_mode": "LOCAL_ONLY",
        "neighbor_info_lora": False,
        "store_forward_server": False,
        "favorite_other_convoy_nodes": False,
        "cadence": "normal",
        "rx_boost_override": None,
        "tak_role": "TeamMember",
        "tak_team": "Cyan",
        "advanced": False,
        "warning": "",
        "summary": "Does not rebroadcast other nodes — avoids fighting roof antennas. Best for in-cab/pocket or phone-GPS radios.",
    },
    "tracker_beacon": {
        "label": "Low-Power Tracker",
        "role": "CLIENT_MUTE",
        "rebroadcast_mode": "NONE",
        "secure_rebroadcast_mode": "NONE",
        "neighbor_info_lora": False,
        "store_forward_server": False,
        "favorite_other_convoy_nodes": False,
        "cadence": "battery_saver",
        "rx_boost_override": False,
        "tak_role": "ForwardObserver",
        "tak_team": "Yellow",
        "advanced": False,
        "warning": "",
        "summary": "Rebroadcast NONE + RX boost OFF + conservative GPS/telemetry intervals for 2–3+ day battery life.",
    },
    "client_base": {
        "label": "Base / Roof Relay",
        "role": "CLIENT_BASE",
        "rebroadcast_mode": "ALL",
        "secure_rebroadcast_mode": "LOCAL_ONLY",
        "neighbor_info_lora": True,
        "store_forward_server": True,
        "favorite_other_convoy_nodes": True,
        "cadence": "normal",
        "rx_boost_override": None,
        "tak_role": "TeamLead",
        "tak_team": "Blue",
        "advanced": False,
        "warning": "",
        "summary": "Roof-antenna base vehicle (1–2 per group). Prioritizes relaying favorited members; enables Store & Forward on PSRAM boards.",
    },
    "router_late": {
        "label": "Camp Hilltop Relay",
        "role": "ROUTER_LATE",
        "rebroadcast_mode": "ALL",
        "secure_rebroadcast_mode": "LOCAL_ONLY",
        "neighbor_info_lora": True,
        "store_forward_server": False,
        "favorite_other_convoy_nodes": False,
        "cadence": "battery_saver",
        "rx_boost_override": None,
        "tak_role": "TeamLead",
        "tak_team": "Green",
        "advanced": True,
        "warning": "Stationary high-elevation / camp solar relay ONLY. Never use ROUTER or ROUTER_LATE on a moving vehicle.",
        "summary": "Fixed hilltop/camp relay that rebroadcasts after normal clients if packets didn't already get through.",
    },
}


def detect_hardware_class(hw_model: str) -> Dict[str, Any]:
    """Map a Meshtastic hwModel string to one of our 5 hardware archetypes."""
    raw = str(hw_model or "").strip()
    up = raw.upper()
    if not up:
        return {"hardware_class": "gps_handheld", "detected": False, "hw_model": raw}

    # 1. External PA / high-power base stations
    if any(tok in up for tok in ("HELTEC_V4", "STATION_G2")):
        return {"hardware_class": "pa_base", "detected": True, "hw_model": raw}

    # 2. Ultra-compact / screenless trackers
    if any(tok in up for tok in ("WISMESH_TAG", "T1000_E", "T1000E", "TRACKER_T1000", "SENSECAP_T1000")):
        return {"hardware_class": "compact_tracker", "detected": True, "hw_model": raw}

    # 3. Standard GPS handhelds (check WISMESH_POCKET before generic POCKET!)
    if any(
        tok in up
        for tok in (
            "WISMESH_POCKET",
            "WISMESH_TAP",
            "T114",
            "TBEAM",
            "T_BEAM",
            "T_ECHO",
            "TECHO",
            "T_DECK",
            "TDECK",
            "RAK4631",
            "WIRELESS_TRACKER",
        )
    ):
        return {"hardware_class": "gps_handheld", "detected": True, "hw_model": raw}

    # 4. No-GPS / phone-paired boards
    if any(
        tok in up
        for tok in ("MESH_POCKET", "MESHPOCKET", "TLORA", "T3S3", "T3_S3", "LORA32", "HELTEC_V3", "HELTEC_WSL")
    ):
        return {"hardware_class": "no_gps", "detected": True, "hw_model": raw}

    return {"hardware_class": "gps_handheld", "detected": False, "hw_model": raw}


def infer_hardware_class(profile: NodeProfile) -> str:
    if profile.hardware_class and profile.hardware_class in HARDWARE_PRESETS:
        return profile.hardware_class
    if profile.key == "lead_v4" or profile.store_forward_server:
        return "pa_base"
    if profile.key == "scout_tag" or (profile.screen_on_secs == 0 and profile.role == "CLIENT_MUTE"):
        return "compact_tracker"
    if profile.role == "ROUTER_LATE":
        return "solar_relay"
    if not profile.has_gps:
        return "no_gps"
    return "gps_handheld"


def infer_role_preset(profile: NodeProfile) -> str:
    if profile.role_preset and profile.role_preset in ROLE_PRESETS:
        return profile.role_preset
    if profile.role == "ROUTER_LATE":
        return "router_late"
    if profile.role == "CLIENT_BASE":
        return "client_base"
    if profile.role == "CLIENT_MUTE":
        return "tracker_beacon" if profile.rebroadcast_mode == "NONE" else "client_mute"
    return "client"


def slugify_profile_key(text: str, existing: Iterable[str]) -> str:
    taken = set(existing)
    cleaned = re.sub(r"[^a-z0-9]+", "_", (text or "").strip().lower()).strip("_")
    base = f"dev_{cleaned[:20]}" if cleaned else "dev_node"
    if not base.startswith("dev_"):
        base = f"dev_{base}"
    if base not in taken:
        return base
    i = 2
    while f"{base}_{i}" in taken:
        i += 1
    return f"{base}_{i}"


def compose_node_profile(
    key: str,
    hardware_class: str = "gps_handheld",
    role_preset: Optional[str] = None,
    long_name: str = "",
    short_name: str = "",
    label: str = "",
    tx_power: Optional[int] = None,
    rx_boosted_gain: Optional[bool] = None,
    has_gps: Optional[bool] = None,
    cadence: Optional[str] = None,
    rebroadcast_mode: Optional[str] = None,
    store_forward_server: Optional[bool] = None,
) -> NodeProfile:
    hw_key = hardware_class if hardware_class in HARDWARE_PRESETS else "gps_handheld"
    hw = HARDWARE_PRESETS[hw_key]
    rp_key = role_preset if (role_preset and role_preset in ROLE_PRESETS) else hw["default_role_preset"]
    rp = ROLE_PRESETS[rp_key]

    eff_cadence = cadence if (cadence and cadence in CADENCE_PRESETS) else rp["cadence"]
    cad = CADENCE_PRESETS[eff_cadence]

    eff_has_gps = bool(hw["has_gps"]) if has_gps is None else bool(has_gps)
    eff_tx = int(hw["default_tx_power"]) if tx_power is None else int(tx_power)
    if rx_boosted_gain is not None:
        eff_rx = bool(rx_boosted_gain)
    elif rp["rx_boost_override"] is not None:
        eff_rx = bool(rp["rx_boost_override"])
    else:
        eff_rx = bool(hw["default_rx_boost"])

    eff_rb = rebroadcast_mode if rebroadcast_mode in ("ALL", "LOCAL_ONLY", "NONE") else rp["rebroadcast_mode"]
    eff_sec_rb = "NONE" if eff_rb == "NONE" else rp["secure_rebroadcast_mode"]
    eff_sf = (
        bool(store_forward_server)
        if store_forward_server is not None
        else (bool(rp["store_forward_server"]) and bool(hw["supports_store_forward"]))
    )

    eff_long = (long_name or "").strip().encode("utf-8")[:24].decode("utf-8", errors="ignore") or f"Group {rp['label']}"[:24]
    eff_short = (short_name or "").strip()[:4] or {
        "client": "GRP1",
        "client_mute": "GRP2",
        "tracker_beacon": "GRPT",
        "client_base": "GRPB",
        "router_late": "GRPR",
    }.get(rp_key, "GRP1")
    eff_label = (label or "").strip() or f"{hw['label']} ({rp['label']})"

    advisories: List[str] = list(hw["advisories"])
    if rp.get("warning") and rp["warning"] not in advisories:
        advisories.insert(0, rp["warning"])
    if not eff_has_gps and hw["has_gps"]:
        advisories.append("GPS overridden to NOT_PRESENT — enable phone location sharing in the Meshtastic app.")
    if eff_sf and not hw["supports_store_forward"]:
        advisories.append("Store & Forward server requires an ESP32 board with PSRAM (e.g. Heltec V4 / Station G2).")

    return NodeProfile(
        key=key,
        label=eff_label,
        hw_summary=hw["hw_summary"],
        vehicle_role=f"{rp['label']} • {rp['role']}",
        hardware_class=hw_key,
        role_preset=rp_key,
        cadence=eff_cadence,
        long_name=eff_long,
        short_name=eff_short,
        role=rp["role"],
        rebroadcast_mode=eff_rb,
        secure_rebroadcast_mode=eff_sec_rb,
        tx_power=eff_tx,
        rx_boosted_gain=eff_rx,
        has_gps=eff_has_gps,
        gps_mode="ENABLED" if eff_has_gps else "NOT_PRESENT",
        gps_update_interval=int(cad["gps_update_interval"]) if eff_has_gps else 0,
        smart_min_dist=int(cad["smart_min_dist"]),
        smart_min_interval=int(cad["smart_min_interval"]),
        position_broadcast_secs=int(cad["position_broadcast_secs"]),
        device_telemetry_interval=int(cad["device_telemetry_interval"]),
        neighbor_info_lora=bool(rp["neighbor_info_lora"]) and eff_has_gps,
        neighbor_info_interval=14400,
        store_forward_server=eff_sf,
        sf_records=200,
        sf_history_return_max=25,
        sf_history_return_window=240,
        sf_heartbeat=False,
        tak_role=rp["tak_role"],
        tak_team=rp["tak_team"],
        screen_on_secs=int(hw["screen_on_secs"]),
        wifi_enabled_default=False,
        range_test_supported=bool(hw["range_test_supported"]),
        gps_pins=GpsPinConfig() if hw["supports_v4_gps_pins"] else None,
        favorite_other_convoy_nodes=bool(rp["favorite_other_convoy_nodes"]),
        advisories=advisories,
    )
