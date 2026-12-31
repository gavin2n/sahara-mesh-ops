# Radio Architecture — Fleet-Wide Settings & Why

This page explains every **shared** Meshtastic 2.8 radio, channel, security, and airtime setting used across all 5 Sahara convoy nodes — and the engineering reasons behind each choice.

---

## 1. Critical Meshtastic 2.8 Changes That Drive This Design

| 2.8 Change | Impact on Convoy Setup |
| :--- | :--- |
| **PKI-derived Node IDs** | Node numbers (`!xxxxxxxx`) are now derived from the node's public key instead of the hardware MAC address. Re-keying or factory-wiping creates a new identity on the mesh — always back up keys *after* initial clean setup and never clone one node's private key onto another. |
| **Opt-in Position & Telemetry** | Fresh or reset 2.8 radios turn off device telemetry and public position broadcasts. We explicitly set `telemetry.device_telemetry_enabled = true` and `position_precision = 32` on Ch 0. |
| **TAK Wire Format V2 (Port 78)** | Firmware 2.8 replaces legacy V1 (port 72, PLI + chat only) with zstd-compressed **TAKPacketV2** on port 78, carrying **drawn shapes, markers, routes, CASEVAC, and emergency CoT** over LoRa. |
| **AIDL Removed in App 2.8** | The old Meshtastic ATAK Plugin cannot bind to app 2.8. Interop runs through the app's built-in **Local TAK Server** (`127.0.0.1:8089`). |
| **Traffic Management & Auto Hops** | 2.8 deduplicates redundant position packets and tunes background hop usage automatically — keeping `hop_limit = 3` works with this rather than fighting it. |
| **24-byte Long Name Limit** | Long names serve as your ATAK callsign and are capped at 24–25 UTF-8 bytes. |

> **Version discipline:** Keep all 5 radios and all paired Android/Desktop apps on the **same 2.8.x release** (avoid revoked `2.8.0`). Mixed V1/V2 firmware can still relay PLI, but drops shapes/routes/markers.

---

## 2. Region, Frequency Slot & Modem Preset

| Parameter | Setting | Why |
| :--- | :--- | :--- |
| `lora.region` | **`EU_868`** | Uses `869.40 – 869.65 MHz` (CEPT/ITU Region 1 SRD band, `+27 dBm` ERP max, `10%` rolling hourly duty cycle). **Never run US 915 MHz in North Africa** — 900 MHz collides directly with local GSM/cellular uplinks and violates spectrum allocations. |
| `lora.channel_num` | **`1`** *(explicitly pinned)* | On `EU_868` + `LONG_FAST`, there is exactly **one** frequency slot (`869.525 MHz`). When `Ch 0` is renamed to something custom (`Convoy`), Meshtastic normally hashes the name to pick a frequency slot. **Pinning `channel_num = 1`** forces the radio back onto the standard public frequency so `Ch 1 (LongFast)` actually hears other overlanders/town nodes! |
| `lora.hop_limit` | **`3`** | Covers up to 4× vehicle/ridge links (~15–60 km desert line of sight) without flooding the channel. Remember: **every hop doubles/triples channel airtime** against the EU 10% limit. Bump to `4` only if the convoy physically stretches beyond 3 relay hops. |
| `lora.modem_preset` | **`LONG_FAST`** *(default)* | Best compatibility with public nodes and strong link budget (~153 dB at 22 dBm, SF11 / 250 kHz, ~1.07 kbps). |
| `lora.override_duty_cycle` | **`false`** | Respects the 10% hourly limit (6 min TX per hour per radio). Only flip in a genuine emergency where throttling blocks critical traffic. |
| `lora.ignore_mqtt` | **`true`** | Prevents random internet MQTT relays from polluting desert/town mesh traffic and wasting hops. |
| `lora.config_ok_to_mqtt` | **`false`** | Requests receiving public nodes never to forward your packets onto public internet MQTT servers (applies to default/public keys; private 32B keys are already ignored by public uplinks). |

### Choosing a Preset in Mode B (Off-Grid Secure)

| Preset | Airtime / Speed | Range vs `LONG_FAST` | When to Use |
| :--- | :--- | :--- | :--- |
| **`LONG_FAST`** | ~1.07 kbps (~1–2s/pkt) | Baseline (1.0×) | Default for mixed public + convoy or normal desert spacing. |
| **`MEDIUM_FAST`** | ~3.5 kbps (~3× faster) | Slightly shorter (~0.7×) | **Best when actively pushing ATAK shapes, markers & routes** inside tight convoy spacing (1–12 km open desert). |
| **`LONG_MODERATE`** | ~0.34 kbps (~3× slower) | Longer (~1.3×) | Split groups / dune-crest base-to-scout comms where raw range matters more than ATAK speed. Avoid heavy CoT shapes here. |

---

## 3. Channel Design: Why Private Primary (Ch 0) + Public Secondary (Ch 1)

| Index | Role | Name | PSK | `position_precision` | `is_muted` | Uplink / Downlink |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **Ch 0** | `PRIMARY` | `Convoy` | **Random 32-byte AES-256** | **`32`** *(full GPS exact)* | `false` | `false` / `false` |
| **Ch 1** | `SECONDARY` | `LongFast` | `AQ==` *(default public)* | **`0`** *(never send position)* | `true` | `false` / `false` |

### Six Technical Reasons Ch 0 = Private Beats Ch 0 = Public

1. **Encrypted Telemetry:** Meshtastic *always* transmits device/battery/voltage/airtime telemetry over **Ch 0**. Leaving Ch 0 as public `LongFast` broadcasts your radio health, battery %, and uptime to strangers.
2. **Unlocks Neighbor Info over LoRa:** Firmware **forbids** `neighbor_info.transmit_over_lora = true` on a default public Primary channel. Making Ch 0 private unlocks the live 0-hop SNR link-quality matrix between your vehicles.
3. **Safe Standalone `TAK_TRACKER`:** Unattended beacons like the **RAK WisMesh Tag** send automatic PLI on Ch 0. Private Ch 0 guarantees exact coordinates are always AES-256 encrypted.
4. **Full 32-bit Accuracy for Range Testing:** Public channels in 2.8 cap position precision at **15 bits (~729 m)**; private Ch 0 gives full **32-bit (~cm-level)** accuracy for convoy tracking and `rangetest.csv`.
5. **Clean Store & Forward Buffer:** Your Heltec V4's PSRAM buffers your convoy messages instead of filling up with random town chatter.
6. **iOS / iTAK Compatibility:** The Apple Meshtastic app's Local TAK Server stays read-only until Ch 0 has a custom name and private key.

> **Trade-off to know:** With `Ch 0` private and `Ch 1` public, passive strangers on `LongFast` won't see your node on their map or auto-receive your telemetry/position — which is **exact desired privacy** for an expedition convoy! You can still send/receive public text messages on `Ch 1 (LongFast)` anytime whenever `channel_num = 1` is pinned.

---

## 4. Mode A (`public_convoy`) vs Mode B (`offgrid_secure`)

Sahara Mesh Ops lets you toggle all 5 radios between two operating modes (via USB or OTA Remote Admin):

| Setting | Mode A: Public + Convoy *(Transit / Towns)* | Mode B: Off-Grid Secure *(Deep Sahara)* |
| :--- | :--- | :--- |
| **Ch 0 (`Convoy`)** | Enabled (32B AES-256, precision `32`) | Enabled (32B AES-256, precision `32`) |
| **Ch 1 (`LongFast`)** | `SECONDARY` (precision `0`, `is_muted = true`) | **`DISABLED`** (zero public surface) |
| **`device.rebroadcast_mode`** | `ALL` *(except Pocket muted & Tag `NONE`)* | **`LOCAL_ONLY`** *(or `KNOWN_ONLY` once all 5 are in NodeDB)* |
| **`lora.modem_preset`** | `LONG_FAST` | `LONG_FAST` / `MEDIUM_FAST` / `LONG_MODERATE` |
| **Ch 0 `use_aead` *(2.8.1+)* ** | `false` *(or `true` if all 5 match)* | `true` *(AES-CCM 12B auth tag — see caveat below)* |

> **AEAD Caveat:** On firmware `2.8.1+`, `use_aead` adds authenticated encryption (AES-CCM with a 12-byte integrity tag) so outsiders cannot tamper with encrypted packets. It is experimental and **all 5 nodes must match** — a node with `use_aead=true` cannot read one with `false`. Note that the current PyPI `meshtastic-2.7.11` Python wheel doesn't yet expose `use_aead` in its protobuf bindings; toggle it in the **Meshtastic Android/Web 2.8 app** if you choose to enable it, and bench-test all 5 radios together first.

---

## 5. EU 10% Hourly Duty-Cycle Airtime Budget

Under `EU_868`, each node may transmit for **6 minutes per rolling hour (10.0%)**. If a node exceeds 10%, firmware **silently stops transmitting** until the rolling window clears.

Estimated per-node budget on `LONG_FAST` (~1.2s average packet airtime, with 1–2s relay repeats):

| Traffic Source | Interval | ~Packets/hr (self) | ~Airtime/hr |
| :--- | :--- | :--- | :--- |
| Smart Position (moving) | `30–60s` min (100m min dist) | ~40–60 | ~1.0–1.5% |
| Device Telemetry | `1800s` (`3600s` Tag) | `1–2` | `<0.1%` |
| Neighbor Info | `14400s` (4h min) | `0.25` | `<0.02%` |
| Convoy Text / ATAK CoT | Ad-hoc (~20–30/hr) | ~25 | ~0.6–0.9% |
| Relayed Packets (`CLIENT_BASE` / `TAK`) | Convoy-wide | ~40–100 | ~1.0–2.5% |
| **Typical Total per Node** | — | — | **~2.5–5.0% / 10% ceiling** |

Watch the **EU 10% Duty TX** bars in the **Monitor** tab:
- **Green (< 6.5%)** — healthy headroom for heavy dune recovery chatter.
- **Amber (6.5–8.5%)** — tighten ATAK PLI reporting interval or raise `broadcast_smart_minimum_distance` to `250 m` on tarmac.
- **Red (> 8.5%)** — nearing silent throttle; consider switching Mode B to `MEDIUM_FAST` (cuts airtime by ~3×).

---

## 6. Security, Remote Admin & Backups

- **Fixed BLE PIN:** Screenless nodes (especially **RAK WisMesh Tag**) default to `123456`, allowing anyone nearby to pair and modify them. Our blueprint replaces this with a random 6-digit `FIXED_PIN` across the fleet.
- **Remote Admin Public Key:** In `Fleet Setup`, grab your primary Lead/Admin node's `public_key` and write it into `security.admin_key` on the other 4 radios over USB. That enables **OTA Fleet Mode Switching** and remote interval tweaks without unmounting enclosures.
- **No Forward Secrecy:** Meshtastic channel keys have no forward secrecy — anyone who records RF packets and later gets `convoy_psk` can decrypt past traffic. Keep `data/backups/*.yaml` and `data/fleet_blueprint.json` off public Git repos (already `.gitignore`d).
- **Direct Messages:** 1-to-1 DMs use X25519 + AES-CCM public-key crypto automatically — independent of channel PSKs.
