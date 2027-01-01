# Radio Architecture — Regions, Channels & Security

This page explains every **shared** Meshtastic `2.8` radio, regional frequency slot, channel, security, and airtime setting enforced by **Convoy Mesh Ops** — and the engineering reasons behind each choice.

---

## 1. Critical Meshtastic 2.8 Changes That Drive This Design

| 2.8 Change | Impact on Convoy Setup |
| :--- | :--- |
| **PKI-derived Node IDs** | Node numbers (`!xxxxxxxx`) derive from the node's public key instead of the MAC address. Wiping private keys creates a brand-new Node ID — back up keys *after* initial clean setup and never clone one node's private key onto another. |
| **Opt-in Position & Telemetry** | Fresh or reset `2.8` radios turn off device telemetry and public position broadcasts. We explicitly set `telemetry.device_telemetry_enabled = true` and `position_precision = 32` on Ch 0. |
| **TAK Wire Format V2 (Port 78)** | Firmware `2.8` replaces legacy V1 (port 72, PLI + chat only) with zstd-compressed **TAKPacketV2** on port 78, carrying **drawn shapes, markers, routes, CASEVAC, and emergency CoT** over LoRa. |
| **AIDL Removed in App 2.8** | The old Meshtastic ATAK Plugin cannot bind to app `2.8`. Interop runs through the app's built-in **Local TAK Server** (`127.0.0.1:8089`). |
| **Traffic Management & Auto Hops** | `2.8` deduplicates redundant position packets and tunes background hop usage automatically — keeping `hop_limit = 3` works with this rather than fighting it. |
| **24-byte Long Name Limit** | Long names serve as your ATAK callsign and are capped at 24–25 UTF-8 bytes. |

> **Version discipline:** Keep all radios and paired Android/Desktop apps on the **same `2.8.x` release** (avoid revoked `2.8.0`). Mixed V1/V2 firmware can still relay PLI, but drops shapes/routes/markers.

---

## 2. Supported Regions, Default `LONG_FAST` Slots & PA Caps (`REGION_DEFAULTS`)

When `Ch 0` uses a custom name (`Convoy`), Meshtastic normally hashes that name to pick a frequency slot — which silently breaks compatibility with the public mesh. **Convoy Mesh Ops pins `lora.channel_num`** to the standard firmware `djb2("LongFast") % n_slots + 1` slot for your selected region and caps external-PA TX power to stay inside legal ERP and thermal envelopes.

| Region Code | Area | Band (MHz) | Default Slot (`channel_num`) | Center Freq (MHz) | Duty Cycle Limit | Max Legal ERP (dBm) | External PA Cap (dBm) |
| :--- | :--- | :--- | :---: | :---: | :---: | :---: | :---: |
| **`EU_868`** | Europe / UK / North Africa | `869.40–869.65` | **`1`** | `869.525` | **`10%`** | `27` | **`22`** |
| **`US`** | North America | `902.0–928.0` | **`20`** | `906.875` | None | `30` | **`27`** |
| **`ANZ`** | Australia / New Zealand | `915.0–928.0` | **`20`** | `919.875` | None | `30` | **`27`** |
| **`EU_433`** | Europe 433 MHz | `433.0–434.0` | **`4`** | `433.875` | **`10%`** | `10` | **`10`** |
| **`NZ_865`** | New Zealand 865 MHz | `864.0–868.0` | **`4`** | `864.875` | None | `30` | **`27`** |
| **`IN`** | India | `865.0–867.0` | **`4`** | `865.875` | None | `30` | **`27`** |
| **`JP`** | Japan | `920.8–927.8` | **`20`** | `925.675` | **`10%`** | `13` | **`13`** |
| **`TW`** | Taiwan | `920.0–925.0` | **`16`** | `923.875` | None | `27` | **`22`** |
| **`KR`** | South Korea | `920.0–923.0` | **`12`** | `922.875` | None | `23` | **`20`** |
| **`BR_902`** | Brazil | `902.0–928.0` | **`20`** | `906.875` | None | `30` | **`27`** |
| **`UA_868`** | Ukraine | `868.0–868.6` | **`2`** | `868.375` | **`1%`** | `14` | **`14`** |
| **`RU`** | Russia | `868.7–869.2` | **`2`** | `869.075` | None | `20` | **`20`** |
| **`EU_866`** | Europe 866 MHz SRD | `865.6–867.6` | **`4`** | `866.475` | **`1%`** | `14` | **`14`** |

> **Why external PA caps sit below max ERP on 27/30 dBm bands:** Roof-mounted convoy whips typically add **3–5 dBi antenna gain** (minus ~0.5–1 dB coax loss). Setting `pa_tx_cap_dbm` to `22 dBm` on `EU_868` (or `27 dBm` on `US`/`ANZ`) keeps radiated ERP legally compliant while avoiding excessive heat inside hot vehicle cabs. **Never run US 915 MHz in Europe or North Africa** — 900 MHz overlaps GSM cellular uplinks.

---

## 3. Shared LoRa & Airtime Settings

| Parameter | Default | Engineering Justification |
| :--- | :--- | :--- |
| `lora.use_preset` | `true` | Standard bandwidth/SF/CR profile across heterogeneous radios. |
| `lora.modem_preset` | **`LONG_FAST`** *(Mode A)* | Best public-mesh compatibility and strong link budget (~153 dB at 22 dBm, SF11 / 250 kHz, ~1.07 kbps). |
| `lora.channel_num` | Region default *(e.g. `1` on `EU_868`)* | Forces renamed `Ch 0` onto the region's canonical public `LONG_FAST` slot so `Ch 1 (LongFast)` hears nearby travelers/town relays. |
| `lora.hop_limit` | **`3`** | Covers up to 4× vehicle/ridge hops without flooding duty-cycled bands. Bump to `4` only if the convoy stretches beyond 3 physical relays. |
| `lora.override_duty_cycle` | **`false`** | Respects statutory rolling hourly limits (`10%` EU_868/EU_433/JP, `1%` UA_868/EU_866). Flip only in genuine emergencies. |
| `lora.ignore_mqtt` | **`true`** | Blocks internet-bridged MQTT relays from polluting local RF airtime and wasting hops. |
| `lora.config_ok_to_mqtt` | **`false`** | Signals receiving public nodes not to forward your packets onto public MQTT brokers. |

### Choosing a Preset in Mode B (Off-Grid Secure)

| Preset | Airtime / Speed | Range vs `LONG_FAST` | When to Use |
| :--- | :--- | :--- | :--- |
| **`LONG_FAST`** | ~1.07 kbps (~1–2 s/pkt) | Baseline (1.0×) | Default for mixed public + convoy or standard overland spacing. |
| **`MEDIUM_FAST`** | ~3.5 kbps (~3× faster) | Slightly shorter (~0.7×) | **Best when actively pushing ATAK shapes, markers & routes** inside tight spacing (1–12 km). |
| **`LONG_MODERATE`** | ~0.34 kbps (~3× slower) | Longer (~1.3×) | Split groups / ridge-to-valley comms where raw range beats ATAK throughput. Avoid heavy CoT shapes here. |

---

## 4. Channel Design: Why Private Primary (Ch 0) + Public Secondary (Ch 1)

| Index | Role | Name | PSK | `position_precision` | `is_muted` | Uplink / Downlink |
| :--- | :--- | :--- | :--- | :---: | :---: | :---: |
| **Ch 0** | `PRIMARY` | `Convoy` | **Random 32-byte AES-256** | **`32`** *(full GPS exact)* | `false` | `false` / `false` |
| **Ch 1** | `SECONDARY` | `LongFast` | `AQ==` *(default public)* | **`0`** *(never send position)* | `true` | `false` / `false` |

### Six Technical Reasons Ch 0 = Private Beats Ch 0 = Public

1. **Encrypted Telemetry:** Meshtastic *always* transmits device/battery/voltage/airtime telemetry over **Ch 0**. Public Ch 0 exposes radio health, battery %, and uptime to strangers.
2. **Unlocks Neighbor Info over LoRa:** Firmware **forbids** `neighbor_info.transmit_over_lora = true` on a default public Primary channel. Private Ch 0 unlocks the live 0-hop SNR matrix.
3. **Safe Standalone Beacons:** Unattended trackers emit automatic PLI on Ch 0. Private Ch 0 guarantees exact coordinates are always AES-256 encrypted.
4. **Full 32-bit Accuracy:** Public channels in `2.8` cap position precision at **15 bits (~729 m)**; private Ch 0 gives full **32-bit (~cm-level)** tracking and `rangetest.csv`.
5. **Clean Store & Forward Buffer:** PSRAM buffers your convoy messages instead of filling with random town chatter.
6. **iOS / iTAK Compatibility:** Apple Meshtastic's Local TAK Server stays read-only until Ch 0 has a custom name and private key.

> **Trade-off:** Passive strangers on `LongFast` won't see your node's position or telemetry on their map — desired privacy for private convoys — while public text on `Ch 1 (LongFast)` still works whenever `channel_num` is pinned.

---

## 5. Mode A (`public_convoy`) vs Mode B (`offgrid_secure`)

| Setting | Mode A: Public + Convoy *(Transit / Towns)* | Mode B: Off-Grid Secure *(Backcountry)* |
| :--- | :--- | :--- |
| **Ch 0 (`Convoy`)** | Enabled (32B AES-256, precision `32`) | Enabled (32B AES-256, precision `32`) |
| **Ch 1 (`LongFast`)** | `SECONDARY` (precision `0`, `is_muted = true`) | **`DISABLED`** (zero public surface) |
| **`device.rebroadcast_mode`** | `ALL` *(except `battery_saving` & `standalone_tracker`: `NONE`)* | **`LOCAL_ONLY`** *(except `NONE` trackers)* |
| **`lora.modem_preset`** | `LONG_FAST` | `LONG_FAST` / `MEDIUM_FAST` / `LONG_MODERATE` |
| **Ch 0 `use_aead` *(2.8.1+)* ** | `false` *(or `true` if all nodes match)* | Follows the blueprint `use_aead` toggle, where the installed bindings support it *(see caveat below)* |

> **AEAD Caveat:** `use_aead` adds authenticated encryption (AES-CCM 12-byte integrity tag) on firmware `2.8.1+`. **All nodes must match** — a `true` node cannot read a `false` node. Current PyPI `meshtastic-2.7.11` Python bindings don't yet expose `use_aead`; toggle it in the Meshtastic Android/Web `2.8` app if desired and bench-test all radios together first.

---

## 6. Duty-Cycle Airtime Budget (Example: `EU_868` 10% Limit)

Under `EU_868` (or `EU_433` / `JP`), each node may transmit for **6 minutes per rolling hour (10.0%)** (`36 seconds/hr` on `1%` bands like `UA_868` / `EU_866` — use `battery_saver` or `MEDIUM_FAST` there!). Exceeding the cap silently halts TX until the rolling window clears.

Estimated per-node budget on `LONG_FAST` (~1.2 s average packet airtime):

| Traffic Source | Interval | ~Packets/hr (self) | ~Airtime/hr |
| :--- | :--- | :---: | :---: |
| Smart Position (moving) | `30–60 s` min (`100–150 m` dist) | ~40–60 | ~1.0–1.5% |
| Device Telemetry | `1800 s` (`3600 s` battery/solar) | `1–2` | `<0.1%` |
| Neighbor Info | `14400 s` (4 h min) | `0.25` | `<0.02%` |
| Convoy Text / ATAK CoT | Ad-hoc (~20–30/hr) | ~25 | ~0.6–0.9% |
| Relayed Packets (`CLIENT_BASE` / `CLIENT`) | Group-wide | ~40–100 | ~1.0–2.5% |
| **Typical Total per Node** | — | — | **~2.5–5.0% / 10% ceiling** |

Watch the **Duty TX** bars in the **Monitor** tab:
- **Green (< 65% of limit)** — healthy headroom.
- **Amber (65–85% of limit)** — slow ATAK PLI or raise `smart_min_dist` to `250 m` on tarmac.
- **Red (> 85% of limit)** — nearing silent throttle; switch Mode B to `MEDIUM_FAST` (~3× less airtime).

---

## 7. Security, Remote Admin & Backups

- **Fixed BLE PIN:** Screenless and unattended devices ship with `123456`. Convoy Mesh Ops generates a random 6-digit `FIXED_PIN` and enforces `FAIL` on `solar`, `standalone_tracker`, and screenless nodes if left default.
- **Remote Admin Public Key:** In **Fleet Setup**, grab your primary admin radio's `public_key` and write it into `security.admin_key` on the remaining nodes over USB to enable **OTA Fleet Mode Switching**.
- **Existing admin keys are kept:** provisioning and restore add to the radio's admin keys (maximum 3) and never replace them. With **Write Admin Key** unticked, or no key in the blueprint, security settings are not touched. To remove a key, use the Meshtastic app.
- **No Forward Secrecy:** Meshtastic channel PSKs lack forward secrecy — keep `data/backups/*.yaml`, `data/fleet_blueprint.json`, `convoy_secrets_bundle.json`, and `convoy_guest_invite.json` out of public Git repos.
- **Direct Messages:** 1-to-1 DMs use X25519 + AES-CCM public-key crypto automatically, independent of channel PSKs.
