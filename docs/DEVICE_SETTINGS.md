# Per-Device Settings & Hardware Rationale

Every value in this table matches [`app/profiles.py`](../app/profiles.py) and is checked verbatim by the **2.8 Configuration Audit** inside **Sahara Mesh Ops**.

---

## 1. Master 5-Radio Comparison Matrix

| Setting | `lead_v4` (Heltec V4) | `veh2_t114` (T114 #1) | `veh3_t114` (T114 #2) | `nav_pocket` (MeshPocket) | `scout_tag` (RAK Tag) |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **Long Name / ATAK Callsign** | `SC Excess Thermal Margin` | `SC Minimal Current Draw` | `SC Last Over The Dune` | `SC No Fixed Coordinates` | `SC Quietly Confident` |
| **Short Name** | `SCV4` | `SCT1` | `SCT2` | `SCPK` | `SCTK` |
| **Hardware Platform** | ESP32-S3 + 2MB PSRAM + GC1109 PA + LNA | nRF52840 + SX1262 + TFT | nRF52840 + SX1262 + TFT | nRF52840 + SX1262 + E-ink + Qi2 | nRF52840 + SX1262 + IP66 + 1000mAh |
| **`device.role`** | **`CLIENT_BASE`** | **`CLIENT`** | **`CLIENT`** | **`CLIENT_MUTE`** | **`CLIENT_MUTE`** |
| **`rebroadcast_mode` (Mode A / B)** | `ALL` / `LOCAL_ONLY` | `ALL` / `LOCAL_ONLY` | `ALL` / `LOCAL_ONLY` | `ALL` *(muted)* | **`NONE` / `NONE`** |
| **`lora.tx_power`** | **`22` dBm** *(capped)* | `0` *(22 dBm max)* | `0` *(22 dBm max)* | `0` *(22 dBm max)* | `0` *(22 dBm max)* |
| **`lora.sx126x_rx_boosted_gain`** | **`true`** | **`true`** | **`true`** | **`true`** | **`false`** *(battery)* |
| **`position.gps_mode`** | `ENABLED` | `ENABLED` | `ENABLED` | **`NOT_PRESENT`** | `ENABLED` |
| **`gps_update_interval` (s)** | `30` | `30` | `30` | `0` *(phone GPS)* | `60` *(120 for 3-day)* |
| **`smart_min_distance` (m)** | `100` | `100` | `100` | `100` | `100` |
| **`smart_min_interval_secs` (s)** | `30` | `30` | `30` | `30` | **`120`** |
| **`position_broadcast_secs` (s)** | `900` *(15m)* | `900` *(15m)* | `900` *(15m)* | `900` *(15m)* | **`1800`** *(30m)* |
| **`position.flags`** | `ALT\|MSL\|SAT\|TS\|HDG\|SPD` | `ALT\|MSL\|SAT\|TS\|HDG\|SPD` | `ALT\|MSL\|SAT\|TS\|HDG\|SPD` | `ALT\|MSL\|SAT\|TS\|HDG\|SPD` | `ALT\|MSL\|SAT\|TS\|HDG\|SPD` |
| **`device_telemetry_enabled`** | **`true`** | **`true`** | **`true`** | **`true`** | **`true`** |
| **`device_update_interval` (s)** | `1800` *(30m)* | `1800` *(30m)* | `1800` *(30m)* | `1800` *(30m)* | **`3600`** *(60m)* |
| **`neighbor_info.transmit_over_lora`** | **`true`** (`14400s`) | **`true`** (`14400s`) | **`true`** (`14400s`) | `false` | `false` |
| **`store_forward.is_server`** | **`true`** (`200` rec) | `false` | `false` | `false` | `false` |
| **TAK Role / Team Color** | `TeamLead` / `Blue` | `TeamMember` / `Blue` | `TeamMember` / `Blue` | `TeamLead` / `Cyan` | `ForwardObserver` / `Yellow` |
| **`display.screen_on_secs`** | `60` | `60` | `60` | `60` | `0` *(no screen)* |
| **`network.wifi_enabled`** | `false` *(on at camp)* | N/A | N/A | N/A | N/A |
| **On-Flash `rangetest.csv`** | **Yes (ESP32)** | No | No | No | No |
| **GPS Pin Override (if needed)** | `RX=39, TX=38, EN=34` | Default 8-pin | Default 8-pin | None | Internal |

> **Why `position.flags` = `ALTITUDE | ALTITUDE_MSL | SATINVIEW | TIMESTAMP | HEADING | SPEED`?**
> Every position packet automatically records dune elevation, ground speed, heading arrow orientation, GPS satellite lock count (to spot windshield shielding instantly), and exact fix timestamp — for minimal extra bytes.

---

## 2. Detailed Hardware-by-Hardware Rationale

### A. Heltec WiFi LoRa 32 V4 (`SCV4` — `SC Excess Thermal Margin`) — Command Vehicle Base
- **Why `CLIENT_BASE` instead of `ROUTER`?**
  `ROUTER` aggressively rebroadcasts *every* packet immediately, causing collisions and wasting hops near towns. `CLIENT_BASE` behaves politely like `CLIENT` for strangers, **while prioritizing rebroadcasts for nodes marked as Favorites** — so your weaker internal-antenna **MeshPocket** and **RAK Tag** automatically piggyback on the V4's roof antenna + PA! *(Always mark the other 4 convoy nodes as Favorites on `LEAD-V4`.)*
- **Why `tx_power = 22` dBm instead of `0` (27–28 dBm max)?**
  The V4 has an external **GC1109 PA** capable of ~28 dBm. Paired with a roof-mounted 3–5 dBi whip antenna, full 28 dBm can push **ERP above the 27 dBm (500 mW) legal ceiling** *and* generates significant heat inside a 50°C+ Sahara 4x4 cab. Capping at `22 dBm` stays cleanly legal with a 3–5 dBi omni while keeping PA thermals reliable on continuous 12V USB.
- **Why Store & Forward Server?**
  Unlike nRF52840 boards and standard ESP32 V3s, the Heltec V4 has **2 MB PSRAM**. Configuring `store_forward.enabled=true`, `is_server=true`, `records=200`, `history_return_max=25`, `history_return_window=240`, and `heartbeat=false` lets any vehicle that drops behind a dune ridge automatically catch up missed convoy texts without wasting airtime on heartbeat pings.
- **Why Wi-Fi OFF while driving (and optional Wi-Fi/TCP provisioning)?**
  Keeping Wi-Fi OFF while driving cuts heat, RF floor noise, and current draw (and keeps BLE available on ESP32-S3, since Wi-Fi disables BLE). At camp — or if you connect over **Wi-Fi / TCP (`4403`)** using a 2.4 GHz router or Windows Mobile Hotspot — tick **Enable / Keep V4 Wi-Fi ON** in **Fleet Setup** (optionally enter SSID/password; leaving either blank preserves credentials already saved on the V4). Provisioning refuses to turn Wi-Fi OFF while connected over TCP so you cannot accidentally lock yourself out.
- **GPS pin fallback:** If a fresh wipe shows `"No GPS present"`, tick *Apply Heltec V4 L76K pins* in Fleet Setup (`rx_gpio=39`, `tx_gpio=38`, `gps_en_gpio=34`).
- **Safety:** **Never power on a V4 without an 868 MHz antenna attached** — transmitting into an open SMA can damage the GC1109 PA.

### B. 2× Heltec Mesh Node T114 (`SCT1`, `SCT2`) — Vehicle EUDs
- **Why `CLIENT` instead of `TAK`?**
  With only 5 radios, `TAK`'s broadcast pruning isn't needed — and `TAK` suppresses standard `NodeInfo` and onboard GPS reporting when a phone isn't attached. **`CLIENT`** keeps full visibility on T114 screens, the laptop map, and GPX logs (even if a cab phone disconnects), while still pairing seamlessly with **ATAK-CIV** via Meshtastic 2.8 **Local TAK Server (`127.0.0.1:8089`, Mesh to CoT Converter = ON)**.
- **Why `tx_power = 0` & `sx126x_rx_boosted_gain = true`?**
  On nRF52840 + SX1262, `0` selects max legal **22 dBm** with negligible heat, and RX boosted gain adds **~2–3 dB receive sensitivity** for ~2 mA — trivial on vehicle USB or a multi-day T114 battery.
- **Why external antenna outside the steel cab?**
  An antenna sitting inside a metal 4x4 loses **10–15 dB** — that slashes desert range by 3–5×. Even a cheap mag-mount or window-lip 868 MHz whip completely transforms dune-to-dune reliability.
- **Display & Cab Link:** `screen_on_secs = 60` cuts night glare and battery draw. Use **USB-OTG** between the T114 and cab tablet on corrugated *piste* if Bluetooth ever drops.
- **Range Test caveat:** On-flash `rangetest.csv` is **ESP32-only** — T114s cannot save CSV to flash. Use Sahara Mesh Ops on the laptop or Android Debug Log export instead.

### C. Heltec MeshPocket (`SCPK` — `SC No Fixed Coordinates`) — Navigator / Walkabout
- **Why `CLIENT_MUTE`?**
  The MeshPocket lives inside the Lead Vehicle next to the V4's stronger roof antenna (or in your pocket at camp). `CLIENT_MUTE` stops it from rebroadcasting packets in competition with `LEAD-V4` and wasting hops; `LEAD-V4` relays it via `CLIENT_BASE` Favorites.
- **Why `gps_mode = NOT_PRESENT`?**
  The MeshPocket has **no onboard GPS**. Leaving GPS enabled wastes polling cycles. Instead, turn ON **"Provide phone location to mesh"** in the paired Meshtastic Android app and grant **"Allow all the time" + Precise location** so background updates don't freeze when the screen locks.
- **Desert Heat Warning:** The MeshPocket LiPo cell is rated to **45°C max**. **Do not use Qi2 wireless charging in a hot cab or direct sun** — wireless charging adds substantial coil heat. Charge your phone via USB-C instead when cabin temps climb.

### D. RAK WisMesh Tag (`SCTK` — `SC Quietly Confident`) — Standalone IP66 Beacon
- **Why `CLIENT_MUTE` + `rebroadcast_mode = NONE`?**
  Designed to clip onto a backpack, recovery crew, quad/moto, or spare vehicle. **`CLIENT_MUTE`** emits full `POSITION_APP` + `NodeInfo` on encrypted Ch 0 (logged on the laptop map *and* bridged into ATAK via Mesh-to-CoT), while keeping BLE/OTA always awake and preventing the 1000 mAh battery from draining on relays.
- **Why `sx126x_rx_boosted_gain = false` & longer intervals?**
  Turning RX boost OFF + `gps_update_interval=60s` + `smart_min_interval=120s` + `position_broadcast_secs=1800s` + `device_update_interval=3600s` stretches runtime to **2–3 full days** between magnetic charges. *(Drop `smart_min_interval` to `60s` for short active dune-scouting walks if desired.)*
- **Mandatory BLE Security:** Because the Tag has **no screen**, it defaults to well-known PIN `123456`. Always apply your fleet's random 6-digit `FIXED_PIN`.
- **Logistics:** Uses a **proprietary magnetic data + charging cable** (no USB-C). Pack a spare, and verify it passes data (not charge-only) when plugging into Windows.

---

## 3. Manual Fallback: Python CLI Commands

If you ever need to configure a node without opening the Web UI, these commands mirror Sahara Mesh Ops (always substitute your real COM port, PSK, and PIN):

```powershell
# 1. Backup existing radio FIRST (never commit this file!)
meshtastic --port COM4 --export-config > data\backups\my-node.yaml

# 2. Region + LoRa (ALL 5 nodes — replace --set lora.tx_power 22 on V4, 0 on others)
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

# 4. 2.8 Opt-In Device Telemetry + BLE Fixed PIN
meshtastic --port COM4 --set telemetry.device_telemetry_enabled true `
  --set telemetry.device_update_interval 1800 `
  --set bluetooth.mode FIXED_PIN --set bluetooth.fixed_pin <6_DIGIT_PIN>

# 5. Hardware-specific role examples
# Heltec V4:
meshtastic --port COM4 --set device.role CLIENT_BASE --set lora.tx_power 22 `
  --set lora.sx126x_rx_boosted_gain true --set store_forward.enabled true `
  --set store_forward.is_server true --set store_forward.records 200 `
  --set store_forward.heartbeat false --set neighbor_info.enabled true `
  --set neighbor_info.transmit_over_lora true --set neighbor_info.update_interval 14400
# MeshPocket (NO GPS):
meshtastic --port COM4 --set device.role CLIENT_MUTE --set position.gps_mode NOT_PRESENT
# RAK WisMesh Tag:
meshtastic --port COM4 --set device.role TAK_TRACKER --set device.rebroadcast_mode NONE `
  --set lora.sx126x_rx_boosted_gain false --set position.gps_update_interval 60 `
  --set position.broadcast_smart_minimum_interval_secs 120 --set position.position_broadcast_secs 1800
```
