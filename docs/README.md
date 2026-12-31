# Sahara Mesh Ops — Field Manual & Settings Reference

Welcome to the offline field documentation bundled directly inside **Sahara Mesh Ops** (also viewable on GitHub under `docs/`). Every setting documented here matches the live presets, hardware catalog, and audit rules enforced by `app/profiles.py` and `app/device_catalog.py`.

## Documentation Index

| Page | What It Covers |
| :--- | :--- |
| **[`JOINING_THE_CONVOY.md`](JOINING_THE_CONVOY.md)** | **Start here if joining a closed group:** flashing Meshtastic `2.8.4`, importing sanitized `sahara_guest_invite.json`, adding/provisioning any supported device, verifying `PASS`, and pairing ATAK-CIV 2.8. |
| **[`ANDROID_ATAK_SETUP.md`](ANDROID_ATAK_SETUP.md)** | **Complete Android phone/tablet guide:** Meshtastic `2.8.x` permissions & pairing, ATAK-CIV Local TAK Server (`127.0.0.1:8089`), Offline OpenTopoMap `.mbtiles`, Morocco 2027 GPX routes & Airplane Mode test. |
| **[`RADIO_ARCHITECTURE.md`](RADIO_ARCHITECTURE.md)** | Meshtastic 2.8 breaking changes, `EU_868` Slot `1` RF design, why **Private Ch 0 + Public Ch 1** beats the reverse, Mode A vs Mode B switching, EU 10% duty-cycle budget, and PKI/BLE security. |
| **[`DEVICE_SETTINGS.md`](DEVICE_SETTINGS.md)** | Master 5-radio side-by-side matrix (`SCV4`, `SCT1`, `SCT2`, `SCPK`, `SCTK`), deep rationale for every single hardware setting, desert heat/antenna warnings, and manual Android / CLI fallback commands. |
| **[`ATAK_AND_OFFLINE_MAPS.md`](ATAK_AND_OFFLINE_MAPS.md)** | Native Meshtastic 2.8 **Local TAK Server** (`127.0.0.1:8089`, no legacy plugin), telemetry & RF signal logging, all 5 imported **Morocco 2027** expedition routes (including the MO4 F6 KM218 warning), and **Offline OpenTopoMap** pack extension. |

---

## 60-Second Fleet Cheat Sheet

| Node | Long / Short | Hardware | Role | Rebroadcast (A / B) | GPS | TX Power | RX Boost |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **Lead Base** | `SC Excess Thermal Margin` / `SCV4` | Heltec V4 (ESP32-S3, PSRAM, PA) | `CLIENT_BASE` | `ALL` / `LOCAL_ONLY` | Onboard L76K | `22 dBm` *(cap)* | `ON` |
| **Vehicle 2** | `SC Minimal Current Draw` / `SCT1` | Heltec T114 (nRF52840) | `CLIENT` | `ALL` / `LOCAL_ONLY` | Onboard L76K | `0` *(22 dBm max)* | `ON` |
| **Vehicle 3** | `SC Last Over The Dune` / `SCT2` | Heltec T114 (nRF52840) | `CLIENT` | `ALL` / `LOCAL_ONLY` | Onboard L76K | `0` *(22 dBm max)* | `ON` |
| **Navigator** | `SC No Fixed Coordinates` / `SCPK` | Heltec MeshPocket (nRF52840) | `CLIENT_MUTE` | N/A *(muted)* | **Phone GPS** (`NOT_PRESENT`) | `0` *(22 dBm max)* | `ON` |
| **Scout Beacon** | `SC Quietly Confident` / `SCTK` | RAK WisMesh Tag (nRF52840, IP66) | `CLIENT_MUTE` | `NONE` / `NONE` | Onboard AT6558R | `0` *(22 dBm max)* | `OFF` |

**Shared Fleet Radio Values:**
- Region: **`EU_868`** (`869.40 – 869.65 MHz`, **Slot `1` = `869.525 MHz`**)
- Preset: **`LONG_FAST`** in Mode A (`MEDIUM_FAST` or `LONG_MODERATE` optional in Mode B)
- Hop Limit: **`3`**
- Ch 0 (`PRIMARY`): **`Convoy`** — random 32-byte AES-256 PSK, `position_precision = 32` (exact GPS)
- Ch 1 (`SECONDARY`): **`LongFast`** (`AQ==`), `position_precision = 0` (no leak), `is_muted = true` *(disabled in Mode B)*
- Device Telemetry: **`enabled = true`** *(OFF by default on fresh 2.8!)*
- MQTT: `ignore_mqtt = true`, `config_ok_to_mqtt = false`, `uplink = false`, `downlink = false`
- Bluetooth: **`FIXED_PIN`** with your own random 6-digit PIN *(never leave `123456` on the screenless RAK Tag)*

### Supported Hardware Classes & Role Sub-Profiles (`app/device_catalog.py`)

When adding any device via **Fleet Setup → + Add Device** or **Tailor Guest Invite…**, combine a **Hardware Class** with a **Role Sub-Profile**:

- **Hardware Classes:** `gps_handheld` (*T114, T-Beam, T-Echo, T-Deck Plus, RAK4631 w/ GPS, Heltec V3 w/ GPS*), `pa_base` (*Heltec V4, Station G2 — 22 dBm PA cap, PSRAM S&F, Wi-Fi/TCP*), `no_gps` (*MeshPocket, TTGO LoRa32 / T3-S3, Heltec V3 no-GPS, base T-Deck*), `compact_tracker` (*RAK WisMesh Tag, Seeed T1000-E — RX boost OFF, strict Fixed PIN*), `solar_relay` (*fixed mast/solar box — strict Fixed PIN*).
- **Role Sub-Profiles:** `client` (`CLIENT`, mobile/vehicle), `client_mute` (`CLIENT_MUTE`, pocket/phone-GPS), `tracker_beacon` (`CLIENT_MUTE`, `rebroadcast=NONE`, RX boost OFF, battery-saver cadence), `client_base` (`CLIENT_BASE`, roof-antenna relay prioritizing favorites + PSRAM S&F), `router_late` (`ROUTER_LATE`, *stationary hilltop/camp solar relay ONLY*).

---

## Top 5 Meshtastic 2.8 Gotchas

1. **Silent until Region is set** — On fresh 2.8 firmware, nodes refuse to transmit until `lora.region` (`EU_868`) is explicitly written.
2. **Position & Telemetry default to OFF** — Upgrading or factory-resetting to 2.8 disables `device_telemetry_enabled` and public position broadcasts. Sahara Mesh Ops explicitly turns telemetry back ON and audits for it.
3. **Node IDs come from the PKI Public Key** — Wiping private keys generates a brand-new Node ID (`!xxxxxxxx`). Never restore Radio A's raw YAML backup onto Radio B (Key-Guard prevents accidental identity cloning).
4. **Legacy Meshtastic ATAK Plugin is dead on App 2.8** — App 2.8 removed the cross-process AIDL API. Use the built-in **Local TAK Server (`127.0.0.1:8089`)** with stock **ATAK-CIV** instead.
5. **Long Names capped at 24 UTF-8 bytes** — Longer names are silently truncated. Keep callsigns crisp (`SCV4`, `SCT1`, `SCT2`, `SCPK`, `SCTK`).
