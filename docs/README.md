# Convoy Mesh Ops — Field Manual & Settings Reference

Welcome to the offline field documentation bundled directly inside **Convoy Mesh Ops** (also viewable on GitHub under `docs/`). Every setting documented here matches the live 3-axis **Device Catalog × Use Case × Region** presets and audit rules enforced by [`app/device_catalog.py`](../app/device_catalog.py) and [`app/profiles.py`](../app/profiles.py).

## Documentation Index

| Page | What It Covers |
| :--- | :--- |
| **[`USE_CASE_PRESETS.md`](USE_CASE_PRESETS.md)** | **Full matrix & justification for every preset setting:** `car_powered`, `solar`, `battery_saving`, `phone_client`, and `standalone_tracker` — including ESP32 vs nRF52840 sleep, GPS caps, `CLIENT_MUTE`+`NONE` vs `TRACKER`, and compatibility guardrails. |
| **[`DEVICE_SETTINGS.md`](DEVICE_SETTINGS.md)** | **18 specific boards + 4 generic fallbacks:** MCU, radio/PA, GPS, display, battery/solar, PSRAM, Wi-Fi, flasher target, hardware quirks, both Starter Packs (Generic & Sahara), and updated Python CLI fallbacks. |
| **[`JOINING_THE_CONVOY.md`](JOINING_THE_CONVOY.md)** | **Start here if joining a closed group:** flashing Meshtastic `2.8.4`, importing sanitized `convoy_guest_invite.json`, picking Device + Use Case, verifying `PASS`, and pairing ATAK-CIV 2.8. |
| **[`ANDROID_ATAK_SETUP.md`](ANDROID_ATAK_SETUP.md)** | **Complete Android phone/tablet guide:** Meshtastic `2.8.x` permissions & pairing, ATAK-CIV Local TAK Server (`127.0.0.1:8089`), Offline OpenTopoMap `.mbtiles`, GPX routes & Airplane Mode test. |
| **[`RADIO_ARCHITECTURE.md`](RADIO_ARCHITECTURE.md)** | Meshtastic `2.8` breaking changes, **all 13 regional `LONG_FAST` slots / ERP / duty-cycle caps**, why **Private Ch 0 + Public Ch 1** beats the reverse, Mode A vs Mode B, airtime budget, and PKI/BLE security. |
| **[`ATAK_AND_OFFLINE_MAPS.md`](ATAK_AND_OFFLINE_MAPS.md)** | Native Meshtastic `2.8` **Local TAK Server** (`127.0.0.1:8089`, no legacy plugin), telemetry & RF signal logging, bundled **Morocco 2027** demo/expedition GPX routes (including the MO4 F6 KM218 warning), and **Offline OpenTopoMap** pack extension. |

---

## 60-Second Default Starter Fleet Cheat Sheet

Out of the box, **Convoy Mesh Ops** loads a **generic 5-use-case starter fleet** (one node demonstrating each deployment profile). You can also switch to the classic **Sahara 5-Radio Starter Pack** (`lead_v4`, `veh2_t114`, `veh3_t114`, `nav_pocket`, `scout_tag`) in one click from **Fleet Setup → Load Pack**.

| Profile Key | Use Case | Default Board | Role | Rebroadcast (A / B) | GPS / Pos | Sleep (`is_power_saving`) |
| :--- | :--- | :--- | :--- | :--- | :--- | :---: |
| **`lead_base`** | `car_powered` | Heltec V4 *(ESP32-S3, PA, PSRAM)* | `CLIENT_BASE` + S&F | `ALL` / `LOCAL_ONLY` | Onboard L76K | `false` |
| **`mobile_gps`** | `phone_client` | Seeed Wio Tracker L1 Pro *(nRF52840)* | `CLIENT` | `ALL` / `LOCAL_ONLY` | Onboard L76K | `false` |
| **`battery_handheld`** | `battery_saving` | Heltec T114 *(nRF52840)* | `CLIENT_MUTE` | **`NONE` / `NONE`** | Onboard L76K *(60s cap)* | `false` *(nRF52)* |
| **`standalone_beacon`** | `standalone_tracker` | RAK WisMesh Tag *(nRF52840, IP66)* | `CLIENT_MUTE` | **`NONE` / `NONE`** | Onboard AT6558R *(90s cap)* | `false` *(nRF52)* |
| **`camp_solar`** | `solar` | Seeed Solar Node *(nRF52840)* | `ROUTER_LATE` | `ALL` / `LOCAL_ONLY` | **Fixed Pos** (`NOT_PRESENT`) | `false` *(nRF52)* |

**Shared Fleet Radio Values (region defaults shown for `EU_868`; auto-updates for all 13 regions):**
- Region: **`EU_868`** (`869.40 – 869.65 MHz`, **Slot `1` = `869.525 MHz`**, 10% duty cycle, PA cap `22 dBm`)
- Preset: **`LONG_FAST`** in Mode A (`MEDIUM_FAST` or `LONG_MODERATE` optional in Mode B)
- Hop Limit: **`3`**
- Ch 0 (`PRIMARY`): **`Convoy`** — random 32-byte AES-256 PSK, `position_precision = 32` (exact GPS)
- Ch 1 (`SECONDARY`): **`LongFast`** (`AQ==`), `position_precision = 0` (no leak), `is_muted = true` *(disabled in Mode B)*
- Device Telemetry: **`enabled = true`** *(OFF by default on fresh `2.8`!)*
- MQTT: `ignore_mqtt = true`, `config_ok_to_mqtt = false`, `uplink = false`, `downlink = false`
- Bluetooth: **`FIXED_PIN`** with your own random 6-digit PIN *(audit `FAIL` if left `123456` on solar, standalone tracker, or screenless nodes)*

---

## Top 5 Meshtastic 2.8 Gotchas

1. **Silent until Region is set** — On fresh `2.8` firmware, nodes refuse to transmit until `lora.region` is explicitly written.
2. **Position & Telemetry default to OFF** — Upgrading or factory-resetting to `2.8` disables `device_telemetry_enabled` and public position broadcasts. Convoy Mesh Ops explicitly turns telemetry back ON and audits for it.
3. **Node IDs come from the PKI Public Key** — Wiping private keys generates a brand-new Node ID (`!xxxxxxxx`). Never restore Radio A's raw YAML backup onto Radio B (Key-Guard prevents accidental identity cloning).
4. **Legacy Meshtastic ATAK Plugin is dead on App 2.8** — App `2.8` removed the cross-process AIDL API. Use the built-in **Local TAK Server (`127.0.0.1:8089`)** with stock **ATAK-CIV** instead.
5. **Long Names capped at 24 UTF-8 bytes** — Longer names are silently truncated. Keep callsigns crisp (`BASE`, `MOB1`, `BAT1`, `TRK1`, `SOLR`).
