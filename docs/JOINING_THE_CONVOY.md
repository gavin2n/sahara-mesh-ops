# Joining the Convoy — Onboarding Guide

Follow this guide if you were sent this repository (**public**) plus the convoy's sanitized **`sahara_guest_invite.json`** file (shared separately via 1Password or encrypted transfer — **never commit it to Git**).

> **`sahara_guest_invite.json` is safe for guests:** It includes **only** the shared convoy RF settings, encrypted `Ch 0` PSK, custom Fixed BLE PIN, and two isolated guest profiles (`guest_gps` / `guest_nogps`). It strips out all existing vehicles' callsigns, bound Node IDs, Wi-Fi credentials, and YAML private-key backups so you can't accidentally overwrite someone else's name or identity.

By the end, your radio will be running the exact matching **Meshtastic `2.8.4` firmware**, **private encrypted `Ch 0` (`Convoy`)**, **safe public `Ch 1` (`LongFast`, `precision=0`)**, and ready for **ATAK-CIV 2.8**.

---

## Before You Start

- **868 MHz antenna attached** *before* powering on any radio (critical on ESP32-S3 Heltec V4 with external PA — never power on without an antenna).
- **Data-capable USB cable** (charge-only cables won't show a COM port).
  - *RAK WisMesh Tag*: uses its **proprietary magnetic data+charge cable**.
- **Browser for flashing**: **Chrome** or **Edge** (Web Serial is required by `flasher.meshtastic.org`).
- **Windows drivers** (usually only needed for ESP32 / ESP32-S3 boards if Windows doesn't auto-detect):
  - **Silicon Labs CP210x** or **WCH CH340 / CH9102**
  - nRF52840 boards (*Heltec T114, MeshPocket, RAK4631 / WisMesh Tag, LilyGO T-Echo, Seeed T1000-E*) use native Windows USB CDC — no driver needed.
- **Private file ready**: `sahara_guest_invite.json` (contains the shared AES-256 `convoy_psk`, `fixed_ble_pin`, optional admin public key, and isolated guest profiles — no other vehicles' names, Wi-Fi passwords, or private keys).

---

## Part A — Flash Meshtastic Firmware `2.8.4` (Clean Wipe)

> **Why exact version matters:** All convoy radios must run **Meshtastic `2.8.4`** (same `2.8.x` line — avoid revoked `2.8.0` and older `2.6`/`2.7`). Firmware `2.8` introduces Port 78 **TAKPacketV2** (shapes, routes, markers, CASEVAC) and PKI-derived Node IDs; mixing versions breaks ATAK shapes/routes and telemetry defaults.

Open **[https://flasher.meshtastic.org/](https://flasher.meshtastic.org/)** in Chrome or Edge.

### Option 1: nRF52840 Boards (*Heltec T114, MeshPocket, RAK4631 / WisMesh Tag, LilyGO T-Echo, Seeed T1000-E*)

1. Select your exact **Target** device and firmware version **`2.8.4`**.
2. Click the **trash-can icon** (*Factory Erase*) and download the **Factory Erase `.uf2`** file.
3. Put the radio into DFU bootloader mode (**double-click Reset** — a USB drive appears in Windows Explorer).
4. Copy the **Factory Erase `.uf2`** onto that drive. Wait for it to eject/reboot cleanly.
5. **Double-click Reset** again to re-enter DFU mode.
6. In the Web Flasher, click **Flash → Download UF2** for **`2.8.4`** and copy that `.uf2` onto the drive.
7. Wait ~15–20 seconds after reboot so the radio generates its fresh X25519 keypair before connecting over USB.

### Option 2: ESP32 / ESP32-S3 Boards (*Heltec V4 / V3, LilyGO T-Beam / T-Beam Supreme / TTGO LoRa32 / T3-S3 / T-Deck, B&Q Station G2*)

1. Plug the radio in over USB with its **868 MHz antenna attached**.
2. Select your exact **Target** device and firmware version **`2.8.4`**.
3. Toggle **Full Erase and Install** ON.
4. Click **Flash**, pick the radio's COM port when prompted, and wait until flashing completes and the radio reboots.
5. Wait ~15–20 seconds after reboot for first-boot initialization.

> **Old phone pairings:** If this radio was previously paired to your phone, **Forget / Unpair** the old Bluetooth entry in Android/iOS Settings before re-pairing later.

---

## Part B — Launch Sahara Mesh Ops & Import `sahara_guest_invite.json`

### 1. Start the Console (Pick One)

- **Portable Windows EXE (no Python or `.venv` needed):**
  Copy the `dist\SaharaMeshOps\` folder to your laptop and double-click **`SaharaMeshOps.exe`**. It auto-opens `http://127.0.0.1:8765` and stores all writable `data\` right next to the EXE.
- **From GitHub source:**
  1. Install **Python 3.12 (64-bit)** (tick **"Add Python to PATH"**).
  2. Clone or download this repository.
  3. Double-click **`setup.bat`** once, then double-click **`start.bat`**.

### 2. Import the Guest Invite JSON

1. Open the **Backups & Mode** tab at `http://127.0.0.1:8765`.
2. Click **Import Secrets JSON…**.
3. Either select **`sahara_guest_invite.json`** with the file picker **or** paste its JSON directly *(full owner `sahara_secrets_bundle.json` / raw `fleet_blueprint.json` are also accepted)*.
4. Click **Import Settings & Backups**.
5. Switch to **Fleet Setup** and verify the shared fields populated cleanly:
   - **Region:** `EU_868`
   - **Frequency Slot Pin:** `1` (`869.525 MHz`)
   - **Ch 0 Private Name:** `Convoy` *(with the convoy's 32-byte AES-256 PSK)*
   - **Ch 1 Public Name:** `LongFast`
   - **Fleet Fixed BLE PIN:** custom 6-digit PIN *(not `123456`)*

> [!NOTE]
> The convoy owner can generate a fresh guest invite anytime from **Backups & Mode → Export Guest Invite JSON** (standard 2-profile GPS / No-GPS pack) or **Tailor Guest Invite…** (single pre-tuned profile for a specific radio). Every radio MUST keep its own unique X25519 private key and Node ID (`!xxxxxxxx`) — never clone another radio's YAML backup with "Full Identity Recovery".

---

## Part C — Provision & Verify Your Radio

1. **Connect over USB:** In the top bar, choose **`USB Serial` → `Scan` → select your radio's COM port → `Connect`**.
   - Check the **Ops / Status strip** confirms your expected hardware model and firmware **`2.8.4.x`**.
2. **Select or add your radio profile** in **Fleet Setup**:
   - **Using the standard guest invite (`sahara_guest_invite.json`)?** Pick:
     - **`guest_gps`** — Radios **with onboard GPS**: LilyGO **T-Beam**, **T-Echo**, **T-Deck Plus**, Heltec **T114**, RAK4631 w/ GPS (`CLIENT`, `rebroadcast=ALL`)
     - **`guest_nogps`** — Radios **without onboard GPS**: LilyGO **TTGO LoRa32 / T3-S3**, base **T-Deck**, Heltec **MeshPocket**, Heltec V3 no-GPS (`CLIENT_MUTE`, uses paired phone GPS)
   - **Tailored invite?** Your single pre-tuned `guest_device` profile is already selected.
   - **Adding any other 2.8.4 radio directly?** Click **`+ Add Connected Radio`** (or **`+ Add Device`**) — Sahara Mesh Ops auto-detects the hardware class (`Standard GPS Radio`, `High-Power PA Base`, `No-GPS / Phone-Paired`, `Ultra-Compact / Screenless Tracker`, or `Fixed Solar / Camp Hilltop Relay`) and lets you pick a **Role Sub-Profile**:
     - **Vehicle / Standard (`CLIENT`)** — mobile node with smart rebroadcast + live NodeInfo/GPS
     - **Pocket / Handheld (`CLIENT_MUTE`)** — avoids competing with roof antennas
     - **Low-Power Tracker (`CLIENT_MUTE`, `rebroadcast=NONE`)** — RX boost OFF + slower cadence for 2–3+ day tags (RAK WisMesh Tag, Seeed T1000-E)
     - **Base / Roof Relay (`CLIENT_BASE`)** — 1–2 per group, prioritizes favorited members; optional Store & Forward on PSRAM boards
     - **Camp Hilltop Relay (`ROUTER_LATE`)** — *stationary high-elevation solar relay ONLY (never inside a moving vehicle)*
   - Open the collapsible **RF, GPS & Power Tuning** drawer if you need to override TX power cap (`0` = safe region max; `22 dBm` for external-PA bases like Heltec V4 / Station G2), RX boost, GPS mode, or cadence.
3. **Set your own unique callsign** before clicking Provision:
   - Change **Long Name** (≤ 24 UTF-8 bytes, e.g. `SC Desert Fox`) and **Short Name** (≤ 4 chars, e.g. `SCG1` / `SCFX`) so everyone can tell your vehicle apart on Meshtastic and ATAK.
4. **Provision:** Click **`3. Provision Profile`**.
   - Takes ~30–40 seconds: snapshots a pre-provision backup, writes all configs/modules/channels, waits for the radio to reboot, **re-opens USB to read real flash**, automatically retries anything the radio dropped, and runs the **2.8 Audit**.
5. **Confirm `14/14 PASS`** (or full green PASS for your profile) in the **Meshtastic 2.8 Configuration Audit** table:
   - `LoRa Region = EU_868`
   - `Frequency Slot Pin = 1`
   - `Ch 0 Private Convoy` matches the blueprint's **PSK fingerprint `#xxxxxxxx`**
   - `Ch 1 Public LongFast` = `SECONDARY`, `precision=0` (matches public mesh hash, never leaks GPS)
   - `2.8 Device Telemetry Opt-In = True`
   - `Bluetooth Security PIN = FIXED_PIN` (matching the fleet PIN)
6. **Back up your new radio & share your Node ID:**
   - In **Backups & Mode**, click **Backup Connected** (label it e.g. `golden_<SHORT>`) and save your exported YAML (or your own `sahara_secrets_bundle.json`) into 1Password / encrypted USB.
   - Send your **`!xxxxxxxx` Node ID** to the convoy lead so they can mark you as a **Favorite** on **the group lead's base relay (e.g. `SCV4`)** for priority relaying, and confirm their Admin Public Key is written to your radio if you want OTA Fleet Mode Switching.

---

## Part D — Phone & ATAK-CIV 2.8 Pairing (Optional)

> For the complete phone/tablet walkthrough (permissions, reporting rate, offline OpenTopoMap `.mbtiles`, Morocco 2027 GPX routes, and Airplane Mode test), see **[`ANDROID_ATAK_SETUP.md`](ANDROID_ATAK_SETUP.md)**.

1. **Unplug USB from Windows (or click `Disconnect`) first** — nRF52840 radios only allow one client API session at a time, so Windows USB blocks phone BLE updates.
2. **Pair your phone:**
   - Open the **Meshtastic App `2.8.x`** (Android or iOS).
   - Pair over Bluetooth using the convoy's **6-digit Fixed BLE PIN** *(or use USB-OTG in a vehicle for rock-solid link on corrugated piste)*.
   - **MeshPocket users (no onboard GPS):** Enable **"Provide phone location to mesh"** in the app and grant Android **`Allow all the time` + `Precise` location**.
3. **Connect ATAK-CIV 2.8 (no legacy plugin):**
   - **Uninstall** the old *Meshtastic ATAK Plugin* (broken on app 2.8 — AIDL was removed).
   - In Meshtastic Android: **`Settings → Advanced → TAK Server`**:
     - **Enable Local TAK Server** = **ON** (`127.0.0.1:8089`)
     - **TAK Mesh Channel** = **`Ch 0 (Convoy)`**
     - **Mesh to CoT Converter** = **ON** *(shows `CLIENT`/`CLIENT_MUTE` convoy nodes cleanly on ATAK)*
     - Tap **Export TAK Data Package** → import the `.zip` into **ATAK-CIV → Import Manager**.
4. **Match callsign & tune reporting rate:**
   - Set **ATAK Callsign** (`Settings → Callsign and Device Preferences → My Callsign`) to match your short name (e.g. `SCT3`).
   - Set **ATAK Reporting Rate** (`Settings → Network Preferences → Reporting Rate`) to **`Stationary: 180–300 s`** / **`Moving: 30–60 s`** so you don't crowd the EU 10% duty-cycle limit.
5. **Offline Maps:** Copy `data/tiles/morocco_opentopo.mbtiles` straight onto your Android phone and import it into ATAK-CIV before leaving Wi-Fi.

---

## Part E — 60-Second Verification Checklist

- [ ] **Firmware:** `2.8.4.x` confirmed in Sahara Mesh Ops
- [ ] **Audit:** `14/14 PASS` (matching Ch 0 PSK fingerprint, `EU_868`, Slot `1`, `Ch 1 precision=0`, custom `FIXED_PIN`)
- [ ] **Unique Key:** Kept this radio's own X25519 key (did **not** clone another radio's backup)
- [ ] **GPS:** Valid outdoor fix (or phone GPS enabled for MeshPocket)
- [ ] **Two-Way Test:** Send a test text on **`Ch 0: Convoy`** (or click **Convoy RF Check** on the **Monitor** tab) and confirm ACK from another convoy radio
- [ ] **Airtime:** `AirTX` comfortably under **`6.5% / 10%`**
- [ ] **Backup:** Golden YAML saved to 1Password / encrypted USB (never committed to Git)
