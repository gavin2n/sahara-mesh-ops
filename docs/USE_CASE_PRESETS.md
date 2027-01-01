# Use-Case Presets & Setting-by-Setting Justification

**Convoy Mesh Ops** composes every radio profile along **3 axes**:

```
Device Catalog (hardware specs) × Use Case (deployment profile) × Region (ERP / slot / duty cycle)
```

This page lists the exact Meshtastic `2.8` settings emitted for each of the **5 use cases** (`car_powered`, `solar`, `battery_saving`, `phone_client`, `standalone_tracker`) and the **engineering justification for every single preset value**.

---

## 1. Master 5-Use-Case Comparison Matrix

Values shown assume `EU_868` defaults and `nRF52840` vs `ESP32 / ESP32-S3` hardware adaptations from [`app/device_catalog.py`](../app/device_catalog.py) and [`app/profiles.py`](../app/profiles.py).

| Setting | `car_powered` | `solar` *(Advanced)* | `battery_saving` | `phone_client` | `standalone_tracker` |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **`device.role`** | `CLIENT_BASE` *(PA/PSRAM)* / `CLIENT` | **`ROUTER_LATE`** | **`CLIENT_MUTE`** | `CLIENT` *(GPS)* / `CLIENT_MUTE` *(no GPS)* | **`CLIENT_MUTE`** |
| **`device.rebroadcast_mode` (A / B)** | `ALL` / `LOCAL_ONLY` | `ALL` / `LOCAL_ONLY` | **`NONE` / `NONE`** | `ALL` / `LOCAL_ONLY` | **`NONE` / `NONE`** |
| **`device.node_info_broadcast_secs`** | `10800` *(3 h)* | `21600` *(6 h)* | `21600` *(6 h)* | `10800` *(3 h)* | `21600` *(6 h)* |
| **`device.led_heartbeat_disabled`** | `false` | **`true`** | **`true`** | `false` | **`true`** |
| **`lora.tx_power`** *(PA / Non-PA)* | `pa_cap` / `0` | `min(pa_cap, 22)` / `0` | `min(pa_cap, 20)` / `0` | `pa_cap` / `0` | `min(pa_cap, 20)` / `0` |
| **`lora.sx126x_rx_boosted_gain`** | `true` *(if SX1262)* | `true` *(nRF52 SX1262)* / `false` *(ESP32)* | **`false`** | `true` *(if SX1262)* | **`false`** |
| **`position.gps_mode`** | `ENABLED` / `NOT_PRESENT` | `ENABLED` / `NOT_PRESENT` | `ENABLED` / `NOT_PRESENT` | `ENABLED` / `NOT_PRESENT` | `ENABLED` / `NOT_PRESENT` |
| **`position.fixed_position`** | `false` | **`true`** | `false` | `false` | `false` |
| **`position.position_broadcast_smart_enabled`** | `true` *(if GPS)* | **`false`** | `true` *(if GPS)* | `true` *(if GPS)* | `true` *(if GPS)* |
| **`position.gps_update_interval` (s)** | `30` *(0 if no GPS)* | `3600` *(0 if no GPS)* | `60` *(0 if no GPS)* | `30` *(0 if no GPS)* | `60` *(0 if no GPS)* |
| **`position.gps_attempt_time` (s)** | `120` *(0 if no GPS)* | `60` *(0 if no GPS)* | **`60`** *(0 if no GPS)* | `120` *(0 if no GPS)* | **`90`** *(0 if no GPS)* |
| **`position.broadcast_smart_minimum_distance` (m)** | `100` | `100` *(unused)* | **`150`** | `100` | `100` |
| **`position.broadcast_smart_minimum_interval_secs` (s)** | `30` | `300` *(unused)* | **`120`** | `30` | **`120`** |
| **`position.position_broadcast_secs` (s)** | `900` *(15 m)* | **`3600`** *(60 m)* | **`1800`** *(30 m)* | `900` *(15 m)* | **`1800`** *(30 m)* |
| **`position.position_flags`** | `ALT\|MSL\|SAT\|TS\|HDG\|SPD` | `ALT\|MSL\|SAT\|TS\|HDG\|SPD` | `ALT\|MSL\|SAT\|TS\|HDG\|SPD` | `ALT\|MSL\|SAT\|TS\|HDG\|SPD` | `ALT\|MSL\|SAT\|TS\|HDG\|SPD` |
| **`power.is_power_saving`** | `false` | `true` *(ESP32)* / `false` *(nRF52)* | `true` *(ESP32)* / `false` *(nRF52)* | `false` | `true` *(ESP32)* / `false` *(nRF52)* |
| **`power.wait_bluetooth_secs`** | `0` | `60` *(ESP32)* / `0` *(nRF52)* | `60` *(ESP32)* / `0` *(nRF52)* | `0` | `60` *(ESP32)* / `0` *(nRF52)* |
| **`power.ls_secs`** | `0` | `300` *(ESP32)* / `0` *(nRF52)* | `300` *(ESP32)* / `0` *(nRF52)* | `0` | `300` *(ESP32)* / `0` *(nRF52)* |
| **`power.min_wake_secs`** | `0` | `10` *(ESP32)* / `0` *(nRF52)* | `10` *(ESP32)* / `0` *(nRF52)* | `0` | `10` *(ESP32)* / `0` *(nRF52)* |
| **`power.on_battery_shutdown_after_secs`** | `0` *(disabled)* | `0` *(disabled)* | `0` *(disabled)* | `0` *(disabled)* | `0` *(disabled)* |
| **`display.screen_on_secs`** | `60` *(0 screenless)* | `15` *(0 screenless)* | `60` *(E-Ink)* / `30` *(OLED/TFT)* / `0` | `60` *(0 screenless)* | `15` *(0 screenless)* |
| **`bluetooth.mode` / `fixed_pin`** | `FIXED_PIN` *(warn if 123456)* | `FIXED_PIN` *(**FAIL** if 123456)* | `FIXED_PIN` *(warn if 123456)* | `FIXED_PIN` *(warn if 123456)* | `FIXED_PIN` *(**FAIL** if 123456)* |
| **`network.wifi_enabled`** | `false` *(opt-in at camp)* | `false` *(strictly off)* | `false` | `false` *(opt-in at camp)* | `false` |
| **`modules.telemetry.device_telemetry_enabled`** | `true` (`1800s`) | `true` (`3600s`) | `true` (`3600s`) | `true` (`1800s`) | `true` (`3600s`) |
| **`modules.neighbor_info.transmit_over_lora`** | `true` (`14400s`) | `true` (`14400s`) | `false` | `true` (`CLIENT`) / `false` (`MUTE`) | `false` |
| **`modules.store_forward.is_server`** | `true` *(PSRAM + `CLIENT_BASE`)* | `false` | `false` | `false` | `false` |
| **Cadence Preset** | `normal` | `solar_stationary` | `battery_saver` | `normal` | `battery_saver` |
| **Default TAK Role / Team** | `TeamLead` / `Blue` *(PA)* or `TeamMember` / `Blue` | `TeamLead` / `Green` | `TeamMember` / `Cyan` | `TeamMember` / `Blue` *(or `Cyan`)* | `ForwardObserver` / `Yellow` |

> **Regional PA Cap (`pa_cap`):** On boards with an external power amplifier (`heltec_v4`, `station_g2`, `tbeam_1w`, `generic_pa_base`), TX power is derived from `REGION_DEFAULTS[region]["pa_tx_cap_dbm"]`: e.g., **`22 dBm` on `EU_868`/`TW`**, **`27 dBm` on `US`/`ANZ`/`NZ_865`/`IN`/`BR_902`**, **`20 dBm` on `KR`/`RU`**, **`14 dBm` on `UA_868`/`EU_866`**, **`13 dBm` on `JP`**, and **`10 dBm` on `EU_433`**. See [`RADIO_ARCHITECTURE.md`](RADIO_ARCHITECTURE.md) for all 13 regions.

---

## 2. Setting-by-Setting Engineering Justifications

### A. Device Role, Rebroadcast & Identity (`device.*`)

- **`device.role = CLIENT_BASE`** *(on `car_powered` with external PA or PSRAM)*
  Acts politely like `CLIENT` toward public traffic, **but prioritizes relaying nodes marked as Favorites** in its NodeDB. That lets weaker pocket/pack radios piggyback on the base vehicle's roof whip + PA without using `ROUTER` (which aggressively floods near towns and wastes duty cycle).
- **`device.role = CLIENT`** *(on `car_powered` non-PA, and `phone_client` with onboard GPS)*
  Provides full `NodeInfo`, GPS, and smart-rebroadcasting even if a paired phone disconnects. Avoids legacy `TAK` role suppression of standard `NodeInfo`/GPS on small 2–15 radio convoys; **Meshtastic App 2.8 Local TAK Server** (`Mesh to CoT Converter = ON`) seamlessly maps `CLIENT`, `CLIENT_BASE`, and `CLIENT_MUTE` nodes into ATAK.
- **`device.role = ROUTER_LATE`** *(on `solar` ONLY)*
  Waits until normal `CLIENT` nodes finish their contention window, then rebroadcasts only packets that weren't already heard — filling valleys and ridges without stepping on mobile roof antennas. **Never deploy `ROUTER_LATE` inside a moving vehicle**, because a moving elevated node steals hops and creates routing loops as the convoy drives.
- **`device.role = CLIENT_MUTE`** *(on `battery_saving`, `standalone_tracker`, and `phone_client` without GPS)*
  Prevents the node from relaying other stations' traffic. Saves battery on handhelds/tags and stops indoor or phone-paired radios from competing with stronger vehicle roof antennas.
- **Why `CLIENT_MUTE` + `rebroadcast_mode = NONE` instead of `TRACKER` on `standalone_tracker`?**
  On nRF52840 firmware, **`TRACKER` / `SENSOR` roles enter deep sleep between TX windows, turning OFF LoRa RX and BLE/OTA**. A lost/remote tracker becomes unreachable for pings, remote config changes, or firmware checks. Using **`CLIENT_MUTE` + `rebroadcast_mode = NONE`** keeps BLE, OTA Remote Admin, and inbound text/ACK reception alive while eliminating all relay TX drain. *(For extreme weeks-long beacon missions where losing RX/OTA is acceptable, you can override `#prov-role` to `TRACKER` in the tuning drawer.)*
- **`device.rebroadcast_mode` (`ALL` in Mode A, `LOCAL_ONLY` in Mode B, `NONE` on trackers/battery-saving)**
  Mode A relays standard traffic (useful in transit); Mode B switches to `LOCAL_ONLY` so only packets encrypted with your group's Ch 0 key are relayed — preventing nearby strangers from draining airtime. `NONE` strictly guarantees zero relay TX on `battery_saving` and `standalone_tracker` nodes (and is explicitly audited by `audit_node_config()` even on `CLIENT_MUTE`).
- **`device.node_info_broadcast_secs` (`10800` normal / `21600` battery_saver & solar_stationary)**
  A full `NodeInfo` packet carries callsign + public key and is heavier than a position update. Every **3 hours** (`10800 s`) keeps mobile convoys fresh when new guests join; every **6 hours** (`21600 s`) halves airtime and wakeups on battery-limited handhelds, beacons, and stationary masts whose identity rarely changes.
- **`device.led_heartbeat_disabled` (`true` on `solar` / `battery_saving` / `standalone_tracker`; `false` on `car_powered` / `phone_client`)**
  A blinking heartbeat LED draws ~0.5–3 mA continuously (significant on a 700–2000 mAh cell or overcast solar week) and compromises camp/pack discretion at night. Car-powered and active phone-client radios keep the LED ON for quick at-a-glance status inside the cab.

---

### B. RF Power & Receiver Sensitivity (`lora.*`)

- **`lora.tx_power` (`0` non-PA; region-capped on external PA)**
  On standard SX1262/LR1110 boards, `0` tells firmware to transmit at the legal regional ceiling (typically **22 dBm**), which is efficient and thermally safe. External-PA boards (`heltec_v4` 28 dBm, `station_g2`/`tbeam_1w` 30 dBm) are explicitly capped by region (`22 dBm` on `EU_868` so adding a 3–5 dBi roof whip stays ≤27 dBm ERP and keeps PA thermals safe in hot vehicle cabs; `27 dBm` on `US`/`ANZ`/`IN`/`BR_902`/`NZ_865`). On `battery_saving` and `standalone_tracker`, PA boards are further capped at **`min(pa_cap, 20)` dBm** because high-power PA spikes drain batteries disproportionately fast for minimal extra link margin (~1–2 dB).
- **`lora.sx126x_rx_boosted_gain` (`true` when powered or nRF52 solar; `false` on `battery_saving`, `standalone_tracker`, ESP32 solar, and LR1110)**
  SX1262 boosted LNA mode adds **~2–3 dB receive sensitivity** (roughly 25–40% farther line-of-sight range) at the cost of **~2 mA continuous RX draw**.
  - On **vehicle-powered / phone-client** radios, 2 mA is negligible → **ON**.
  - On **nRF52840 solar relays** (`RAK4631`, `Seeed Solar Node`), weak-signal hilltop reception is the node's whole job → **ON**.
  - On **ESP32 solar relays**, base idle draw is already ~8–10× higher than nRF52840 → **OFF** to protect overnight battery reserve.
  - On **battery-saving / standalone trackers**, continuous +2 mA cuts multi-day runtime noticeably → **OFF**.
  - On **LR1110** (`seeed_t1000_e`) and **compact sealed trackers** (`rak_wismesh_tag`), the front-end / thermal budget leaves this flag **OFF** by hardware capability.

---

### C. GNSS, Smart Position & Stationary Relays (`position.*`)

- **`position.gps_mode` (`ENABLED` vs `NOT_PRESENT`)**
  Set from each board's hardware capability. No-GPS boards (`heltec_mesh_pocket`, `seeed_solar_node`, `heltec_v3_nogps`, `lilygo_t3s3`) **must** use `NOT_PRESENT` so firmware doesn't spin UART/I2C polling cycles hunting for a missing GNSS chip. Phone-paired no-GPS radios get coordinates from the Meshtastic app's **"Provide phone location to mesh"**.
- **`position.fixed_position` (`true` on `solar`; `false` elsewhere)**
  A hilltop/camp mast does not move. Enabling `fixed_position = true` shuts down continuous GNSS acquisition, saving 20–40 mA of receiver draw and preventing GPS drift from sending spurious moving-node updates. Enter the mast's coordinates once after mounting.
- **`position.position_broadcast_smart_enabled` (`true` when `has_gps and not fixed_position`)**
  Automatically turns **OFF** when `fixed_position = true` (a stationary mast should never trigger distance-based smart broadcasts). Otherwise enabled so moving vehicles report promptly along corners/dunes without spamming airtime while parked.
- **`position.gps_update_interval` (`30` normal / `60` battery_saver / `3600` solar_stationary)**
  Controls how often the GNSS chip wakes to obtain a fresh fix. `30 s` gives crisp convoy vehicle tracking; `60 s` halves wakeups on battery handhelds/trackers; `3600 s` keeps solar stationary fallback checks rare (and is effectively idle once Fixed Position is set).
- **`position.gps_attempt_time` (`120` normal / `90` standalone_tracker / `60` battery_saving & solar / `0` no GPS)**
  **Critical battery safeguard.** Without a timeout cap, a GPS chip sitting inside a tent, pack, garage, or steel cab with poor sky view keeps its high-current RF engine powered continuously searching for satellites — draining a 1000–2000 mAh battery overnight. Capping acquisition at **60 s** (`battery_saving` / `solar`), **90 s** (`standalone_tracker` — slightly more patient under canopy/canyons), or **120 s** (`car_powered` / `phone_client`) cuts runaway GNSS drain.
- **`position.broadcast_smart_minimum_distance` (`100 m` standard / `150 m` battery_saving)**
  Only sends a smart position update when the node moves at least this far. `100 m` preserves detailed trail curves for convoy recovery; `150 m` on `battery_saving` trims redundant updates from pacing around camp or slow foot movement.
- **`position.broadcast_smart_minimum_interval_secs` (`30 s` normal / `120 s` battery_saver / `300 s` solar_stationary)**
  Minimum cooldown between smart updates even while moving quickly. `30 s` tracks fast vehicle convoys cleanly while staying well inside `EU_868`'s 10% duty cycle; `120 s` on battery/trackers cuts TX airtime and PA pulses by **4×**.
- **`position.position_broadcast_secs` (`900 s` normal / `1800 s` battery_saver / `3600 s` solar_stationary)**
  Fallback heartbeat broadcast when **stationary** (not moving beyond `smart_min_dist`). `15 min` confirms parked vehicles are alive on the map; `30 min` stretches trackers; `60 min` keeps fixed solar masts visible with negligible airtime.
- **`position.position_flags` = `ALTITUDE | ALTITUDE_MSL | SATINVIEW | TIMESTAMP | HEADING | SPEED`**
  Includes elevation (mountain/dune height), MSL reference, satellite count (spots windshield/cab shielding instantly), fix timestamp, heading arrow (vehicle direction on ATAK), and speed — adding only a few bytes per packet while dramatically improving situational awareness and post-trip GPX/range analysis.

---

### D. Power Management & ESP32 vs nRF52840 Sleep (`power.*`)

- **`power.is_power_saving` (`true` on ESP32 for `solar`/`battery_saving`/`standalone_tracker`; `false` on ALL nRF52840 and powered modes)**
  - **Why ESP32 turns it ON:** ESP32 / ESP32-S3 draw **~40–100+ mA** awake (~8–10× more than nRF52840). Meshtastic's ESP32 light-sleep keeps the LoRa radio listening on wake windows while dramatically slashing CPU idle draw — essential for battery or solar operation.
  - **Why nRF52840 keeps it OFF:** On nRF52840, idle draw is already only **~1–3 mA**, *and* enabling `is_power_saving` triggers aggressive deep-sleep behavior in `TRACKER`/`SENSOR` roles that shuts down BLE, USB responsiveness, and LoRa RX. Keeping it `false` guarantees reliable reachability while hardware-level efficiency (RX boost OFF, rebroadcast `NONE`, LED off, `gps_attempt_time` cap) provides multi-day battery life.
  - **Why `phone_client` & `car_powered` keep it OFF:** Sleep interrupts active phone Bluetooth/USB serial links and causes lag or dropped updates in ATAK Local TAK Server.
- **`power.wait_bluetooth_secs = 60`**, **`power.ls_secs = 300`**, **`power.min_wake_secs = 10`** *(only when `is_power_saving = true` on ESP32; `0` otherwise)*
  - `wait_bluetooth_secs = 60`: gives you a **60-second window** after boot/button press to connect your phone before the ESP32 enters light sleep.
  - `ls_secs = 300`: sleeps in **5-minute cycles** between scheduled wakes, balancing deep energy savings against timely position/telemetry checks.
  - `min_wake_secs = 10`: holds the radio awake for at least **10 seconds** per wake cycle so queued BLE/LoRa exchanges finish cleanly instead of aborting mid-packet.
- **`power.on_battery_shutdown_after_secs = 0`** *(default disabled across all 5 presets)*
  Auto-shutdown after disconnecting USB sounds helpful on vehicle-powered nodes, but **if a 12V cigarette-lighter fuse pops or a loose USB cable unplugs mid-expedition**, you do *not* want your radio silently powering off in an emergency. Leave at `0` by default; override explicitly in the RF/GPS/Power Tuning drawer (e.g., `3600 s` = 1 h) only on permanently hardwired car rigs that intentionally shut down after parking.

---

### E. Display, Bluetooth, Wi-Fi & Modules

- **`display.screen_on_secs` (`60` active / `30` battery OLED/TFT / `60` battery E-Ink / `15` solar & tracker / `0` screenless)**
  Backlit OLED and color TFT screens consume tens of mA and cause cab night glare — `60 s` is readable while active, `30 s` trims draw on `battery_saving`, and `15 s` allows quick field button checks on `solar`/`standalone_tracker`. **E-Ink** (`wio_tracker_l1_eink`, `lilygo_t_echo`, `heltec_mesh_pocket`) draws **zero static power** once refreshed, so `battery_saving` leaves it at `60 s` for comfortable sunlight reading. Screenless boards (`rak_wismesh_tag`, `seeed_t1000_e`, `seeed_solar_node`) always use `0`.
- **`bluetooth.mode = FIXED_PIN` + random 6-digit `fixed_pin` (strict audit `FAIL` on `solar`, `standalone_tracker`, and screenless nodes)**
  Unattended or screenless nodes ship with the well-known default PIN `123456`, letting anyone nearby pair and hijack or wipe the radio. Audit raises **`FAIL`** if `123456` or wrong mode/PIN is found on `solar`, `standalone_tracker`, `compact_tracker`, `solar_relay`, or any screenless (`screen_on_secs == 0`) node, and `WARN` on attended nodes.
- **`network.wifi_enabled = false`** *(default OFF; opt-in per-profile on Wi-Fi-capable ESP32 boards)*
  On ESP32 / ESP32-S3, enabling Wi-Fi **disables Bluetooth** and adds substantial idle current and heat. Keep Wi-Fi OFF while mobile or on solar; toggle it ON only at camp (for TCP port `4403` admin or pulling on-flash `rangetest.csv`). **Lockout Guard:** Convoy Mesh Ops refuses to turn Wi-Fi OFF on any Wi-Fi-capable board while connected over TCP.
- **`modules.telemetry.device_telemetry_enabled = true`** (`1800 s` normal / `3600 s` battery_saver & solar_stationary)
  Meshtastic **`2.8` disables device telemetry by default** after a fresh flash or reset. Explicitly enabling it restores battery %, voltage, channel utilization %, and EU/regional TX airtime tracking (audited as `FAIL` if disabled). Sending every `30 min` on powered nodes and `60 min` on battery/solar keeps airtime <0.1%/hr.
- **`modules.neighbor_info.transmit_over_lora`** (`true` @ `14400 s` on `CLIENT`, `CLIENT_BASE`, `ROUTER_LATE`; `false` on `CLIENT_MUTE` / `battery_saving` / `standalone_tracker`)
  Requires a **private encrypted Ch 0** (firmware forbids LoRa Neighbor Info on public default keys). Sending every **4 hours** (`14400 s` — firmware minimum) builds the live 0-hop SNR link-quality matrix between backbone relays without flooding airtime. Muted/battery/tracker nodes keep it OFF to save TX budget. *(Note: works even on GPS-less relays that use Fixed Position — no GPS requirement.)*
- **`modules.store_forward.is_server`** (`true` ONLY on `car_powered` with **PSRAM** and `CLIENT_BASE`; `false` everywhere else)
  Allocates a ring buffer (`200` records, returns max `25` messages across a `240 min` window, `heartbeat = false` to avoid wasted periodic pings) so vehicles returning from behind a ridge/valley can pull missed group messages. **Requires PSRAM** (ESP32-S3 bases like Heltec V4, Station G2, T-Beam 1W, T-Beam Supreme); never enable on nRF52840 or non-PSRAM ESP32 V3.

---

## 3. Compatibility Guardrails

When pairing a Device × Use Case, **Convoy Mesh Ops** surfaces live warnings in both the **Fleet Setup** composer and the **Add Device** modal:

| Trigger Combination | Warning & Recommended Action |
| :--- | :--- |
| **No-GPS board** + `standalone_tracker` | Cannot track unattended without a paired phone GNSS. Switch to **Phone Client** or add a GNSS module. |
| **ESP32 / ESP32-S3** + `solar` / `battery_saving` / `standalone_tracker` | Draws ~8–10× more idle current than nRF52840. `is_power_saving=true` + light sleep (`wait_bt=60s`, `ls=300s`, `min_wake=10s`) are enabled automatically — size solar/battery accordingly, or pick an nRF52840 board (`Wio L1 Pro`, `T114`, `RAK4631`, `Seeed Solar Node`). |
| **External-PA board** + `battery_saving` / `standalone_tracker` | High-power PA draws heavy TX peak current — TX is capped at `min(pa_cap, 20) dBm` automatically. **Never power on without a matching antenna.** |
| **`solar` + `ROUTER_LATE` / `ROUTER`** | Stationary high-elevation camp/ridge relay ONLY — never leave inside a moving vehicle. |
| **No-GPS board** + `solar` | Enter **Fixed Position** coordinates once mounted on site: tick **Fixed Position** in the **RF, GPS & Power Tuning** drawer, fill latitude, longitude and altitude, then provision. |

---

## 4. Cadence Preset Reference (`CADENCE_PRESETS`)

| Cadence Key | Label | `gps_update_interval` | `gps_attempt_time` | `smart_min_dist` | `smart_min_interval` | `position_broadcast_secs` | `device_telemetry_interval` | `node_info_broadcast_secs` |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **`normal`** | Normal Convoy | `30 s` | `120 s` | `100 m` | `30 s` | `900 s` (15m) | `1800 s` (30m) | `10800 s` (3h) |
| **`battery_saver`** | Battery Saver | `60 s` | `90 s` *(60 s on `battery_saving`)* | `120 m` *(150 m on `battery_saving`)* | `120 s` | `1800 s` (30m) | `3600 s` (60m) | `21600 s` (6h) |
| **`solar_stationary`** | Solar / Stationary | `3600 s` | `60 s` | `100 m` *(smart OFF)* | `300 s` *(smart OFF)* | `3600 s` (60m) | `3600 s` (60m) | `21600 s` (6h) |
