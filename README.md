# Convoy Mesh Ops

Offline-first desktop/laptop console for adding, provisioning, backing up, mode-switching, monitoring, and logging **any Meshtastic `2.8` + ATAK radio** in a **closed private off-grid convoy**.

Every radio profile is composed along **3 axes** — **Device Catalog** *(18 specific boards + 4 generic fallbacks)* × **Use Case** *(`car_powered`, `solar`, `battery_saving`, `phone_client`, `standalone_tracker`)* × **Region** *(13 regions with pinned `LONG_FAST` slots, ERP caps & duty-cycle limits)* — with live compatibility warnings and engineering justifications for every setting.

### Out-of-the-Box Default Fleet (`pack="generic"`)

Demonstrates all 5 deployment use cases immediately:

- **`lead_base`** (`heltec_v4` • **Car Powered**) — `CLIENT_BASE`, PSRAM Store & Forward server, region-capped external PA (`22 dBm` on `EU_868`, `27 dBm` on `US`/`ANZ`), L76K GPS, camp Wi-Fi/`rangetest.csv`
- **`mobile_gps`** (`wio_tracker_l1_pro` • **Phone Client**) — `CLIENT`, nRF52840, SX1262, 1.3" OLED + joystick, 2000 mAh + solar, L76K GPS, always-awake BLE/USB
- **`battery_handheld`** (`heltec_t114` • **Battery Saving**) — `CLIENT_MUTE`, `rebroadcast=NONE`, RX boost OFF, 60 s GPS attempt cap, 150 m/120 s smart cadence, LED off
- **`standalone_beacon`** (`rak_wismesh_tag` • **Standalone Tracker**) — `CLIENT_MUTE`, `rebroadcast=NONE` *(keeps BLE/OTA reachable)*, RX boost OFF, 90 s GPS cap, LED off, strict Fixed BLE PIN
- **`camp_solar`** (`seeed_solar_node` • **Solar Relay**) — `ROUTER_LATE`, **Fixed Position** *(no continuous GPS polling)*, LED off, strict Fixed BLE PIN

*(Also includes the classic **Sahara 5-Radio Starter Pack** — `lead_v4`, `veh2_t114`, `veh3_t114`, `nav_pocket`, `scout_tag` — selectable in one click under **Fleet Setup → Load Pack**, plus the bundled Morocco 2027 demo simulator, GPX routes, and Offline OpenTopoMap pack.)*

Supported boards include **Heltec V4 / V3 / Wireless Tracker / T114 / MeshPocket / Mesh Solar**, **B&Q Station G2 / G3**, **LilyGO T-Beam / Supreme / 1W / T-Echo / T-Deck Plus / TTGO LoRa32 / T3-S3**, **Seeed Wio Tracker L1 Pro / E-Ink / SenseCAP T1000-E / Solar Node**, and **RAK4631 / WisMesh Pocket / WisMesh Tag** — plus 4 generic fallbacks.

Everything runs locally at `http://127.0.0.1:8765` with **zero CDN dependencies** and automatic **SQLite WAL + daily JSONL** logging.

### Access token & recovery

- The app requires a login token. It is generated into `data/auth_token` on first run; `python -m app.main` prints a `http://…/#token=…` link, or paste the token when the browser asks (the login cookie lasts 30 days).
- Set `SAHARA_AUTH_TOKEN` to use your own token. API clients can send `Authorization: Bearer <token>` or `X-Auth-Token: <token>`.
- Only loopback `Host` names (and an explicit `--host` value) are accepted. For LAN access or `0.0.0.0` / `::` binds, list the names/IPs in `SAHARA_ALLOWED_HOSTS` (comma-separated).
- A damaged `fleet_blueprint.json` stops startup; a `.corrupt.<timestamp>` copy is kept and no keys are regenerated. Restore a good blueprint or secrets bundle, or deliberately move the damaged file away to start with new keys.
- Packet database/JSONL files and debug logs written by earlier versions may still contain keys. Rotate keys if any were shared.

> **Joining a closed convoy?** Start with **[`docs/JOINING_THE_CONVOY.md`](docs/JOINING_THE_CONVOY.md)** — step-by-step instructions to **(A)** clean-flash Meshtastic **`2.8.4`**, **(B)** import the universal **`convoy_guest_invite.json`** in **Fleet Setup → Import Group Invite…** *(use `convoy_secrets_bundle.json` in Backups & Mode for your own 1Password backup)*, **(C)** click **Auto-Configure** (or pick your Device + Use Case) & verify `PASS`, and **(D)** pair ATAK-CIV `2.8`.

---

## 1. Windows Laptop Setup (Do Before Leaving Internet)

1. Install **Python 3.12 (64-bit)** from `python.org` (tick **"Add Python to PATH"**).
2. Install USB Serial drivers (usually only needed for ESP32 / ESP32-S3 boards if Windows doesn't auto-detect):
   - **Silicon Labs CP210x** or **WCH CH340 / CH9102**
   - nRF52840 boards (*T114, Wio Tracker L1 Pro/E-Ink, MeshPocket, WisMesh Pocket/Tag, RAK4631, T-Echo, T1000-E, Solar Node*) use native Windows USB CDC drivers.
3. Download/clone this repo, then double-click **`setup.bat`**.
   - `requirements.txt` pins exact tested versions (including `protobuf==6.33.6`) to avoid the known `meshtastic/python#919` CLI reset bug.
4. Test offline immediately with **`start_demo.bat`** — runs the built-in 5-radio convoy simulator along the bundled Morocco corridor.
5. For real radios, double-click **`start.bat`**.

### Portable Windows EXE (No Python / No `.venv`)

1. Double-click **`build_portable.bat`** (runs PyInstaller using `sahara_mesh_ops.spec`).
2. Copy the entire **`dist\SaharaMeshOps\`** folder to the target Windows machine.
3. Run **`SaharaMeshOps.exe`** — it auto-opens `http://127.0.0.1:8765` and stores writable runtime data (`data\backups\`, `data\logs\`, `data\tiles\`, `data\fleet_blueprint.json`, SQLite DB) right next to the EXE.
   - Pass `--demo` to launch the simulator, `--data-dir <path>` for an isolated/multi-fleet data directory, or `--no-browser` for headless runs.

---

## 2. Field Documentation (Justification for Every Setting)

Every preset value, hardware quirk, regional rule, and trade-off is documented offline in **`docs/`** (readable on GitHub **and** inside the app's **Field Docs** tab):

- [`docs/README.md`](docs/README.md) — 60-second default starter fleet cheat sheet & top Meshtastic `2.8` gotchas
- [`docs/USE_CASE_PRESETS.md`](docs/USE_CASE_PRESETS.md) — **full matrix & engineering justification for every setting** across all 5 use cases (`car_powered`, `solar`, `battery_saving`, `phone_client`, `standalone_tracker`), ESP32 vs nRF52840 sleep, cadences & compatibility guardrails
- [`docs/DEVICE_SETTINGS.md`](docs/DEVICE_SETTINGS.md) — all **18 specific boards + 4 generic fallbacks**, hardware advisories, both Starter Packs (Generic & Sahara), and updated Python CLI fallback commands
- [`docs/JOINING_THE_CONVOY.md`](docs/JOINING_THE_CONVOY.md) — onboarding guide for new group members (`2.8.4` flashing, `convoy_guest_invite.json`, Device × Use Case provisioning & ATAK setup)
- [`docs/ANDROID_ATAK_SETUP.md`](docs/ANDROID_ATAK_SETUP.md) — Android walkthrough: Meshtastic `2.8.x`, ATAK-CIV Local TAK Server, Offline OpenTopoMap `.mbtiles`, GPX routes & Airplane Mode test
- [`docs/RADIO_ARCHITECTURE.md`](docs/RADIO_ARCHITECTURE.md) — **13-region slot / ERP / duty-cycle table**, Private Ch 0 vs Public Ch 1, Mode A/B, airtime budget & AEAD notes
- [`docs/ATAK_AND_OFFLINE_MAPS.md`](docs/ATAK_AND_OFFLINE_MAPS.md) — ATAK-CIV `2.8` Local TAK Server (`127.0.0.1:8089`), bundled Morocco 2027 routes (incl. MO4 F6 `KM218` safety note), and offline map guide

---

## 3. Bundled Routes & Offline OpenTopoMap

Out of the box, the **Offline Map** tab bundles:

- **Offline OpenTopoMap Starter Pack** (`assets/morocco_opentopo_starter.mbtiles`, **604 tiles, 17.46 MB**, auto-copied to `data/tiles/morocco_opentopo.mbtiles` on first launch): `z5–z8` Morocco/Western Sahara overview + `z9–z10` route corridors.
- **Offline Graticule** fallback canvas underneath any gaps outside cached packs.
- **All 5 GPX routes** from [`gavin2n/morocco-2027`](https://github.com/gavin2n/morocco-2027) in `routes/` (plus drag-and-drop support for your own `.gpx`/`.kml` overlays and custom `.mbtiles` packs).

Extend zoom levels (`z11`/`z12`) or write-through cache **any** region in the world via the **Offline OpenTopoMap Pack** sidebar panel or `scripts/download_opentopo.py`.

---

## 4. Provisioning a Closed Convoy (Meshtastic 2.8)

1. **Clean Wipe First** (`https://flasher.meshtastic.org/`):
   - **nRF52840 boards**: Trash-can **Factory Erase UF2** → flash matching **`2.8.4`** `.uf2`.
   - **ESP32 / ESP32-S3 boards**: **Full Erase and Install** (**`2.8.4`** build).
   - Forget old Bluetooth pairings on all phones.
2. Open **Fleet Setup**:
   - Choose your **LoRa Region** (all 13 supported; auto-updates **Frequency Slot Pin** to the region's canonical `LONG_FAST` slot and caps external-PA TX power appropriately).
   - Click **New Key** (random 32-byte AES-256 PSK for `Ch 0`) and **Random** (custom 6-digit **Fixed BLE PIN**).
   - Optional: pick **Sahara 5-Radio Starter Pack** (or stay on **Generic 5-Use-Case Fleet**) and click **Load Pack**.
   - Click **Save Blueprint**.
3. Connect each radio over USB (`USB Serial → Scan → Connect`):
   - Pick an existing profile or click **`+ Add Connected Radio`** / **`+ Add Device`** → choose your **Device Model** + **Use Case Pill** (`Car Powered`, `Solar Relay`, `Battery Saving`, `Phone Client`, `Standalone Tracker`).
   - Review any live **compatibility warnings** (e.g. ESP32 battery/solar draw, no-GPS standalone tracker, stationary `ROUTER_LATE`) and optionally fine-tune any field in the collapsible **RF, GPS & Power Tuning** drawer.
   - On your **base relay (`CLIENT_BASE`)** first: click **Grab Connected** next to *Remote Admin Public Key* and **Save Blueprint** for OTA Fleet Mode Switching.
   - Click **1. Backup Current** → **3. Provision Profile** → verify **0 FAIL** in the **2.8 Configuration Audit** table.
   - *(Heltec V4 only: tick `Apply Heltec V4 L76K pins (39/38/34)` if a wipe reports `No GPS present`.)*
   - *(Any Wi-Fi-capable ESP32 board: tick **Enable / Keep Wi-Fi ON** for camp TCP `4403` / `rangetest.csv`; provisioning refuses to disable Wi-Fi while connected over TCP.)*
4. **Secrets & Guest Invites (Never Commit to Git)**:
   - Backups live in `data/backups/` (gitignored). **Key-Guard** defaults to **Settings Only** and blocks cross-node private-key cloning.
   - **Export 1Password JSON** (`convoy_secrets_bundle.json`): full owner backup (all profiles, bindings, per-profile Wi-Fi creds, and YAML private-key backups).
   - **Export Group Invite** (`convoy_guest_invite.json`, directly in **Fleet Setup**): one universal sanitized file containing **only** shared RF settings, `Ch 0` PSK, Fixed BLE PIN, and a single neutral `My Radio` slot — zero owner names, IDs, Wi-Fi creds, or private keys. Guests plug in any radio and click **Auto-Configure** (or pick Device × Use Case).
5. **Phone QR Pairing**: Click **Public+Convoy QR** or **Secure QR** for 100% offline SVG QR scanning.

---

## 5. ATAK-CIV 2.8 Setup (No Legacy Plugin)

1. Uninstall the old **Meshtastic ATAK Plugin** (broken on app `2.8+` since AIDL was removed).
2. In Meshtastic Android App `2.8+`: `Settings → Advanced → TAK Server` → **Enable Local TAK Server** (`127.0.0.1:8089`).
3. Set **TAK Mesh Channel** = `Ch 0 (Convoy)` and **Mesh to CoT Converter = ON**.
4. Tap **Export TAK Data Package** → import the `.zip` into **ATAK-CIV** Import Manager.

---

## 6. Switching Public ↔ Off-Grid Secure Mode

In **Backups & Mode**:
- **Mode A (Public + Convoy)**: `Ch 0 Convoy` (32-bit exact GPS) + `Ch 1 LongFast` (muted, `position_precision = 0`), Rebroadcast `ALL` *(except `NONE` trackers/battery-saving)*.
- **Mode B (Off-Grid Secure)**: Disables `Ch 1 LongFast`, switches Rebroadcast to `LOCAL_ONLY` *(except `NONE`)*, optionally switches to `MEDIUM_FAST` or `LONG_MODERATE`.
- Switch via **Local USB** or **OTA Fleet** (requires Admin Key provisioned).

---

## 7. Camp Logging, Exports & Tests

- Live logging to `data/sahara_mesh_ops.db` (SQLite WAL) + `data/logs/packets_YYYY-MM-DD.jsonl`.
- One-click exports: **Packets CSV/JSONL**, **Telemetry CSV**, **RangeTest CSV**, **Convoy GPX**, **ATAK KML**, and full **SQLite DB**.
- Run automated tests:
  ```bash
  source .venv/bin/activate   # or .venv\Scripts\activate.bat on Windows
  pytest -v
  ```
