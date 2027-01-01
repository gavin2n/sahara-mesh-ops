"""Generic Meshtastic 2.8 Device x Use-Case x Region catalog, auto-detection & profile composer."""
from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List, Optional, Union

from .models import GpsPinConfig, NodeProfile

# ---------------------------------------------------------------------------
# Axis 3: Regional Regulatory & Frequency Slot Defaults
# Default LONG_FAST slot matches Meshtastic firmware djb2("LongFast") % n_slots + 1
# ---------------------------------------------------------------------------

REGION_DEFAULTS: Dict[str, Dict[str, Any]] = {
    "EU_868": {
        "label": "EU_868 — Europe / UK / North Africa (869.525 MHz)",
        "band_mhz": "869.40–869.65 MHz",
        "default_slot": 1,
        "default_freq_mhz": 869.525,
        "duty_cycle_pct": 10,
        "max_erp_dbm": 27,
        "pa_tx_cap_dbm": 22,
    },
    "US": {
        "label": "US — North America (906.875 MHz)",
        "band_mhz": "902.0–928.0 MHz",
        "default_slot": 20,
        "default_freq_mhz": 906.875,
        "duty_cycle_pct": None,
        "max_erp_dbm": 30,
        "pa_tx_cap_dbm": 27,
    },
    "ANZ": {
        "label": "ANZ — Australia / New Zealand (919.875 MHz)",
        "band_mhz": "915.0–928.0 MHz",
        "default_slot": 20,
        "default_freq_mhz": 919.875,
        "duty_cycle_pct": None,
        "max_erp_dbm": 30,
        "pa_tx_cap_dbm": 27,
    },
    "EU_433": {
        "label": "EU_433 — Europe 433 MHz (433.875 MHz)",
        "band_mhz": "433.0–434.0 MHz",
        "default_slot": 4,
        "default_freq_mhz": 433.875,
        "duty_cycle_pct": 10,
        "max_erp_dbm": 10,
        "pa_tx_cap_dbm": 10,
    },
    "NZ_865": {
        "label": "NZ_865 — New Zealand 865 MHz (864.875 MHz)",
        "band_mhz": "864.0–868.0 MHz",
        "default_slot": 4,
        "default_freq_mhz": 864.875,
        "duty_cycle_pct": None,
        "max_erp_dbm": 30,
        "pa_tx_cap_dbm": 27,
    },
    "IN": {
        "label": "IN — India (865.875 MHz)",
        "band_mhz": "865.0–867.0 MHz",
        "default_slot": 4,
        "default_freq_mhz": 865.875,
        "duty_cycle_pct": None,
        "max_erp_dbm": 30,
        "pa_tx_cap_dbm": 27,
    },
    "JP": {
        "label": "JP — Japan (925.675 MHz)",
        "band_mhz": "920.8–927.8 MHz",
        "default_slot": 20,
        "default_freq_mhz": 925.675,
        "duty_cycle_pct": 10,
        "max_erp_dbm": 13,
        "pa_tx_cap_dbm": 13,
    },
    "TW": {
        "label": "TW — Taiwan (923.875 MHz)",
        "band_mhz": "920.0–925.0 MHz",
        "default_slot": 16,
        "default_freq_mhz": 923.875,
        "duty_cycle_pct": None,
        "max_erp_dbm": 27,
        "pa_tx_cap_dbm": 22,
    },
    "KR": {
        "label": "KR — South Korea (922.875 MHz)",
        "band_mhz": "920.0–923.0 MHz",
        "default_slot": 12,
        "default_freq_mhz": 922.875,
        "duty_cycle_pct": None,
        "max_erp_dbm": 23,
        "pa_tx_cap_dbm": 20,
    },
    "BR_902": {
        "label": "BR_902 — Brazil (906.875 MHz)",
        "band_mhz": "902.0–928.0 MHz",
        "default_slot": 20,
        "default_freq_mhz": 906.875,
        "duty_cycle_pct": None,
        "max_erp_dbm": 30,
        "pa_tx_cap_dbm": 27,
    },
    "UA_868": {
        "label": "UA_868 — Ukraine (868.375 MHz)",
        "band_mhz": "868.0–868.6 MHz",
        "default_slot": 2,
        "default_freq_mhz": 868.375,
        "duty_cycle_pct": 1,
        "max_erp_dbm": 14,
        "pa_tx_cap_dbm": 14,
    },
    "RU": {
        "label": "RU — Russia (869.075 MHz)",
        "band_mhz": "868.7–869.2 MHz",
        "default_slot": 2,
        "default_freq_mhz": 869.075,
        "duty_cycle_pct": None,
        "max_erp_dbm": 20,
        "pa_tx_cap_dbm": 20,
    },
    "EU_866": {
        "label": "EU_866 — Europe 866 MHz SRD (866.475 MHz)",
        "band_mhz": "865.6–867.6 MHz",
        "default_slot": 4,
        "default_freq_mhz": 866.475,
        "duty_cycle_pct": 1,
        "max_erp_dbm": 14,
        "pa_tx_cap_dbm": 14,
    },
}

CADENCE_PRESETS: Dict[str, Dict[str, Any]] = {
    "normal": {
        "label": "Normal Convoy",
        "gps_update_interval": 30,
        "gps_attempt_time": 120,
        "smart_min_dist": 100,
        "smart_min_interval": 30,
        "position_broadcast_secs": 900,
        "device_telemetry_interval": 1800,
        "node_info_broadcast_secs": 10800,
    },
    "battery_saver": {
        "label": "Battery Saver",
        "gps_update_interval": 60,
        "gps_attempt_time": 90,
        "smart_min_dist": 120,
        "smart_min_interval": 120,
        "position_broadcast_secs": 1800,
        "device_telemetry_interval": 3600,
        "node_info_broadcast_secs": 21600,
    },
    "solar_stationary": {
        "label": "Solar / Stationary",
        "gps_update_interval": 3600,
        "gps_attempt_time": 60,
        "smart_min_dist": 100,
        "smart_min_interval": 300,
        "position_broadcast_secs": 3600,
        "device_telemetry_interval": 3600,
        "node_info_broadcast_secs": 21600,
    },
}

# ---------------------------------------------------------------------------
# Axis 1: Capability-Driven Device Catalog (18 specific boards + 4 generics)
# ---------------------------------------------------------------------------

DEVICE_CATALOG: Dict[str, Dict[str, Any]] = {
    # --- ESP32 External-PA Bases ---
    "heltec_v4": {
        "id": "heltec_v4",
        "label": "Heltec WiFi LoRa 32 V4",
        "group": "ESP32 External-PA Bases",
        "vendor": "Heltec",
        "hardware_class": "pa_base",
        "mcu": "esp32s3",
        "radio": "sx1262_pa",
        "max_tx_dbm": 28,
        "has_external_pa": True,
        "supports_rx_boost": True,
        "has_gps": True,
        "gps_chip": "L76K",
        "optional_gps_pins": {"rx_gpio": 39, "tx_gpio": 38, "gps_en_gpio": 34},
        "display": "oled",
        "has_wifi": True,
        "has_psram": True,
        "range_test_supported": True,
        "has_solar_input": False,
        "battery_mah": None,
        "default_use_case": "car_powered",
        "flasher_target": "Heltec V4",
        "hw_summary": "ESP32-S3 • 2MB PSRAM • SX1262 + GC1109 PA (28 dBm) • L76K GPS • OLED • Wi-Fi",
        "advisories": [
            "NEVER power on without a matching band antenna attached (external GC1109 PA burn risk).",
            "Keep shaded with airflow in hot vehicle cabs; Wi-Fi disables BLE on ESP32-S3.",
            "Tick 'Apply Heltec V4 L76K pins (39/38/34)' only if a fresh wipe reports 'No GPS present'.",
        ],
    },
    "station_g2": {
        "id": "station_g2",
        "label": "B&Q Station G2 / G3",
        "group": "ESP32 External-PA Bases",
        "vendor": "B&Q Consulting",
        "hardware_class": "pa_base",
        "mcu": "esp32s3",
        "radio": "sx1262_pa",
        "max_tx_dbm": 30,
        "has_external_pa": True,
        "supports_rx_boost": True,
        "has_gps": True,
        "gps_chip": "External GNSS",
        "optional_gps_pins": None,
        "display": "oled",
        "has_wifi": True,
        "has_psram": True,
        "range_test_supported": True,
        "has_solar_input": False,
        "battery_mah": None,
        "default_use_case": "car_powered",
        "flasher_target": "Station G2",
        "hw_summary": "ESP32-S3 • PSRAM • SX1262 + High-Power PA (30 dBm+) • OLED • Wi-Fi • External 12V/USB-C",
        "advisories": [
            "NEVER power on without a matching antenna attached (high-power external PA burn risk).",
            "Do NOT apply Heltec V4 GPS pins on Station G2/G3 — use the board's native GNSS header.",
            "Monitor cab temperatures and regional ERP ceiling carefully when feeding a high-gain roof whip.",
        ],
    },
    "tbeam_1w": {
        "id": "tbeam_1w",
        "label": "LilyGO T-Beam 1W",
        "group": "ESP32 External-PA Bases",
        "vendor": "LilyGO",
        "hardware_class": "pa_base",
        "mcu": "esp32s3",
        "radio": "sx1262_pa",
        "max_tx_dbm": 30,
        "has_external_pa": True,
        "supports_rx_boost": True,
        "has_gps": True,
        "gps_chip": "L76K / NEO-M8N",
        "optional_gps_pins": None,
        "display": "oled",
        "has_wifi": True,
        "has_psram": True,
        "range_test_supported": True,
        "has_solar_input": False,
        "battery_mah": 3000,
        "default_use_case": "car_powered",
        "flasher_target": "LilyGO T-Beam 1W",
        "hw_summary": "ESP32-S3 • PSRAM • SX1262 + 1W PA (30 dBm) • Onboard GPS • OLED • Wi-Fi • 18650/21700",
        "advisories": [
            "NEVER power on without an antenna attached — 1W PA will damage immediately into an open SMA.",
            "Verify TX power cap matches local regional ERP limits (e.g. 22 dBm on EU_868; up to 27–30 dBm on US/ANZ).",
        ],
    },
    # --- nRF52840 GPS Handhelds ---
    "wio_tracker_l1_pro": {
        "id": "wio_tracker_l1_pro",
        "label": "Seeed Wio Tracker L1 Pro",
        "group": "nRF52840 GPS Handhelds",
        "vendor": "Seeed Studio",
        "hardware_class": "gps_handheld",
        "mcu": "nrf52840",
        "radio": "sx1262",
        "max_tx_dbm": 22,
        "has_external_pa": False,
        "supports_rx_boost": True,
        "has_gps": True,
        "gps_chip": "L76K",
        "optional_gps_pins": None,
        "display": "oled",
        "has_wifi": False,
        "has_psram": False,
        "range_test_supported": False,
        "has_solar_input": True,
        "battery_mah": 2000,
        "default_use_case": "phone_client",
        "flasher_target": "Seeed Wio Tracker L1",
        "hw_summary": 'nRF52840 • SX1262 (22 dBm) • 1.3" OLED + Joystick • 2000mAh • L76K GPS • Solar/USB-C',
        "advisories": [
            "Attach the RP-SMA antenna (or external cab mag-mount / window-edge whip for +10–15 dB) before powering on.",
            "2000 mAh Li-Po + 5V/1A solar input delivers ~4–5 days per charge; keep shaded in hot cabs (45°C Li-Po limit).",
            "Unplug USB before pairing a phone over BLE (nRF52840 allows one client session at a time); on-flash rangetest.csv is ESP32-only.",
        ],
    },
    "wio_tracker_l1_eink": {
        "id": "wio_tracker_l1_eink",
        "label": "Seeed Wio Tracker L1 E-Ink",
        "group": "nRF52840 GPS Handhelds",
        "vendor": "Seeed Studio",
        "hardware_class": "gps_handheld",
        "mcu": "nrf52840",
        "radio": "sx1262",
        "max_tx_dbm": 22,
        "has_external_pa": False,
        "supports_rx_boost": True,
        "has_gps": True,
        "gps_chip": "L76K",
        "optional_gps_pins": None,
        "display": "eink",
        "has_wifi": False,
        "has_psram": False,
        "range_test_supported": False,
        "has_solar_input": True,
        "battery_mah": 2000,
        "default_use_case": "battery_saving",
        "flasher_target": "Seeed Wio Tracker L1 E-Ink",
        "hw_summary": 'nRF52840 • SX1262 (22 dBm) • 2.13" E-Ink • 2000mAh • L76K GPS • Solar/USB-C',
        "advisories": [
            "E-Ink draws zero static display power and reads crisply in direct sunlight; refresh screen timeouts gently.",
            "Select the dedicated 'Seeed Wio Tracker L1 E-Ink' target in flasher.meshtastic.org.",
            "Unplug USB before pairing a phone over BLE; on-flash rangetest.csv is ESP32-only.",
        ],
    },
    "heltec_t114": {
        "id": "heltec_t114",
        "label": "Heltec Mesh Node T114",
        "group": "nRF52840 GPS Handhelds",
        "vendor": "Heltec",
        "hardware_class": "gps_handheld",
        "mcu": "nrf52840",
        "radio": "sx1262",
        "max_tx_dbm": 22,
        "has_external_pa": False,
        "supports_rx_boost": True,
        "has_gps": True,
        "gps_chip": "L76K",
        "optional_gps_pins": None,
        "display": "tft",
        "has_wifi": False,
        "has_psram": False,
        "range_test_supported": False,
        "has_solar_input": True,
        "battery_mah": None,
        "default_use_case": "car_powered",
        "flasher_target": "Heltec T114",
        "hw_summary": "nRF52840 • SX1262 (22 dBm) • Color TFT • L76K GPS • Solar/USB-C",
        "advisories": [
            "Run an external mag-mount or window-edge antenna outside steel cabs (+10–15 dB range).",
            "Unplug USB before pairing over BLE; use USB-OTG to tablets on rough corrugations to prevent Bluetooth drops.",
            "On-flash rangetest.csv is ESP32-only; use this console or Android Debug Log for SNR exports.",
        ],
    },
    "lilygo_t_echo": {
        "id": "lilygo_t_echo",
        "label": "LilyGO T-Echo / Plus / Lite",
        "group": "nRF52840 GPS Handhelds",
        "vendor": "LilyGO",
        "hardware_class": "gps_handheld",
        "mcu": "nrf52840",
        "radio": "sx1262",
        "max_tx_dbm": 22,
        "has_external_pa": False,
        "supports_rx_boost": True,
        "has_gps": True,
        "gps_chip": "L76K",
        "optional_gps_pins": None,
        "display": "eink",
        "has_wifi": False,
        "has_psram": False,
        "range_test_supported": False,
        "has_solar_input": False,
        "battery_mah": 850,
        "default_use_case": "battery_saving",
        "flasher_target": "LilyGO T-Echo",
        "hw_summary": "nRF52840 • SX1262 (22 dBm) • E-Ink • L76K GPS • 850mAh",
        "advisories": [
            "Stock stubby antenna is modest — an upgraded flexible whip noticeably improves dune/hill range.",
            "E-Ink draws almost zero idle current; unplug USB before pairing over BLE.",
        ],
    },
    "rak4631_gps": {
        "id": "rak4631_gps",
        "label": "RAK4631 WisBlock (w/ GPS)",
        "group": "nRF52840 GPS Handhelds",
        "vendor": "RAKwireless",
        "hardware_class": "gps_handheld",
        "mcu": "nrf52840",
        "radio": "sx1262",
        "max_tx_dbm": 22,
        "has_external_pa": False,
        "supports_rx_boost": True,
        "has_gps": True,
        "gps_chip": "RAK12500 (u-blox M8Q)",
        "optional_gps_pins": None,
        "display": "oled",
        "has_wifi": False,
        "has_psram": False,
        "range_test_supported": False,
        "has_solar_input": True,
        "battery_mah": None,
        "default_use_case": "solar",
        "flasher_target": "RAK4631",
        "hw_summary": "nRF52840 • SX1262 (22 dBm) • WisBlock Modular • Optional OLED/GNSS • Native Solar",
        "advisories": [
            "Ultra-low idle current makes RAK4631 the benchmark for unattended solar/camp relays.",
            "If built without an OLED or GNSS module, adjust Display / GPS settings in the tuning drawer.",
        ],
    },
    "rak_wismesh_pocket": {
        "id": "rak_wismesh_pocket",
        "label": "RAK WisMesh Pocket / Tap",
        "group": "nRF52840 GPS Handhelds",
        "vendor": "RAKwireless",
        "hardware_class": "gps_handheld",
        "mcu": "nrf52840",
        "radio": "sx1262",
        "max_tx_dbm": 22,
        "has_external_pa": False,
        "supports_rx_boost": True,
        "has_gps": True,
        "gps_chip": "Internal GNSS",
        "optional_gps_pins": None,
        "display": "oled",
        "has_wifi": False,
        "has_psram": False,
        "range_test_supported": False,
        "has_solar_input": False,
        "battery_mah": 3200,
        "default_use_case": "phone_client",
        "flasher_target": "RAK WisMesh Pocket",
        "hw_summary": "nRF52840 • SX1262 (22 dBm) • OLED • Internal GPS • 3200mAh",
        "advisories": [
            "Unlike Heltec MeshPocket, RAK WisMesh Pocket includes onboard GNSS — keep GPS ENABLED.",
            "Unplug USB before pairing a phone over BLE (single client session on nRF52840).",
        ],
    },
    # --- nRF52840 Compact / Solar / No-GPS ---
    "heltec_mesh_pocket": {
        "id": "heltec_mesh_pocket",
        "label": "Heltec MeshPocket",
        "group": "nRF52840 Compact / Solar / No-GPS",
        "vendor": "Heltec",
        "hardware_class": "no_gps",
        "mcu": "nrf52840",
        "radio": "sx1262",
        "max_tx_dbm": 22,
        "has_external_pa": False,
        "supports_rx_boost": True,
        "has_gps": False,
        "gps_chip": None,
        "optional_gps_pins": None,
        "display": "eink",
        "has_wifi": False,
        "has_psram": False,
        "range_test_supported": False,
        "has_solar_input": False,
        "battery_mah": 5000,
        "default_use_case": "phone_client",
        "flasher_target": "Heltec MeshPocket",
        "hw_summary": "nRF52840 • SX1262 (22 dBm) • E-Ink • Qi2 Powerbank • NO GPS",
        "advisories": [
            "No onboard GPS: enable 'Provide phone location to mesh' (Precise + Allow all the time) in the Meshtastic app.",
            "Heat warning: LiPo rated to 45°C max — avoid Qi2 wireless charging in hot cabs or direct sun; use USB-C.",
        ],
    },
    "rak_wismesh_tag": {
        "id": "rak_wismesh_tag",
        "label": "RAK WisMesh Tag",
        "group": "nRF52840 Compact / Solar / No-GPS",
        "vendor": "RAKwireless",
        "hardware_class": "compact_tracker",
        "mcu": "nrf52840",
        "radio": "sx1262",
        "max_tx_dbm": 22,
        "has_external_pa": False,
        "supports_rx_boost": False,
        "has_gps": True,
        "gps_chip": "AT6558R",
        "optional_gps_pins": None,
        "display": "none",
        "has_wifi": False,
        "has_psram": False,
        "range_test_supported": False,
        "has_solar_input": False,
        "battery_mah": 1000,
        "default_use_case": "standalone_tracker",
        "flasher_target": "RAK WisMesh Tag",
        "hw_summary": "nRF52840 • SX1262 • IP66 Screenless • 1000mAh • AT6558R GPS",
        "advisories": [
            "Screenless device: ALWAYS replace default BLE PIN 123456 with the group's custom Fixed PIN.",
            "Uses a proprietary magnetic data+charge cable — pack a spare cable in your gear roll.",
        ],
    },
    "seeed_t1000_e": {
        "id": "seeed_t1000_e",
        "label": "Seeed SenseCAP T1000-E / Pro",
        "group": "nRF52840 Compact / Solar / No-GPS",
        "vendor": "Seeed Studio",
        "hardware_class": "compact_tracker",
        "mcu": "nrf52840",
        "radio": "lr1110",
        "max_tx_dbm": 22,
        "has_external_pa": False,
        "supports_rx_boost": False,
        "has_gps": True,
        "gps_chip": "LR1110 GNSS",
        "optional_gps_pins": None,
        "display": "none",
        "has_wifi": False,
        "has_psram": False,
        "range_test_supported": False,
        "has_solar_input": False,
        "battery_mah": 700,
        "default_use_case": "standalone_tracker",
        "flasher_target": "Seeed T1000-E",
        "hw_summary": "nRF52840 • LR1110 • IP65 Card Tracker • Screenless • 700mAh • GNSS",
        "advisories": [
            "Screenless device: ALWAYS replace default BLE PIN 123456 with the group's custom Fixed PIN.",
            "Uses a proprietary magnetic charging/data cable — pack a spare and verify it passes USB data.",
            "LR1110 transceiver uses its own integrated front-end (RX boost flag left OFF).",
        ],
    },
    "seeed_solar_node": {
        "id": "seeed_solar_node",
        "label": "Seeed Solar Node / Heltec Mesh Solar",
        "group": "nRF52840 Compact / Solar / No-GPS",
        "vendor": "Seeed / Heltec",
        "hardware_class": "solar_relay",
        "mcu": "nrf52840",
        "radio": "sx1262",
        "max_tx_dbm": 22,
        "has_external_pa": False,
        "supports_rx_boost": True,
        "has_gps": False,
        "gps_chip": None,
        "optional_gps_pins": None,
        "display": "none",
        "has_wifi": False,
        "has_psram": False,
        "range_test_supported": False,
        "has_solar_input": True,
        "battery_mah": 3000,
        "default_use_case": "solar",
        "flasher_target": "Seeed SenseCAP Solar Node / Heltec Mesh Solar",
        "hw_summary": "nRF52840 • SX1262 (22 dBm) • Screenless Weatherproof Solar Relay • No GPS (use Fixed Pos)",
        "advisories": [
            "No onboard GPS by default: set Fixed Position coordinates once mounted at camp/ridge.",
            "Screenless unattended node: ALWAYS enforce the group's custom Fixed BLE PIN (never 123456).",
            "Verify solar charge controller, LiFePO4/Li-Ion temperature limits, and gasket weatherproofing before deployment.",
        ],
    },
    # --- ESP32 / ESP32-S3 Handhelds & No-GPS ---
    "lilygo_tbeam": {
        "id": "lilygo_tbeam",
        "label": "LilyGO T-Beam / Supreme",
        "group": "ESP32 / S3 Handhelds & No-GPS",
        "vendor": "LilyGO",
        "hardware_class": "gps_handheld",
        "mcu": "esp32s3",
        "radio": "sx1262",
        "max_tx_dbm": 22,
        "has_external_pa": False,
        "supports_rx_boost": True,
        "has_gps": True,
        "gps_chip": "NEO-6M / M8N / L76K",
        "optional_gps_pins": None,
        "display": "oled",
        "has_wifi": True,
        "has_psram": True,
        "range_test_supported": True,
        "has_solar_input": False,
        "battery_mah": 3000,
        "default_use_case": "car_powered",
        "flasher_target": "LilyGO T-Beam / T-Beam S3 Core",
        "hw_summary": "ESP32 / S3 • PSRAM • SX1262/SX1276 • Onboard GPS • 18650 • Wi-Fi",
        "advisories": [
            "Keep Wi-Fi OFF while mobile (Wi-Fi disables BLE on ESP32 and raises idle current substantially).",
            "18650 cell runs ~1 day continuously without sleep; enable Power Saving Sleep on battery-only trips.",
            "ESP32 supports on-flash rangetest.csv logging when Wi-Fi is enabled at camp.",
        ],
    },
    "lilygo_tdeck_plus": {
        "id": "lilygo_tdeck_plus",
        "label": "LilyGO T-Deck Plus / Pro",
        "group": "ESP32 / S3 Handhelds & No-GPS",
        "vendor": "LilyGO",
        "hardware_class": "gps_handheld",
        "mcu": "esp32s3",
        "radio": "sx1262",
        "max_tx_dbm": 22,
        "has_external_pa": False,
        "supports_rx_boost": True,
        "has_gps": True,
        "gps_chip": "Internal GNSS",
        "optional_gps_pins": None,
        "display": "tft",
        "has_wifi": True,
        "has_psram": True,
        "range_test_supported": True,
        "has_solar_input": False,
        "battery_mah": 2000,
        "default_use_case": "car_powered",
        "flasher_target": "LilyGO T-Deck",
        "hw_summary": "ESP32-S3 • PSRAM • SX1262 • TFT + Keyboard • GPS • Wi-Fi • 2000mAh",
        "advisories": [
            "Large TFT + ESP32-S3 draws significant power — shorten screen timeout or plug into vehicle USB on long drives.",
            "Base T-Deck without Plus lacks onboard GPS: switch GPS Mode to NOT_PRESENT if yours has no GNSS module.",
        ],
    },
    "heltec_v3_gps": {
        "id": "heltec_v3_gps",
        "label": "Heltec Wireless Tracker / V3 (w/ GPS)",
        "group": "ESP32 / S3 Handhelds & No-GPS",
        "vendor": "Heltec",
        "hardware_class": "gps_handheld",
        "mcu": "esp32s3",
        "radio": "sx1262",
        "max_tx_dbm": 22,
        "has_external_pa": False,
        "supports_rx_boost": True,
        "has_gps": True,
        "gps_chip": "UC6580 / External GNSS",
        "optional_gps_pins": None,
        "display": "tft",
        "has_wifi": True,
        "has_psram": False,
        "range_test_supported": True,
        "has_solar_input": False,
        "battery_mah": None,
        "default_use_case": "car_powered",
        "flasher_target": "Heltec Wireless Tracker / V3",
        "hw_summary": "ESP32-S3 • SX1262 (22 dBm) • TFT/OLED • Onboard GPS • Wi-Fi (no PSRAM)",
        "advisories": [
            "No PSRAM: cannot host Store & Forward server.",
            "ESP32-S3 draws ~8–10× more idle current than nRF52840 — best powered via vehicle USB or with Power Saving enabled.",
        ],
    },
    "heltec_v3_nogps": {
        "id": "heltec_v3_nogps",
        "label": "Heltec V3 / Vision Master / Wireless Paper (No GPS)",
        "group": "ESP32 / S3 Handhelds & No-GPS",
        "vendor": "Heltec",
        "hardware_class": "no_gps",
        "mcu": "esp32s3",
        "radio": "sx1262",
        "max_tx_dbm": 22,
        "has_external_pa": False,
        "supports_rx_boost": True,
        "has_gps": False,
        "gps_chip": None,
        "optional_gps_pins": None,
        "display": "oled",
        "has_wifi": True,
        "has_psram": False,
        "range_test_supported": True,
        "has_solar_input": False,
        "battery_mah": None,
        "default_use_case": "phone_client",
        "flasher_target": "Heltec V3 / Vision Master / Wireless Paper",
        "hw_summary": "ESP32-S3 • SX1262 (22 dBm) • OLED/E-Ink • Wi-Fi • NO GPS",
        "advisories": [
            "No onboard GPS: enable 'Provide phone location to mesh' (Precise + Allow all the time) in the Meshtastic app.",
            "No PSRAM: Store & Forward server disabled. Keep Wi-Fi OFF when using phone Bluetooth.",
        ],
    },
    "lilygo_t3s3": {
        "id": "lilygo_t3s3",
        "label": "LilyGO TTGO LoRa32 / T3-S3 (No GPS)",
        "group": "ESP32 / S3 Handhelds & No-GPS",
        "vendor": "LilyGO",
        "hardware_class": "no_gps",
        "mcu": "esp32s3",
        "radio": "sx1262",
        "max_tx_dbm": 22,
        "has_external_pa": False,
        "supports_rx_boost": True,
        "has_gps": False,
        "gps_chip": None,
        "optional_gps_pins": None,
        "display": "oled",
        "has_wifi": True,
        "has_psram": True,
        "range_test_supported": True,
        "has_solar_input": False,
        "battery_mah": None,
        "default_use_case": "phone_client",
        "flasher_target": "LilyGO T3-S3 / TLora V2.1",
        "hw_summary": "ESP32 / S3 • SX1262/SX1276 • OLED • Wi-Fi • NO GPS",
        "advisories": [
            "No onboard GPS: enable 'Provide phone location to mesh' in the Meshtastic app.",
            "Legacy SX1276 LoRa32 boards ignore sx126x_rx_boosted_gain and cap TX at 20 dBm.",
        ],
    },
    # --- Generic Fallbacks ---
    "generic_gps": {
        "id": "generic_gps",
        "label": "Generic GPS Radio (SX1262 / nRF52 or ESP32)",
        "group": "Generic Fallbacks",
        "vendor": "Generic",
        "hardware_class": "gps_handheld",
        "mcu": "nrf52840",
        "radio": "sx1262",
        "max_tx_dbm": 22,
        "has_external_pa": False,
        "supports_rx_boost": True,
        "has_gps": True,
        "gps_chip": "Onboard GNSS",
        "optional_gps_pins": None,
        "display": "oled",
        "has_wifi": False,
        "has_psram": False,
        "range_test_supported": False,
        "has_solar_input": False,
        "battery_mah": None,
        "default_use_case": "phone_client",
        "flasher_target": "Match exact board on flasher.meshtastic.org",
        "hw_summary": "Generic GPS handheld (SX1262 • onboard GNSS • region-max TX)",
        "advisories": [
            "Attach a matching regional-band antenna before powering on.",
            "Confirm MCU type (nRF52840 vs ESP32) if tuning Power Saving Sleep or Wi-Fi.",
        ],
    },
    "generic_pa_base": {
        "id": "generic_pa_base",
        "label": "Generic High-Power PA Base (ESP32 + PA / PSRAM)",
        "group": "Generic Fallbacks",
        "vendor": "Generic",
        "hardware_class": "pa_base",
        "mcu": "esp32s3",
        "radio": "sx1262_pa",
        "max_tx_dbm": 28,
        "has_external_pa": True,
        "supports_rx_boost": True,
        "has_gps": True,
        "gps_chip": "Onboard GNSS",
        "optional_gps_pins": None,
        "display": "oled",
        "has_wifi": True,
        "has_psram": True,
        "range_test_supported": True,
        "has_solar_input": False,
        "battery_mah": None,
        "default_use_case": "car_powered",
        "flasher_target": "Match exact board on flasher.meshtastic.org",
        "hw_summary": "Generic external-PA base (ESP32 + PA • PSRAM Store & Forward • Wi-Fi)",
        "advisories": [
            "NEVER power on without an antenna attached (external PA burn risk).",
            "Verify TX power cap stays within your region's ERP limit and thermal envelope.",
        ],
    },
    "generic_no_gps": {
        "id": "generic_no_gps",
        "label": "Generic No-GPS / Phone-Paired Radio",
        "group": "Generic Fallbacks",
        "vendor": "Generic",
        "hardware_class": "no_gps",
        "mcu": "nrf52840",
        "radio": "sx1262",
        "max_tx_dbm": 22,
        "has_external_pa": False,
        "supports_rx_boost": True,
        "has_gps": False,
        "gps_chip": None,
        "optional_gps_pins": None,
        "display": "oled",
        "has_wifi": False,
        "has_psram": False,
        "range_test_supported": False,
        "has_solar_input": False,
        "battery_mah": None,
        "default_use_case": "phone_client",
        "flasher_target": "Match exact board on flasher.meshtastic.org",
        "hw_summary": "Generic phone-paired node (no onboard GPS • uses phone GNSS)",
        "advisories": [
            "No onboard GPS: enable 'Provide phone location to mesh' (Precise + Allow all the time).",
            "CLIENT_MUTE avoids competing with roof-antenna vehicle relays.",
        ],
    },
    "generic_tracker": {
        "id": "generic_tracker",
        "label": "Generic Screenless Compact Tracker",
        "group": "Generic Fallbacks",
        "vendor": "Generic",
        "hardware_class": "compact_tracker",
        "mcu": "nrf52840",
        "radio": "sx1262",
        "max_tx_dbm": 22,
        "has_external_pa": False,
        "supports_rx_boost": False,
        "has_gps": True,
        "gps_chip": "Onboard GNSS",
        "optional_gps_pins": None,
        "display": "none",
        "has_wifi": False,
        "has_psram": False,
        "range_test_supported": False,
        "has_solar_input": False,
        "battery_mah": 1000,
        "default_use_case": "standalone_tracker",
        "flasher_target": "Match exact board on flasher.meshtastic.org",
        "hw_summary": "Generic screenless battery tracker (nRF52840 • onboard GPS • strict Fixed PIN)",
        "advisories": [
            "Screenless device: ALWAYS enforce the group's non-default Fixed BLE PIN (never 123456).",
            "Rebroadcast NONE + RX boost OFF + GPS attempt cap stretches compact batteries to multi-day runtime.",
        ],
    },
}

# ---------------------------------------------------------------------------
# Axis 2: The 5 Deployment Use Cases (auto-adapted to device specs + region)
# ---------------------------------------------------------------------------

USE_CASE_PRESETS: Dict[str, Dict[str, Any]] = {
    "car_powered": {
        "label": "Car / Vehicle Powered",
        "short_label": "Car Powered",
        "summary": "Continuous 12V USB power. Full responsiveness, 30s smart GPS, RX boost ON, LED ON; promotes PA/PSRAM bases to CLIENT_BASE with Store & Forward.",
        "cadence": "normal",
        "advanced": False,
        "warning": "",
        "tak_role": "TeamMember",
        "tak_team": "Blue",
        "default_role_preset": "client",
        "advisories": [
            "Mount an external mag-mount or window-edge antenna outside the steel vehicle cab (+10–15 dB range).",
            "Keep Wi-Fi OFF while driving (enable only at camp for TCP access / rangetest.csv pull on ESP32 boards).",
        ],
    },
    "solar": {
        "label": "Solar / Fixed Relay",
        "short_label": "Solar Relay",
        "summary": "Stationary hilltop or camp mast relay. ROUTER_LATE, Fixed Position (no continuous GPS polling), LED off, strict BLE PIN, ESP32 light sleep if applicable.",
        "cadence": "solar_stationary",
        "advanced": True,
        "warning": "Stationary high-elevation camp/ridge relay ONLY. Never leave a ROUTER_LATE node inside a moving vehicle.",
        "tak_role": "TeamLead",
        "tak_team": "Green",
        "default_role_preset": "router_late",
        "advisories": [
            "Fixed Position disables continuous GNSS polling — enter the mast's lat/lon once in the Meshtastic app.",
            "Keep Wi-Fi strictly OFF on solar nodes to avoid draining the battery overnight.",
            "Replace default BLE PIN 123456 with the group's custom Fixed BLE PIN for unattended security.",
        ],
    },
    "battery_saving": {
        "label": "Battery Saving",
        "short_label": "Battery Saving",
        "summary": "Multi-day handheld autonomy. CLIENT_MUTE + rebroadcast NONE, RX boost OFF, 150m/120s smart GPS, 60s attempt cap, LED off, short screen timeout.",
        "cadence": "battery_saver",
        "advanced": False,
        "warning": "",
        "tak_role": "TeamMember",
        "tak_team": "Cyan",
        "default_role_preset": "tracker_beacon",
        "advisories": [
            "Rebroadcast NONE + RX boost OFF + 60s GPS attempt cap maximizes multi-day battery life.",
            "Lower TX cap and ESP32 light-sleep reduce peak draw when running off internal cells.",
        ],
    },
    "phone_client": {
        "label": "Phone Client / ATAK",
        "short_label": "Phone Client",
        "summary": "Paired continuously to a phone/tablet for messaging & ATAK. Sleep OFF for instant BLE/USB, normal cadence, RX boost ON; CLIENT_MUTE on no-GPS boards.",
        "cadence": "normal",
        "advanced": False,
        "warning": "",
        "tak_role": "TeamMember",
        "tak_team": "Blue",
        "default_role_preset": "client",
        "advisories": [
            "Power Saving Sleep is kept OFF so BLE/USB and ATAK Local TAK Server stay instantly responsive.",
            "On rough tracks, prefer USB-OTG between phone/tablet and radio to avoid Bluetooth disconnects.",
        ],
    },
    "standalone_tracker": {
        "label": "Standalone Tracker",
        "short_label": "Standalone Tracker",
        "summary": "Unattended pack/moto/recovery beacon. CLIENT_MUTE + rebroadcast NONE (stays reachable via BLE/OTA), RX boost OFF, 90s GPS cap, LED off, strict BLE PIN.",
        "cadence": "battery_saver",
        "advanced": False,
        "warning": "",
        "tak_role": "ForwardObserver",
        "tak_team": "Yellow",
        "default_role_preset": "tracker_beacon",
        "advisories": [
            "Uses CLIENT_MUTE + rebroadcast NONE instead of TRACKER sleep so BLE/OTA stay awake for remote checks.",
            "Mandatory non-default Fixed BLE PIN protects unattended trackers against unauthorized pairing.",
        ],
    },
}

# ---------------------------------------------------------------------------
# Legacy 5-Key Presets (kept for backwards compatibility with existing callers/UI)
# ---------------------------------------------------------------------------

HARDWARE_PRESETS: Dict[str, Dict[str, Any]] = {
    "gps_handheld": {
        "label": "Standard GPS Radio",
        "examples": "Heltec T114, Seeed Wio Tracker L1 Pro / E-Ink, LilyGO T-Beam / Supreme, T-Echo, T-Deck Plus, RAK4631 (w/ GPS), Heltec V3 (w/ GPS)",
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
        "advisories": list(DEVICE_CATALOG["generic_gps"]["advisories"]),
    },
    "pa_base": {
        "label": "High-Power PA Base (ESP32 + PA / PSRAM)",
        "examples": "Heltec WiFi LoRa 32 V4 (GC1109 PA), B&Q Station G2 / G3, LilyGO T-Beam 1W",
        "hw_summary": "External-PA ESP32 base (regional PA cap • PSRAM Store & Forward • Wi-Fi)",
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
        "advisories": list(DEVICE_CATALOG["generic_pa_base"]["advisories"]),
    },
    "no_gps": {
        "label": "No-GPS / Phone-Paired Radio",
        "examples": "Heltec MeshPocket, LilyGO TTGO LoRa32 / T3-S3, Heltec V3 (no GPS), Vision Master, Wireless Paper, base T-Deck",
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
        "advisories": list(DEVICE_CATALOG["generic_no_gps"]["advisories"]),
    },
    "compact_tracker": {
        "label": "Ultra-Compact / Screenless Tracker",
        "examples": "RAK WisMesh Tag, Seeed SenseCAP Card Tracker T1000-E / Pro",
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
        "advisories": list(DEVICE_CATALOG["generic_tracker"]["advisories"]),
    },
    "solar_relay": {
        "label": "Fixed Solar / Camp Hilltop Relay",
        "examples": "Seeed Solar Node, Heltec Mesh Solar, RAK4631 Solar Box, Mast-Mounted Heltec V3/V4",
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
        "advisories": list(DEVICE_CATALOG["seeed_solar_node"]["advisories"]),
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
        "cadence": "solar_stationary",
        "rx_boost_override": None,
        "tak_role": "TeamLead",
        "tak_team": "Green",
        "advanced": True,
        "warning": "Stationary high-elevation / camp solar relay ONLY. Never use ROUTER or ROUTER_LATE on a moving vehicle.",
        "summary": "Fixed hilltop/camp relay that rebroadcasts after normal clients if packets didn't already get through.",
    },
}

_HW_CLASS_TO_GENERIC_DEVICE = {
    "gps_handheld": "generic_gps",
    "pa_base": "generic_pa_base",
    "no_gps": "generic_no_gps",
    "compact_tracker": "generic_tracker",
    "solar_relay": "seeed_solar_node",
}

_ROLE_PRESET_TO_USE_CASE = {
    "client": "phone_client",
    "client_mute": "phone_client",
    "tracker_beacon": "standalone_tracker",
    "client_base": "car_powered",
    "router_late": "solar",
}


# ---------------------------------------------------------------------------
# Auto-Detection & Capability Helpers
# ---------------------------------------------------------------------------

def detect_device(hw_model: str) -> Dict[str, Any]:
    """Map a Meshtastic hwModel protobuf string to a specific DEVICE_CATALOG entry."""
    raw = str(hw_model or "").strip()
    up = raw.upper()
    if not up:
        spec = DEVICE_CATALOG["generic_gps"]
        return {
            "device_id": "generic_gps",
            "device_label": spec["label"],
            "hardware_class": spec["hardware_class"],
            "default_use_case": spec["default_use_case"],
            "detected": False,
            "hw_model": raw,
        }

    # Ordered most-specific -> generic to prevent substring collisions!
    match_rules: List[tuple[tuple[str, ...], str]] = [
        (("TBEAM_1_WATT", "T_BEAM_1_WATT", "TBEAM_1W"), "tbeam_1w"),
        (("HELTEC_V4", "HELTEC_V4_R8"), "heltec_v4"),
        (("STATION_G2", "STATION_G3"), "station_g2"),
        (("SEEED_SOLAR_NODE", "HELTEC_MESH_SOLAR"), "seeed_solar_node"),
        (("WIO_TRACKER_L1_EINK", "TRACKER_L1_EINK"), "wio_tracker_l1_eink"),
        (("WIO_TRACKER_L1", "TRACKER_L1"), "wio_tracker_l1_pro"),
        (("WISMESH_TAG",), "rak_wismesh_tag"),
        (("T1000_E", "T1000E", "TRACKER_T1000", "SENSECAP_T1000"), "seeed_t1000_e"),
        (("WISMESH_POCKET", "WISMESH_TAP"), "rak_wismesh_pocket"),
        (("HELTEC_MESH_POCKET", "MESH_POCKET", "MESHPOCKET"), "heltec_mesh_pocket"),
        (("T114",), "heltec_t114"),
        (("T_ECHO", "TECHO"), "lilygo_t_echo"),
        (("T_DECK", "TDECK"), "lilygo_tdeck_plus"),
        (("TBEAM", "T_BEAM"), "lilygo_tbeam"),
        (("RAK4631", "RAK3312", "WIO_WM1110"), "rak4631_gps"),
        (("WIRELESS_TRACKER",), "heltec_v3_gps"),
        (("VISION_MASTER", "WIRELESS_PAPER", "HELTEC_V3", "HELTEC_WSL"), "heltec_v3_nogps"),
        (("TLORA", "T3S3", "T3_S3", "LORA32"), "lilygo_t3s3"),
    ]
    for tokens, dev_id in match_rules:
        if any(tok in up for tok in tokens):
            spec = DEVICE_CATALOG[dev_id]
            return {
                "device_id": dev_id,
                "device_label": spec["label"],
                "hardware_class": spec["hardware_class"],
                "default_use_case": spec["default_use_case"],
                "detected": True,
                "hw_model": raw,
            }

    spec = DEVICE_CATALOG["generic_gps"]
    return {
        "device_id": "generic_gps",
        "device_label": spec["label"],
        "hardware_class": spec["hardware_class"],
        "default_use_case": spec["default_use_case"],
        "detected": False,
        "hw_model": raw,
    }


def detect_hardware_class(hw_model: str) -> Dict[str, Any]:
    """Backwards-compatible wrapper returning both hardware_class and specific device_id."""
    det = detect_device(hw_model)
    return {
        "hardware_class": det["hardware_class"],
        "device_id": det["device_id"],
        "device_label": det["device_label"],
        "default_use_case": det["default_use_case"],
        "detected": det["detected"],
        "hw_model": det["hw_model"],
    }


def get_region_defaults(region: str) -> Dict[str, Any]:
    return REGION_DEFAULTS.get(str(region or "EU_868").upper(), REGION_DEFAULTS["EU_868"])


def infer_device_id(profile: NodeProfile) -> str:
    if profile.device_id and profile.device_id in DEVICE_CATALOG:
        return profile.device_id
    legacy_key_map = {
        "lead_v4": "heltec_v4",
        "lead_base": "heltec_v4",
        "veh2_t114": "heltec_t114",
        "veh3_t114": "heltec_t114",
        "battery_handheld": "heltec_t114",
        "nav_pocket": "heltec_mesh_pocket",
        "scout_tag": "rak_wismesh_tag",
        "standalone_beacon": "rak_wismesh_tag",
        "wio_l1_pro": "wio_tracker_l1_pro",
        "mobile_gps": "wio_tracker_l1_pro",
        "camp_solar": "seeed_solar_node",
    }
    if profile.key in legacy_key_map:
        return legacy_key_map[profile.key]
    hw_cls = infer_hardware_class(profile)
    return _HW_CLASS_TO_GENERIC_DEVICE.get(hw_cls, "generic_gps")


def infer_use_case(profile: NodeProfile) -> str:
    if profile.use_case and profile.use_case in USE_CASE_PRESETS:
        return profile.use_case
    if profile.role == "ROUTER_LATE":
        return "solar"
    if profile.role == "CLIENT_BASE" or profile.store_forward_server:
        return "car_powered"
    if profile.role == "CLIENT_MUTE":
        if profile.rebroadcast_mode == "NONE":
            return "standalone_tracker" if profile.screen_on_secs == 0 else "battery_saving"
        return "phone_client"
    return "car_powered" if profile.key in ("veh2_t114", "veh3_t114") else "phone_client"


def get_device_spec(profile_or_device_id: Union[NodeProfile, str, None]) -> Dict[str, Any]:
    if isinstance(profile_or_device_id, NodeProfile):
        dev_id = infer_device_id(profile_or_device_id)
    elif isinstance(profile_or_device_id, str) and profile_or_device_id in DEVICE_CATALOG:
        dev_id = profile_or_device_id
    else:
        dev_id = "generic_gps"
    return DEVICE_CATALOG[dev_id]


def device_supports_wifi(profile: NodeProfile) -> bool:
    return bool(get_device_spec(profile).get("has_wifi")) or profile.key == "lead_v4" or profile.hardware_class == "pa_base"


def device_supports_v4_pins(profile: NodeProfile) -> bool:
    spec = get_device_spec(profile)
    return bool(spec.get("optional_gps_pins")) or profile.key == "lead_v4"


def infer_hardware_class(profile: NodeProfile) -> str:
    if profile.hardware_class and profile.hardware_class in HARDWARE_PRESETS:
        return profile.hardware_class
    if profile.device_id and profile.device_id in DEVICE_CATALOG:
        return DEVICE_CATALOG[profile.device_id]["hardware_class"]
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


def evaluate_compatibility(
    device_spec: Dict[str, Any],
    use_case: str,
    *,
    role: Optional[str] = None,
    has_gps: Optional[bool] = None,
    region: str = "EU_868",
) -> List[str]:
    """Return human-readable guardrail warnings for a Device x Use-Case pairing."""
    warnings: List[str] = []
    eff_gps = bool(device_spec.get("has_gps")) if has_gps is None else bool(has_gps)
    mcu = str(device_spec.get("mcu") or "").lower()
    has_pa = bool(device_spec.get("has_external_pa"))
    eff_role = role or ""

    if not eff_gps and use_case == "standalone_tracker":
        warnings.append(
            "No onboard GPS: this board cannot track unattended without a paired phone. Switch to Phone Client or add a GNSS module."
        )
    if mcu in ("esp32", "esp32s3") and use_case in ("solar", "battery_saving", "standalone_tracker"):
        warnings.append(
            "ESP32 draws ~8–10× more idle current than nRF52840. Power Saving Sleep is enabled automatically — size solar/battery accordingly, or consider an nRF52840 board (Wio L1 Pro, T114, RAK4631, Solar Node)."
        )
    if has_pa and use_case in ("battery_saving", "standalone_tracker"):
        reg = get_region_defaults(region)
        cap = min(int(reg["pa_tx_cap_dbm"]), 20)
        warnings.append(
            f"External PA draws heavy TX peak current — TX capped at {cap} dBm to stretch battery life. Never power on without an antenna."
        )
    if use_case == "solar" and eff_role in ("ROUTER_LATE", "ROUTER"):
        warnings.append(
            "Stationary high-elevation camp/ridge relay ONLY — never leave ROUTER_LATE inside a moving vehicle."
        )
    if not eff_gps and use_case == "solar":
        warnings.append(
            "No onboard GPS: configure Fixed Position coordinates once mounted on site."
        )
    return warnings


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


def _derive_use_case_defaults(
    dev: Dict[str, Any],
    use_case: str,
    reg: Dict[str, Any],
) -> Dict[str, Any]:
    """Compute optimal Meshtastic 2.8 settings for a specific (device, use_case, region)."""
    mcu = str(dev.get("mcu") or "nrf52840").lower()
    is_esp32 = mcu in ("esp32", "esp32s3")
    has_pa = bool(dev.get("has_external_pa"))
    has_psram = bool(dev.get("has_psram"))
    has_gps = bool(dev.get("has_gps"))
    supports_rx = bool(dev.get("supports_rx_boost", True))
    display = str(dev.get("display") or "none")
    has_screen = display != "none"
    pa_cap = int(reg["pa_tx_cap_dbm"])

    if use_case == "car_powered":
        role = "CLIENT_BASE" if (has_pa or has_psram) else "CLIENT"
        role_preset = "client_base" if role == "CLIENT_BASE" else "client"
        return {
            "role": role,
            "role_preset": role_preset,
            "rebroadcast_mode": "ALL",
            "secure_rebroadcast_mode": "LOCAL_ONLY",
            "tx_power": pa_cap if has_pa else 0,
            "rx_boosted_gain": True if supports_rx else False,
            "has_gps": has_gps,
            "fixed_position": False,
            "cadence": "normal",
            "gps_attempt_time": 120 if has_gps else 0,
            "smart_min_dist": 100,
            "neighbor_info_lora": True,
            "store_forward_server": bool(has_psram and role == "CLIENT_BASE"),
            "is_power_saving": False,
            "on_battery_shutdown_after_secs": 0,
            "wait_bluetooth_secs": 0,
            "ls_secs": 0,
            "min_wake_secs": 0,
            "screen_on_secs": 60 if has_screen else 0,
            "led_heartbeat_disabled": False,
            "favorite_other_convoy_nodes": role == "CLIENT_BASE",
            "tak_role": "TeamLead" if role == "CLIENT_BASE" else "TeamMember",
            "tak_team": "Blue",
        }

    if use_case == "solar":
        return {
            "role": "ROUTER_LATE",
            "role_preset": "router_late",
            "rebroadcast_mode": "ALL",
            "secure_rebroadcast_mode": "LOCAL_ONLY",
            "tx_power": min(pa_cap, 22) if has_pa else 0,
            "rx_boosted_gain": (True if (supports_rx and not is_esp32) else False),
            "has_gps": has_gps,
            "fixed_position": True,
            "cadence": "solar_stationary",
            "gps_attempt_time": 60 if has_gps else 0,
            "smart_min_dist": 100,
            "neighbor_info_lora": True,
            "store_forward_server": False,
            "is_power_saving": True if is_esp32 else False,
            "on_battery_shutdown_after_secs": 0,
            "wait_bluetooth_secs": 60 if is_esp32 else 0,
            "ls_secs": 300 if is_esp32 else 0,
            "min_wake_secs": 10 if is_esp32 else 0,
            "screen_on_secs": 15 if has_screen else 0,
            "led_heartbeat_disabled": True,
            "favorite_other_convoy_nodes": False,
            "tak_role": "TeamLead",
            "tak_team": "Green",
        }

    if use_case == "battery_saving":
        screen_secs = 0 if not has_screen else (60 if display == "eink" else 30)
        return {
            "role": "CLIENT_MUTE",
            "role_preset": "tracker_beacon",
            "rebroadcast_mode": "NONE",
            "secure_rebroadcast_mode": "NONE",
            "tx_power": min(pa_cap, 20) if has_pa else 0,
            "rx_boosted_gain": False,
            "has_gps": has_gps,
            "fixed_position": False,
            "cadence": "battery_saver",
            "gps_attempt_time": 60 if has_gps else 0,
            "smart_min_dist": 150,
            "neighbor_info_lora": False,
            "store_forward_server": False,
            "is_power_saving": True if is_esp32 else False,
            "on_battery_shutdown_after_secs": 0,
            "wait_bluetooth_secs": 60 if is_esp32 else 0,
            "ls_secs": 300 if is_esp32 else 0,
            "min_wake_secs": 10 if is_esp32 else 0,
            "screen_on_secs": screen_secs,
            "led_heartbeat_disabled": True,
            "favorite_other_convoy_nodes": False,
            "tak_role": "TeamMember",
            "tak_team": "Cyan",
        }

    if use_case == "standalone_tracker":
        return {
            "role": "CLIENT_MUTE",
            "role_preset": "tracker_beacon",
            "rebroadcast_mode": "NONE",
            "secure_rebroadcast_mode": "NONE",
            "tx_power": min(pa_cap, 20) if has_pa else 0,
            "rx_boosted_gain": False,
            "has_gps": has_gps,
            "fixed_position": False,
            "cadence": "battery_saver",
            "gps_attempt_time": 90 if has_gps else 0,
            "smart_min_dist": 100,
            "neighbor_info_lora": False,
            "store_forward_server": False,
            "is_power_saving": True if is_esp32 else False,
            "on_battery_shutdown_after_secs": 0,
            "wait_bluetooth_secs": 60 if is_esp32 else 0,
            "ls_secs": 300 if is_esp32 else 0,
            "min_wake_secs": 10 if is_esp32 else 0,
            "screen_on_secs": 15 if has_screen else 0,
            "led_heartbeat_disabled": True,
            "favorite_other_convoy_nodes": False,
            "tak_role": "ForwardObserver",
            "tak_team": "Yellow",
        }

    # Default: phone_client
    role = "CLIENT" if has_gps else "CLIENT_MUTE"
    role_preset = "client" if role == "CLIENT" else "client_mute"
    return {
        "role": role,
        "role_preset": role_preset,
        "rebroadcast_mode": "ALL",
        "secure_rebroadcast_mode": "LOCAL_ONLY",
        "tx_power": pa_cap if has_pa else 0,
        "rx_boosted_gain": True if supports_rx else False,
        "has_gps": has_gps,
        "fixed_position": False,
        "cadence": "normal",
        "gps_attempt_time": 120 if has_gps else 0,
        "smart_min_dist": 100,
        "neighbor_info_lora": role == "CLIENT",
        "store_forward_server": False,
        "is_power_saving": False,
        "on_battery_shutdown_after_secs": 0,
        "wait_bluetooth_secs": 0,
        "ls_secs": 0,
        "min_wake_secs": 0,
        "screen_on_secs": 60 if has_screen else 0,
        "led_heartbeat_disabled": False,
        "favorite_other_convoy_nodes": False,
        "tak_role": "TeamMember",
        "tak_team": "Blue" if role == "CLIENT" else "Cyan",
    }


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
    *,
    device_id: Optional[str] = None,
    use_case: Optional[str] = None,
    region: str = "EU_868",
    role: Optional[str] = None,
    fixed_position: Optional[bool] = None,
    gps_attempt_time: Optional[int] = None,
    is_power_saving: Optional[bool] = None,
    on_battery_shutdown_after_secs: Optional[int] = None,
    screen_on_secs: Optional[int] = None,
    led_heartbeat_disabled: Optional[bool] = None,
    node_info_broadcast_secs: Optional[int] = None,
) -> NodeProfile:
    """Compose an optimal NodeProfile from Device x Use-Case x Region + explicit overrides."""
    # Resolve Device ID (explicit device_id wins; otherwise fall back from legacy hardware_class)
    if device_id and device_id in DEVICE_CATALOG:
        eff_dev_id = device_id
    else:
        eff_dev_id = _HW_CLASS_TO_GENERIC_DEVICE.get(hardware_class, "generic_gps")
    dev = DEVICE_CATALOG[eff_dev_id]
    hw_key = dev["hardware_class"] if dev["hardware_class"] in HARDWARE_PRESETS else "gps_handheld"
    reg = get_region_defaults(region)

    # Resolve Use Case (explicit use_case wins; otherwise derive from legacy role_preset or device default)
    if use_case and use_case in USE_CASE_PRESETS:
        eff_uc = use_case
    elif role_preset and role_preset in ROLE_PRESETS:
        eff_uc = _ROLE_PRESET_TO_USE_CASE.get(role_preset, dev["default_use_case"])
    else:
        eff_uc = dev["default_use_case"]
    uc = USE_CASE_PRESETS[eff_uc]

    d = _derive_use_case_defaults(dev, eff_uc, reg)

    # If a legacy role_preset was explicitly provided WITHOUT explicit use_case, respect its role semantics
    eff_rp_key = d["role_preset"]
    eff_role = d["role"]
    eff_rb = d["rebroadcast_mode"]
    eff_sec_rb = d["secure_rebroadcast_mode"]
    eff_ni = d["neighbor_info_lora"]
    eff_sf = d["store_forward_server"]
    eff_fav = d["favorite_other_convoy_nodes"]
    eff_cadence = d["cadence"]
    eff_rx = d["rx_boosted_gain"]
    eff_tak_role = d["tak_role"]
    eff_tak_team = d["tak_team"]

    if role_preset and role_preset in ROLE_PRESETS and use_case is None:
        rp = ROLE_PRESETS[role_preset]
        eff_rp_key = role_preset
        eff_role = rp["role"]
        eff_rb = rp["rebroadcast_mode"]
        eff_sec_rb = rp["secure_rebroadcast_mode"]
        eff_ni = bool(rp["neighbor_info_lora"])
        eff_sf = bool(rp["store_forward_server"]) and bool(dev["has_psram"])
        eff_fav = bool(rp["favorite_other_convoy_nodes"])
        eff_cadence = rp["cadence"]
        if rp["rx_boost_override"] is not None:
            eff_rx = bool(rp["rx_boost_override"])
        eff_tak_role = rp["tak_role"]
        eff_tak_team = rp["tak_team"]

    if role:
        eff_role = role
    if cadence and cadence in CADENCE_PRESETS:
        eff_cadence = cadence
    cad = CADENCE_PRESETS[eff_cadence]

    eff_has_gps = bool(d["has_gps"]) if has_gps is None else bool(has_gps)
    eff_fixed_pos = bool(d["fixed_position"]) if fixed_position is None else bool(fixed_position)
    eff_tx = int(d["tx_power"]) if tx_power is None else int(tx_power)
    if rx_boosted_gain is not None:
        eff_rx = bool(rx_boosted_gain)

    if rebroadcast_mode in ("ALL", "LOCAL_ONLY", "NONE"):
        eff_rb = rebroadcast_mode
        eff_sec_rb = "NONE" if rebroadcast_mode == "NONE" else "LOCAL_ONLY"

    if store_forward_server is not None:
        eff_sf = bool(store_forward_server)

    eff_gps_attempt = (
        int(gps_attempt_time)
        if gps_attempt_time is not None
        else (int(d["gps_attempt_time"]) if eff_has_gps else 0)
    )
    eff_ps = bool(d["is_power_saving"]) if is_power_saving is None else bool(is_power_saving)
    eff_shutdown = (
        int(d["on_battery_shutdown_after_secs"])
        if on_battery_shutdown_after_secs is None
        else int(on_battery_shutdown_after_secs)
    )
    eff_screen = int(d["screen_on_secs"]) if screen_on_secs is None else int(screen_on_secs)
    eff_led_off = bool(d["led_heartbeat_disabled"]) if led_heartbeat_disabled is None else bool(led_heartbeat_disabled)
    eff_ni_secs = int(cad["node_info_broadcast_secs"]) if node_info_broadcast_secs is None else int(node_info_broadcast_secs)
    is_esp32 = str(dev.get("mcu") or "").lower() in ("esp32", "esp32s3")
    eff_wait_bt = int(d["wait_bluetooth_secs"]) or (60 if (eff_ps and is_esp32) else 0)
    eff_ls = int(d["ls_secs"]) or (300 if (eff_ps and is_esp32) else 0)
    eff_min_wake = int(d["min_wake_secs"]) or (10 if (eff_ps and is_esp32) else 0)

    default_short = {
        "car_powered": "CAR1",
        "solar": "SOLR",
        "battery_saving": "BAT1",
        "phone_client": "MOB1",
        "standalone_tracker": "TRK1",
    }.get(eff_uc, "GRP1")
    eff_long = (long_name or "").strip().encode("utf-8")[:24].decode("utf-8", errors="ignore") or f"Convoy {uc['short_label']}"[:24]
    eff_short = (short_name or "").strip()[:4] or default_short
    eff_label = (label or "").strip() or f"{dev['label']} ({uc['short_label']})"

    compat_warnings = evaluate_compatibility(dev, eff_uc, role=eff_role, has_gps=eff_has_gps, region=region)
    advisories: List[str] = []
    for item in list(compat_warnings) + list(uc.get("advisories") or []) + list(dev.get("advisories") or []):
        if item and item not in advisories:
            advisories.append(item)

    if not eff_has_gps and dev["has_gps"]:
        advisories.append("GPS overridden to NOT_PRESENT — enable phone location sharing in the Meshtastic app.")
    if eff_sf and not dev["has_psram"]:
        advisories.append("Store & Forward server requires an ESP32 board with PSRAM (e.g. Heltec V4 / Station G2 / T-Beam).")

    pins = dev.get("optional_gps_pins")
    return NodeProfile(
        key=key,
        label=eff_label,
        hw_summary=dev["hw_summary"],
        vehicle_role=f"{uc['label']} • {eff_role}",
        device_id=eff_dev_id,
        use_case=eff_uc,
        hardware_class=hw_key,
        role_preset=eff_rp_key,
        cadence=eff_cadence,
        long_name=eff_long,
        short_name=eff_short,
        role=eff_role,
        rebroadcast_mode=eff_rb,
        secure_rebroadcast_mode=eff_sec_rb,
        tx_power=eff_tx,
        rx_boosted_gain=eff_rx,
        has_gps=eff_has_gps,
        gps_mode="ENABLED" if eff_has_gps else "NOT_PRESENT",
        fixed_position=eff_fixed_pos,
        gps_update_interval=int(cad["gps_update_interval"]) if eff_has_gps else 0,
        gps_attempt_time=eff_gps_attempt,
        smart_min_dist=int(d["smart_min_dist"]) if cadence is None else int(cad["smart_min_dist"]),
        smart_min_interval=int(cad["smart_min_interval"]),
        position_broadcast_secs=int(cad["position_broadcast_secs"]),
        device_telemetry_interval=int(cad["device_telemetry_interval"]),
        node_info_broadcast_secs=eff_ni_secs,
        led_heartbeat_disabled=eff_led_off,
        is_power_saving=eff_ps,
        on_battery_shutdown_after_secs=eff_shutdown,
        wait_bluetooth_secs=eff_wait_bt if eff_ps else 0,
        ls_secs=eff_ls if eff_ps else 0,
        min_wake_secs=eff_min_wake if eff_ps else 0,
        neighbor_info_lora=bool(eff_ni),
        neighbor_info_interval=14400,
        store_forward_server=eff_sf,
        sf_records=200,
        sf_history_return_max=25,
        sf_history_return_window=240,
        sf_heartbeat=False,
        tak_role=eff_tak_role,
        tak_team=eff_tak_team,
        screen_on_secs=eff_screen,
        wifi_enabled_default=False,
        range_test_supported=bool(dev["range_test_supported"]),
        gps_pins=GpsPinConfig(**pins) if pins else None,
        favorite_other_convoy_nodes=bool(eff_fav),
        advisories=advisories,
        compatibility_warnings=compat_warnings,
    )
