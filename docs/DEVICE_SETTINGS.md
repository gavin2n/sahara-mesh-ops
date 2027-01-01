# Hardware Catalog & Device Settings Matrix

Every board entry below matches [`app/device_catalog.py`](../app/device_catalog.py) (`DEVICE_CATALOG`), auto-detects from Meshtastic `hwModel` strings (ordered most-specific first to avoid substring collisions like `TBEAM_1_WATT` vs `TBEAM` or `WISMESH_POCKET` vs `HELTEC_MESH_POCKET`), and pairs with any of the 5 use cases in **[`USE_CASE_PRESETS.md`](USE_CASE_PRESETS.md)**.

---

## 1. Full Supported Device Catalog (18 Specific Boards + 4 Generic Fallbacks)

### ESP32 External-PA Bases *(High-Power Roof / Base Vehicles — Never Power Without Antenna!)*

| `device_id` | Board | MCU / Radio (Max TX) | GPS Chip | Display | PSRAM / S&F | Wi-Fi / `rangetest.csv` | Default Use Case | Flasher Target |
| :--- | :--- | :--- | :--- | :---: | :---: | :---: | :--- | :--- |
| **`heltec_v4`** | Heltec WiFi LoRa 32 V4 | ESP32-S3 / SX1262 + GC1109 PA (28 dBm) | L76K *(pins 39/38/34)* | OLED | Yes | Yes | `car_powered` | `Heltec V4` |
| **`station_g2`** | B&Q Station G2 / G3 | ESP32-S3 / SX1262 + High-Power PA (30 dBm+) | External GNSS | OLED | Yes | Yes | `car_powered` | `Station G2` |
| **`tbeam_1w`** | LilyGO T-Beam 1W | ESP32-S3 / SX1262 + 1W PA (30 dBm) | L76K / NEO-M8N | OLED | Yes | Yes | `car_powered` | `LilyGO T-Beam 1W` |

> **GPS pin guard:** Only **`heltec_v4`** exposes the optional **`Apply Heltec V4 L76K pins (rx=39, tx=38, en=34)`** override. Never apply V4 pin numbers to Station G2/G3 or T-Beam 1W.

### nRF52840 GPS Handhelds *(Low-Power Multi-Day Field Radios)*

| `device_id` | Board | Radio (Max TX) | GPS Chip | Display | Battery / Solar | RX Boost | Default Use Case | Flasher Target |
| :--- | :--- | :--- | :--- | :---: | :--- | :---: | :--- | :--- |
| **`wio_tracker_l1_pro`** | Seeed Wio Tracker L1 Pro | SX1262 (22 dBm) | L76K | 1.3" OLED + Joystick | 2000 mAh + 5V/1A Solar | Yes | `phone_client` | `Seeed Wio Tracker L1` |
| **`wio_tracker_l1_eink`** | Seeed Wio Tracker L1 E-Ink | SX1262 (22 dBm) | L76K | 2.13" E-Ink | 2000 mAh + 5V/1A Solar | Yes | `battery_saving` | `Seeed Wio Tracker L1 E-Ink` |
| **`heltec_t114`** | Heltec Mesh Node T114 | SX1262 (22 dBm) | L76K | Color TFT | Solar/USB-C | Yes | `car_powered` | `Heltec T114` |
| **`lilygo_t_echo`** | LilyGO T-Echo / Plus / Lite | SX1262 (22 dBm) | L76K | E-Ink | 850 mAh | Yes | `battery_saving` | `LilyGO T-Echo` |
| **`rak4631_gps`** | RAK4631 WisBlock (w/ GPS) | SX1262 (22 dBm) | RAK12500 (M8Q) | Optional OLED | Native Solar | Yes | `solar` | `RAK4631` |
| **`rak_wismesh_pocket`** | RAK WisMesh Pocket / Tap | SX1262 (22 dBm) | Internal GNSS | OLED | 3200 mAh | Yes | `phone_client` | `RAK WisMesh Pocket` |

> **nRF52840 note:** All nRF52840 boards have **no Wi-Fi**, **no PSRAM** (no Store & Forward server), **no on-flash `rangetest.csv`**, and allow **one active API client at a time** — unplug USB before pairing a phone over BLE.

### nRF52840 Compact, Solar & No-GPS Boards

| `device_id` | Board | Radio (Max TX) | GPS Chip | Display | Battery / Solar | RX Boost | Default Use Case | Flasher Target |
| :--- | :--- | :--- | :--- | :---: | :--- | :---: | :--- | :--- |
| **`heltec_mesh_pocket`** | Heltec MeshPocket | SX1262 (22 dBm) | **None** *(phone GPS)* | E-Ink | 5000 mAh Qi2 Powerbank | Yes | `phone_client` | `Heltec MeshPocket` |
| **`rak_wismesh_tag`** | RAK WisMesh Tag | SX1262 (22 dBm) | AT6558R | **None** *(screenless)* | 1000 mAh (IP66) | **No** *(flag OFF)* | `standalone_tracker` | `RAK WisMesh Tag` |
| **`seeed_t1000_e`** | Seeed SenseCAP T1000-E / Pro | LR1110 (22 dBm) | LR1110 GNSS | **None** *(screenless)* | 700 mAh (IP65) | **No** *(LR1110)* | `standalone_tracker` | `Seeed T1000-E` |
| **`seeed_solar_node`** | Seeed Solar Node / Heltec Mesh Solar | SX1262 (22 dBm) | **None** *(use Fixed Pos)* | **None** *(screenless)* | 3000 mAh + Solar | Yes | `solar` | `Seeed SenseCAP Solar Node / Heltec Mesh Solar` |

> **Don't confuse the two "Pockets":** **`rak_wismesh_pocket`** has onboard GNSS (`ENABLED`); **`heltec_mesh_pocket`** does **not** (`NOT_PRESENT` — relies on paired phone GPS). `detect_device()` matches `WISMESH_POCKET` *before* `MESH_POCKET` so neither is misclassified.

### ESP32 / ESP32-S3 Handhelds & No-GPS Boards

| `device_id` | Board | MCU / Radio | GPS Chip | Display | PSRAM / S&F | Wi-Fi / `rangetest.csv` | Default Use Case | Flasher Target |
| :--- | :--- | :--- | :--- | :---: | :---: | :---: | :--- | :--- |
| **`lilygo_tbeam`** | LilyGO T-Beam / Supreme | ESP32 / S3 • SX1262/76 | NEO-6M / M8N / L76K | OLED | Yes *(3000mAh 18650)* | Yes | `car_powered` | `LilyGO T-Beam / T-Beam S3 Core` |
| **`lilygo_tdeck_plus`** | LilyGO T-Deck Plus / Pro | ESP32-S3 • SX1262 | Internal GNSS | TFT + KB | Yes *(2000mAh)* | Yes | `car_powered` | `LilyGO T-Deck` |
| **`heltec_v3_gps`** | Heltec Wireless Tracker / V3 (w/ GPS) | ESP32-S3 • SX1262 | UC6580 / External | TFT | **No** | Yes | `car_powered` | `Heltec Wireless Tracker / V3` |
| **`heltec_v3_nogps`** | Heltec V3 / Vision Master / Wireless Paper | ESP32-S3 • SX1262 | **None** | OLED / E-Ink | **No** | Yes | `phone_client` | `Heltec V3 / Vision Master / Wireless Paper` |
| **`lilygo_t3s3`** | LilyGO TTGO LoRa32 / T3-S3 | ESP32 / S3 • SX1262/76 | **None** | OLED | Yes | Yes | `phone_client` | `LilyGO T3-S3 / TLora V2.1` |

### Generic Fallbacks

| `device_id` | Label | Default Capability Assumptions | Default Use Case |
| :--- | :--- | :--- | :--- |
| **`generic_gps`** | Generic GPS Radio | nRF52840-safe baseline, SX1262 (22 dBm), onboard GNSS, OLED, no Wi-Fi/PSRAM | `phone_client` |
| **`generic_pa_base`** | Generic High-Power PA Base | ESP32-S3, external PA (28 dBm), GNSS, OLED, Wi-Fi, PSRAM Store & Forward | `car_powered` |
| **`generic_no_gps`** | Generic No-GPS / Phone-Paired | nRF52840-safe baseline, SX1262, `NOT_PRESENT` GPS (`CLIENT_MUTE`), OLED | `phone_client` |
| **`generic_tracker`** | Generic Screenless Compact Tracker | nRF52840, SX1262, RX boost OFF, onboard GNSS, screenless (`strict_pin`), 1000mAh | `standalone_tracker` |

---

## 2. Why Hardware-Specific Quirks Matter

- **External PA boards (`heltec_v4`, `station_g2`, `tbeam_1w`, `generic_pa_base`):**
  - **Open-SMA burn risk:** Always attach a band-matched antenna *before* powering on.
  - **Thermal + ERP cap:** TX is explicitly set to the region's `pa_tx_cap_dbm` (e.g. `22 dBm` on `EU_868` so adding a 3–5 dBi roof whip stays ≤27 dBm ERP and prevents overheating inside 50°C vehicle cabs).
  - **Wi-Fi vs BLE:** Enabling Wi-Fi disables BLE on ESP32-S3 — keep Wi-Fi OFF while mobile. Turn it ON only at camp (or for TCP port `4403` management / pulling `rangetest.csv`). The TCP lockout guard blocks disabling Wi-Fi over TCP on **any** Wi-Fi-capable board.
- **Seeed Wio Tracker L1 Pro (`wio_tracker_l1_pro`) & L1 E-Ink (`wio_tracker_l1_eink`):**
  - 2000 mAh Li-Po + USB-C + **5V/1A solar input** delivers **~4–5 days** on `phone_client` (even longer on `wio_tracker_l1_eink` or `battery_saving`).
  - L1 Pro uses **`Seeed Wio Tracker L1`** in `flasher.meshtastic.org`; L1 E-Ink uses its dedicated **`Seeed Wio Tracker L1 E-Ink`** target.
  - Attach the RP-SMA whip (or external cab mag-mount for +10–15 dB) before powering on; keep shaded below the 45°C Li-Po rating.
- **Heltec Mesh Node T114 (`heltec_t114`):**
  - Color TFT + L76K + solar input on nRF52840. Keep an external mag-mount antenna outside steel cabs (+10–15 dB). Use USB-OTG to tablets on rough tracks to avoid Bluetooth disconnects.
- **Heltec MeshPocket (`heltec_mesh_pocket`):**
  - **No onboard GPS** → `gps_mode = NOT_PRESENT`, `CLIENT_MUTE`. Enable *"Provide phone location to mesh"* (`Allow all the time` + `Precise`).
  - **45°C LiPo limit:** Avoid Qi2 wireless charging in hot cabs or direct sunlight — coil heat degrades cells; charge via USB-C.
- **RAK WisMesh Tag (`rak_wismesh_tag`) & Seeed T1000-E (`seeed_t1000_e`):**
  - **Screenless:** Mandatory non-default 6-digit `FIXED_PIN` (audit **FAIL** if left `123456`).
  - **Proprietary magnetic data+charge cable:** Pack a spare and confirm it passes USB data (not charge-only).
  - **LR1110 front-end (`seeed_t1000_e`):** Uses integrated GNSS/RF; `sx126x_rx_boosted_gain` stays `false`.
- **Seeed Solar Node / Heltec Mesh Solar (`seeed_solar_node`):**
  - Weatherproof screenless solar relay with no onboard GPS by default — use **`fixed_position = true`**, set mast coordinates once on site, enforce custom Fixed BLE PIN, and verify gasket seal + battery temperature limits (LiFePO4 vs Li-Ion).
- **ESP32 handhelds (`lilygo_tbeam`, `lilygo_tdeck_plus`, `heltec_v3_gps`, `heltec_v3_nogps`, `lilygo_t3s3`):**
  - Draw **~8–10× more idle current** than nRF52840. When assigned `solar`, `battery_saving`, or `standalone_tracker`, Convoy Mesh Ops automatically enables `power.is_power_saving = true` (`wait_bluetooth_secs=60`, `ls_secs=300`, `min_wake_secs=10`).
  - Only `lilygo_tbeam`, `lilygo_tdeck_plus`, and `lilygo_t3s3` include PSRAM for Store & Forward; `heltec_v3_gps` / `heltec_v3_nogps` do **not**.
  - Legacy SX1276 boards ignore `sx126x_rx_boosted_gain` and cap TX at 20 dBm.

---

## 3. Bundled Starter Packs

### Generic Default Fleet (`pack="generic"`, loaded out of the box)

| Profile Key | Device | Use Case | Role | Callsign (`Short`) |
| :--- | :--- | :--- | :--- | :--- |
| **`lead_base`** | `heltec_v4` | `car_powered` | `CLIENT_BASE` | `Lead Base Relay` (`BASE`) |
| **`mobile_gps`** | `wio_tracker_l1_pro` | `phone_client` | `CLIENT` | `Mobile GPS Client` (`MOB1`) |
| **`battery_handheld`** | `heltec_t114` | `battery_saving` | `CLIENT_MUTE` | `Battery Handheld` (`BAT1`) |
| **`standalone_beacon`** | `rak_wismesh_tag` | `standalone_tracker` | `CLIENT_MUTE` (`NONE`) | `Standalone Beacon` (`TRK1`) |
| **`camp_solar`** | `seeed_solar_node` | `solar` | `ROUTER_LATE` *(Fixed Pos)* | `Camp Solar Relay` (`SOLR`) |

### Sahara 5-Radio Starter Pack (`pack="sahara"`, optional one-click load in Fleet Setup)

| Profile Key | Long / Short | Device | Use Case | Role |
| :--- | :--- | :--- | :--- | :--- |
| **`lead_v4`** | `SC Excess Thermal Margin` / `SCV4` | `heltec_v4` | `car_powered` | `CLIENT_BASE` + S&F |
| **`veh2_t114`** | `SC Minimal Current Draw` / `SCT1` | `heltec_t114` | `car_powered` | `CLIENT` |
| **`veh3_t114`** | `SC Last Over The Dune` / `SCT2` | `heltec_t114` | `car_powered` | `CLIENT` |
| **`nav_pocket`** | `SC No Fixed Coordinates` / `SCPK` | `heltec_mesh_pocket` | `phone_client` | `CLIENT_MUTE` *(phone GPS)* |
| **`scout_tag`** | `SC Quietly Confident` / `SCTK` | `rak_wismesh_tag` | `standalone_tracker` | `CLIENT_MUTE` (`NONE`) |

---

## 4. Manual Fallback: Python CLI Commands

If you ever need to configure a node directly without the Web UI (replace COM port, region/slot, PSK, and PIN to match your blueprint):

```powershell
# 1. Backup existing radio FIRST (never commit this file!)
meshtastic --port COM4 --export-config > data\backups\my-node.yaml

# 2. Region + LoRa (EU_868 example; set --set lora.tx_power 22 on external PA, 0 on SX1262/LR1110)
meshtastic --port COM4 --set lora.region EU_868 --set lora.use_preset true `
  --set lora.modem_preset LONG_FAST --set lora.channel_num 1 --set lora.hop_limit 3 `
  --set lora.tx_power 0 --set lora.ignore_mqtt true --set lora.config_ok_to_mqtt false `
  --set lora.override_duty_cycle false

# 3. Channels: Private Ch 0 + Public Ch 1 (precision=0, muted)
meshtastic --port COM4 --ch-set name Convoy --ch-set psk base64:<YOUR_32B_KEY> `
  --ch-set uplink_enabled false --ch-set downlink_enabled false `
  --ch-set module_settings.position_precision 32 --ch-index 0
meshtastic --port COM4 --ch-add LongFast
meshtastic --port COM4 --ch-set psk default --ch-set uplink_enabled false `
  --ch-set downlink_enabled false --ch-set module_settings.position_precision 0 `
  --ch-set module_settings.is_muted true --ch-index 1

# 4. 2.8 Opt-In Device Telemetry + BLE Fixed PIN + NodeInfo Interval
meshtastic --port COM4 --set telemetry.device_telemetry_enabled true `
  --set telemetry.device_update_interval 1800 `
  --set bluetooth.mode FIXED_PIN --set bluetooth.fixed_pin <6_DIGIT_PIN> `
  --set device.node_info_broadcast_secs 10800

# 5. Use-case examples
# A. Car-Powered PA Base (e.g., Heltec V4, EU_868):
meshtastic --port COM4 --set device.role CLIENT_BASE --set lora.tx_power 22 `
  --set lora.sx126x_rx_boosted_gain true --set position.gps_attempt_time 120 `
  --set store_forward.enabled true --set store_forward.is_server true `
  --set store_forward.records 200 --set store_forward.heartbeat false `
  --set neighbor_info.enabled true --set neighbor_info.transmit_over_lora true `
  --set neighbor_info.update_interval 14400

# B. Standalone Tracker (e.g., RAK WisMesh Tag / T1000-E — keeps BLE/OTA reachable!):
meshtastic --port COM4 --set device.role CLIENT_MUTE --set device.rebroadcast_mode NONE `
  --set device.led_heartbeat_disabled true --set device.node_info_broadcast_secs 21600 `
  --set lora.sx126x_rx_boosted_gain false --set position.gps_update_interval 60 `
  --set position.gps_attempt_time 90 --set position.broadcast_smart_minimum_interval_secs 120 `
  --set position.position_broadcast_secs 1800 --set telemetry.device_update_interval 3600

# C. Solar / Camp Fixed Relay (e.g., Seeed Solar Node — set coordinates separately):
meshtastic --port COM4 --set device.role ROUTER_LATE --set device.led_heartbeat_disabled true `
  --set device.node_info_broadcast_secs 21600 --set position.fixed_position true `
  --set position.position_broadcast_smart_enabled false --set position.position_broadcast_secs 3600 `
  --set position.gps_update_interval 3600 --set position.gps_attempt_time 60 `
  --set telemetry.device_update_interval 3600 --set display.screen_on_secs 0

# D. ESP32 Battery-Saving / Solar extra light-sleep flags (NOT for nRF52840):
meshtastic --port COM4 --set power.is_power_saving true --set power.wait_bluetooth_secs 60 `
  --set power.ls_secs 300 --set power.min_wake_secs 10

# E. Phone Client w/ No GPS (e.g., Heltec MeshPocket):
meshtastic --port COM4 --set device.role CLIENT_MUTE --set position.gps_mode NOT_PRESENT
```
