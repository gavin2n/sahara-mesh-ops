# Joining the Convoy — Onboarding Guide

Follow this guide if you were sent this repository (**public**) plus the group's sanitized **`convoy_guest_invite.json`** file (shared separately via 1Password or encrypted transfer — **never commit it to Git**).

> **What `convoy_guest_invite.json` contains:** the shared group RF settings, region/slot, the `Ch 0` PSK, custom Fixed BLE PIN, a single clean **`My Radio`** slot (`my_device`) that you configure for your own hardware and, if the convoy lead set one, the lead's **remote-admin public key**. It strips out all owner callsigns, bound Node IDs, per-profile and global Wi-Fi credentials, and YAML private-key backups so you can't accidentally overwrite someone else's name or identity.
>
> **Remote admin is your choice:** if you provision with **Write Admin Key** ticked (the default), whoever holds the matching private key can change your radio's settings over the air. Untick it to refuse.

By the end, your radio will be running matching **Meshtastic `2.8.4` firmware**, **private encrypted `Ch 0` (`Convoy`)**, **safe public `Ch 1` (`LongFast`, `precision=0`)**, and optimized settings for your **Device × Use Case × Region**.

---

## Before You Start

- **Matching regional antenna attached** *before* powering on any radio (critical on external-PA bases like Heltec V4, Station G2, and T-Beam 1W — never power on into an open SMA).
- **Data-capable USB cable** (charge-only cables won't show a COM port).
  - *RAK WisMesh Tag / Seeed T1000-E*: use their **proprietary magnetic data+charge cables** (pack a spare!).
- **Browser for flashing**: **Chrome** or **Edge** (Web Serial is required by `flasher.meshtastic.org`).
- **Windows drivers** (usually only needed for ESP32 / ESP32-S3 boards if Windows doesn't auto-detect):
  - **Silicon Labs CP210x** or **WCH CH340 / CH9102**
  - nRF52840 boards (*Wio Tracker L1 Pro/E-Ink, T114, MeshPocket, RAK4631, WisMesh Pocket/Tag, T-Echo, T1000-E, Seeed Solar Node*) use native Windows USB CDC — no driver needed.
- **Private file ready**: `convoy_guest_invite.json` (contains the shared AES-256 `convoy_psk`, `fixed_ble_pin`, optional admin public key, and isolated guest profile(s)).

---

## Part A — Flash Meshtastic Firmware `2.8.4` (Clean Wipe)

> **Why exact version matters:** All group radios must run the same **`2.8.x` release** (avoid revoked `2.8.0` and older `2.6`/`2.7`). Firmware `2.8` introduces Port 78 **TAKPacketV2** (shapes, routes, markers, CASEVAC) and PKI-derived Node IDs; mixing versions breaks ATAK shapes/routes and telemetry defaults.

Open **[https://flasher.meshtastic.org/](https://flasher.meshtastic.org/)** in Chrome or Edge.

### Option 1: nRF52840 Boards (*T114, Wio Tracker L1 Pro / E-Ink, T-Echo, RAK4631, WisMesh Pocket/Tag, MeshPocket, T1000-E, Solar Node*)

1. Select your exact **Target** device and firmware version **`2.8.4`** *(see [`DEVICE_SETTINGS.md`](DEVICE_SETTINGS.md) for exact flasher targets — note `Seeed Wio Tracker L1` vs `Seeed Wio Tracker L1 E-Ink`)*.
2. Click the **trash-can icon** (*Factory Erase*) and download the **Factory Erase `.uf2`** file.
3. Put the radio into DFU bootloader mode (**double-click Reset** — a USB drive appears in Explorer).
4. Copy the **Factory Erase `.uf2`** onto that drive. Wait for it to eject/reboot cleanly.
5. **Double-click Reset** again to re-enter DFU mode.
6. Click **Flash → Download UF2** for **`2.8.4`** and copy that `.uf2` onto the drive.
7. Wait ~15–20 seconds after reboot so the radio generates its fresh X25519 keypair before connecting over USB.

### Option 2: ESP32 / ESP32-S3 Boards (*Heltec V4 / V3 / Wireless Tracker, Station G2/G3, T-Beam / Supreme / 1W, T-Deck, T3-S3*)

1. Plug the radio in over USB with its **matching band antenna attached**.
2. Select your exact **Target** device and firmware version **`2.8.4`**.
3. Toggle **Full Erase and Install** ON.
4. Click **Flash**, pick the radio's COM port when prompted, and wait until flashing completes and reboots.
5. Wait ~15–20 seconds after reboot for first-boot initialization.

> **Old phone pairings:** If this radio was previously paired to your phone, **Forget / Unpair** the old Bluetooth entry in Android/iOS Settings before re-pairing later.

---

## Part B — Launch Convoy Mesh Ops & Import `convoy_guest_invite.json`

### 1. Start the Console (Pick One)

- **Portable Windows EXE (no Python or `.venv` needed):**
  Copy the `dist\SaharaMeshOps\` folder to your laptop and double-click **`SaharaMeshOps.exe`**. It auto-opens `http://127.0.0.1:8765` and stores all writable `data\` right next to the EXE.
- **From GitHub source:**
  1. Install **Python 3.12 (64-bit)** (tick **"Add Python to PATH"**).
  2. Clone or download this repository.
  3. Double-click **`setup.bat`** once, then double-click **`start.bat`**.

### 2. Import the Group Invite JSON

1. Open the **Fleet Setup** tab at `http://127.0.0.1:8765` *(also available under **Backups & Mode**)*.
2. Click **Import Group Invite…**.
3. Select **`convoy_guest_invite.json`** with the file picker **or** paste its JSON directly *(full owner `convoy_secrets_bundle.json`, legacy `sahara_*.json`, or raw `fleet_blueprint.json` are all accepted)*.
4. Click **Import Settings & Backups**.
5. Stay on **Fleet Setup** and verify the shared fields populated cleanly:
   - **LoRa Region & Frequency Slot Pin** match your group *(e.g. `EU_868` / Slot `1`, or `US` / Slot `20`)*
   - **Ch 0 Private Name:** `Convoy` *(with the group's 32-byte AES-256 PSK)*
   - **Ch 1 Public Name:** `LongFast`
   - **Fleet Fixed BLE PIN:** custom 6-digit PIN *(never `123456`)*

> [!NOTE]
> The group lead can generate a fresh invite anytime from **Fleet Setup → Export Group Invite** (one universal file works for every radio — no per-guest customization needed). Every radio MUST keep its own unique X25519 private key and Node ID (`!xxxxxxxx`).

---

## Part C — Provision & Verify Your Radio

1. **Connect over USB:** In the top bar, choose **`USB Serial` → `Scan` → select your radio's COM port → `Connect`**.
   - Check the **Status strip** confirms your expected hardware model and firmware **`2.8.4.x`**.
2. **Configure your radio on the `My Radio` slot** in **Fleet Setup**:
   - **Plugged in over USB?** Click **`Auto-Configure for <Detected Board>`** right on the top status strip (auto-picks your exact board and default Use Case), **or** choose your board manually from the **18-board Device Model dropdown** (plus 4 generic fallbacks).
   - **Need another radio?** Click **`+ Add Connected Radio`** (or **`+ Add Device`**).
   - Pick one of the **5 Deployment Use-Case Pills**:
     - **Car Powered** — 12V USB continuous, 30 s smart GPS, RX boost ON, LED ON; promotes PA/PSRAM boards to `CLIENT_BASE` + Store & Forward
     - **Solar Relay** — *stationary camp/ridge mast ONLY*: `ROUTER_LATE`, Fixed Position, LED off, strict BLE PIN, ESP32 light-sleep if applicable
     - **Battery Saving** — multi-day handheld (`CLIENT_MUTE` + `NONE`, RX boost OFF, 60 s GPS cap, 150 m/120 s smart GPS, LED off)
     - **Phone Client** — always-awake BLE/USB for messaging & ATAK (`CLIENT` w/ GPS, `CLIENT_MUTE` w/o GPS)
     - **Standalone Tracker** — unattended beacon (`CLIENT_MUTE` + `NONE` keeps BLE/OTA reachable, RX boost OFF, 90 s GPS cap, LED off, strict BLE PIN)
   - See **[`USE_CASE_PRESETS.md`](USE_CASE_PRESETS.md)** for the full rationale behind every setting and compatibility guardrail.
   - Open the collapsible **RF, GPS & Power Tuning** drawer only if you need to override individual knobs (TX power cap, GPS mode/attempt timeout, Fixed Position, Power Saving Sleep, auto-shutdown, screen timeout, LED heartbeat, or Store & Forward).
3. **Set your own unique callsign** before clicking Provision:
   - Edit **Long Name** (≤ 24 UTF-8 bytes) and **Short Name** (≤ 4 chars) so everyone can identify you on Meshtastic and ATAK.
4. **Provision:** Click **`3. Provision Profile`**.
   - Snapshots a pre-provision backup, writes all configs (including `power.*`, `device.*`, `position.*`, `display.*`, `channels`, and `modules`), waits for reboot, **re-reads real flash over USB**, retries any dropped sections, saves your edited callsign/tuning overrides, and runs the **2.8 Audit**.
5. **Confirm full green `PASS`** in the **Meshtastic 2.8 Configuration Audit** table:
   - `LoRa Region` & `Frequency Slot Pin` match your blueprint
   - `Ch 0 Private Convoy` matches the blueprint's **PSK fingerprint `#xxxxxxxx`**
   - `Ch 1 Public LongFast` = `SECONDARY`, `precision=0` (never leaks GPS)
   - `2.8 Device Telemetry Opt-In = True`
   - `Power Saving Sleep` matches MCU × Use Case (`false` on nRF52840 / powered; `true` on ESP32 battery/solar/tracker)
   - `Bluetooth Security PIN = FIXED_PIN` (strict `FAIL` if `123456` on solar, standalone tracker, or screenless nodes)
6. **Back up your new radio & share your Node ID:**
   - In **Backups & Mode**, click **Backup Connected** and save your exported YAML (or your own `convoy_secrets_bundle.json`) into 1Password / encrypted USB.
   - Send your **`!xxxxxxxx` Node ID** to the group lead so they can mark you as a **Favorite** on the group's `CLIENT_BASE` relay for priority relaying.

---

## Part D — Phone & ATAK-CIV 2.8 Pairing (Optional)

> For the complete Android/tablet walkthrough (permissions, reporting rate, offline OpenTopoMap `.mbtiles`, GPX routes, and Airplane Mode test), see **[`ANDROID_ATAK_SETUP.md`](ANDROID_ATAK_SETUP.md)**.

1. **Unplug USB from Windows (or click `Disconnect`) first** — nRF52840 radios allow only one client API session at a time.
2. **Pair your phone:** Open **Meshtastic App `2.8.x`**, pair over Bluetooth using your group's **6-digit Fixed BLE PIN** *(or USB-OTG inside rough-riding vehicles)*.
   - **No-GPS radios (e.g. MeshPocket, T3-S3, Heltec V3 no-GPS):** Enable **"Provide phone location to mesh"** and grant **`Allow all the time` + `Precise` location**.
3. **Connect ATAK-CIV 2.8 (no legacy plugin):**
   - **Uninstall** the old *Meshtastic ATAK Plugin* (broken on app `2.8` — AIDL was removed).
   - In Meshtastic Android: **`Settings → Advanced → TAK Server`** → **Enable Local TAK Server = ON (`127.0.0.1:8089`)**, **TAK Mesh Channel = `Ch 0 (Convoy)`**, **Mesh to CoT Converter = ON** → **Export TAK Data Package** → import `.zip` in **ATAK-CIV → Import Manager**.
4. **Match callsign & tune reporting rate:** Set ATAK Callsign to match your short name, and Reporting Rate to **`Stationary: 180–300 s`** / **`Moving: 30–60 s`** (stay well under regional duty-cycle caps).
5. **Offline Maps:** Copy `data/tiles/morocco_opentopo.mbtiles` (or your own region's `.mbtiles`) onto your phone and import it into ATAK-CIV before leaving Wi-Fi.

---

## Part E — 60-Second Verification Checklist

- [ ] **Firmware:** `2.8.4.x` confirmed in Convoy Mesh Ops
- [ ] **Audit:** `0 FAIL` (matching Ch 0 PSK fingerprint, pinned region/slot, `Ch 1 precision=0`, custom `FIXED_PIN`)
- [ ] **Unique Key:** Kept this radio's own X25519 key (did **not** clone another radio's backup)
- [ ] **GPS / Fixed Pos:** Valid outdoor fix (or phone GPS enabled on no-GPS boards, or coordinates entered for `solar` Fixed Position)
- [ ] **Two-Way Test:** Send a test text on **`Ch 0: Convoy`** (or click **Convoy RF Check** in **Monitor**) and confirm ACK from another radio
- [ ] **Airtime:** `Duty TX` comfortably under **65% of regional limit**
- [ ] **Backup:** Golden YAML saved to 1Password / encrypted USB (never committed to Git)
