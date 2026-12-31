# Sahara Mesh Ops

Offline-first Windows laptop console for adding, provisioning, backing up, mode-switching, monitoring, and logging **any Meshtastic 2.8 + ATAK radio** in a **closed private group**.

Select from auto-detected **Hardware Classes** × **Role Sub-Profiles** (`CLIENT`, `CLIENT_MUTE`, Low-Power Tracker, `CLIENT_BASE`, or fixed-camp `ROUTER_LATE`) with collapsible **RF / TX power / GPS / cadence tuning** — shipping with a 5-radio Sahara convoy blueprint ready out of the box:

- **Heltec WiFi LoRa 32 V4** (`SCV4` / `SC Excess Thermal Margin`, `CLIENT_BASE`, Store & Forward server, GC1109 PA capped at 22 dBm for desert heat/ERP, L76K GPS, Wi-Fi `rangetest.csv`)
- **2× Heltec Mesh Node T114** (`SCT1` / `SCT2`, `CLIENT` role — full `NodeInfo` + GPS + ATAK-CIV 2.8 via Local TAK Server)
- **Heltec MeshPocket** (`SCPK` / `SC No Fixed Coordinates`, `CLIENT_MUTE`, **no GPS** — uses paired phone location, Qi2 heat advisory)
- **RAK WisMesh Tag** (`SCTK` / `SC Quietly Confident`, `CLIENT_MUTE`, `rebroadcast_mode=NONE`, RX boost OFF for 2–3 day battery, mandatory non-default BLE PIN)

Also supports **LilyGO T-Beam / T-Echo / T-Deck / TTGO LoRa32 / T3-S3**, **RAK4631**, **Seeed T1000-E**, **Heltec V3**, and **B&Q Station G2** via **Fleet Setup → + Add Device** or **Tailor Guest Invite JSON**.

Everything runs locally at `http://127.0.0.1:8765` with **zero CDN dependencies** and automatic **SQLite WAL + daily JSONL** logging.

> **Joining the convoy?** Start with **[`docs/JOINING_THE_CONVOY.md`](docs/JOINING_THE_CONVOY.md)** — step-by-step instructions to **(A)** clean-flash Meshtastic **`2.8.4`**, **(B)** import the sanitized **`sahara_guest_invite.json`** in **Backups & Mode → Import Secrets JSON…** *(use `sahara_secrets_bundle.json` for your own 1Password backup)*, **(C)** add/provision your radio & verify `PASS`, and **(D)** pair ATAK-CIV 2.8.

---

## 1. Windows Laptop Setup (Do Before Leaving Internet)

1. Install **Python 3.12 (64-bit)** from `python.org` (tick **"Add Python to PATH"**).
2. Install USB Serial drivers for your radios (usually only needed for Heltec V4 if Windows doesn't auto-detect):
   - **Silicon Labs CP210x** (ESP32-S3 / V4)
   - **WCH CH340 / CH9102** (some Heltec kits)
   - nRF52840 boards (**T114, MeshPocket, RAK Tag**) use native Windows USB CDC drivers.
3. Download/clone this repo, then double-click **`setup.bat`**.
   - `requirements.txt` pins `protobuf>=4.25,<7.0` to avoid the known `meshtastic/python#919` CLI reset bug.
4. Test offline immediately with **`start_demo.bat`** — simulates all 5 moving radios along the Merzouga → Ouzina → Zagora → Erg Chigaga corridor.
5. For real radios, double-click **`start.bat`**.

### Portable Windows EXE (No Python / No `.venv`)

To build a standalone folder you can copy straight onto a USB stick or another Windows laptop without installing Python:

1. Double-click **`build_portable.bat`** (runs PyInstaller using `sahara_mesh_ops.spec`).
2. Copy the entire **`dist\SaharaMeshOps\`** folder to the target Windows machine.
3. Run **`SaharaMeshOps.exe`** — it auto-opens `http://127.0.0.1:8765` in your browser and stores all writable runtime data (`data\backups\`, `data\logs\`, `data\tiles\`, `data\fleet_blueprint.json`, SQLite DB) right next to the EXE.
   - Pass `--demo` to launch the 5-radio simulator or `--no-browser` for headless runs.

---

## 2. Field Documentation (Why Every Setting Is Chosen)

Every setting and trade-off is documented offline in **`docs/`** (readable on GitHub **and** inside the app's **Field Docs** tab):

- [`docs/README.md`](docs/README.md) — 60-second fleet cheat sheet & top Meshtastic 2.8 gotchas
- [`docs/JOINING_THE_CONVOY.md`](docs/JOINING_THE_CONVOY.md) — onboarding guide for new group members (firmware `2.8.4`, importing `sahara_guest_invite.json`, adding/provisioning any device & ATAK setup)
- [`docs/ANDROID_ATAK_SETUP.md`](docs/ANDROID_ATAK_SETUP.md) — full Android walkthrough: Meshtastic `2.8.x`, ATAK-CIV Local TAK Server, Offline OpenTopoMap `.mbtiles`, Morocco 2027 GPX routes & Airplane Mode test
- [`docs/RADIO_ARCHITECTURE.md`](docs/RADIO_ARCHITECTURE.md) — `EU_868` slot `1`, Private Ch 0 vs Public Ch 1, Mode A/B, EU 10% duty-cycle budget & AEAD notes
- [`docs/DEVICE_SETTINGS.md`](docs/DEVICE_SETTINGS.md) — 5-radio master table & hardware rationale (V4, T114×2, MeshPocket, RAK Tag) + manual CLI fallback
- [`docs/ATAK_AND_OFFLINE_MAPS.md`](docs/ATAK_AND_OFFLINE_MAPS.md) — ATAK-CIV 2.8 Local TAK Server (`127.0.0.1:8089`), Morocco 2027 route index (incl. MO4 F6 `KM218` safety note), and offline map guide

---

## 3. Bundled Morocco 2027 Routes & Offline OpenTopoMap

Out of the box, the **Offline Map** tab bundles:

- **Offline OpenTopoMap Starter Pack** (`assets/morocco_opentopo_starter.mbtiles`, **604 tiles, 17.46 MB**, auto-copied to `data/tiles/morocco_opentopo.mbtiles` on first launch): full Morocco/Western Sahara coverage (`z5–z8`), all 5 route corridors (`z9`), and main 4 expedition corridors (`z10`).
- **Offline Sahara Graticule** fallback canvas (`Erg Chebbi → Erg Chigaga` reference piste + desert landmarks) underneath any gaps outside the cached corridor.
- **All 5 GPX routes** from [`gavin2n/morocco-2027`](https://github.com/gavin2n/morocco-2027) in `routes/` (+ `routes/manifest.json`):
  - `Morocco_2027_OSM_Hybrid_v3.gpx` *(default ON)*
  - `Morocco_2027_OSM_Max_Sand.gpx`
  - `Morocco_2027_OSM_Master_Expedition.gpx`
  - `Morocco_Overland_Chris_Scott_OSM_Appendix.gpx` *(112 routes)*
  - `Dakhla_Challenge_2012.gpx` *(7-day ref)*

Before leaving internet:
1. Extend zoom levels (`z11` or `z12`) directly in the **Offline OpenTopoMap Pack** sidebar panel, or via CLI:
   ```bash
   python scripts/download_opentopo.py --mode corridor --maxzoom 11
   ```
2. Switch **Base Map Source** to **OpenTopoMap Live + Cache** while browsing online to automatically write-through cache any extra tiles you pan over into `data/tiles/morocco_opentopo.mbtiles`.
3. Click **Sync** in the **Morocco 2027 Routes** panel (or run `python scripts/import_morocco_routes.py`) to pull the latest GPX updates from GitHub.
4. Drag-and-drop extra custom `.gpx` or `.kml` overlays onto the map sidebar to store them in `data/tracks/`, or drop extra MOBAC/QGIS `.mbtiles` packs into `data/tiles/`.

---

## 4. Provisioning a Closed Group (Meshtastic 2.8)

1. **Clean Wipe First** (`https://flasher.meshtastic.org/`):
   - **nRF52840 boards** (*Heltec T114, MeshPocket, RAK4631 / WisMesh Tag, LilyGO T-Echo, Seeed T1000-E*): Trash-can **Factory Erase UF2** → flash matching **2.8.4** `.uf2`.
   - **ESP32 / ESP32-S3 boards** (*Heltec V4 / V3, LilyGO T-Beam / T-Beam Supreme / TTGO LoRa32 / T3-S3 / T-Deck, B&Q Station G2*): **Full Erase and Install** (**2.8.4** build).
   - Forget old Bluetooth pairings on all phones.
2. Open **Fleet Setup** tab in Sahara Mesh Ops:
   - Verify **Region = `EU_868`**, **Frequency Slot Pin = `1`** (`869.525 MHz`).
   - Click **New Key** to generate a random 32-byte AES-256 PSK for `Ch 0 (Convoy)`.
   - Click **Random** for your fleet **Fixed BLE PIN** (replaces `123456` on screenless devices like the RAK Tag / T1000-E).
   - Click **Save Blueprint**.
3. Connect each radio one by one over USB (`USB Serial → Scan → Connect`):
   - Pick one of the 5 pre-loaded profiles (`lead_v4`, `veh2_t114`, `veh3_t114`, `nav_pocket`, `scout_tag`) **or** click **`+ Add Connected Radio`** / **`+ Add Device`** to auto-detect the **Hardware Class**, choose a **Role Sub-Profile** (`CLIENT`, `CLIENT_MUTE`, Low-Power Tracker, `CLIENT_BASE`, or fixed-camp `ROUTER_LATE`), and optionally fine-tune TX power / RX boost / GPS / cadence in the collapsible **RF, GPS & Power Tuning** drawer.
   - On your **base relay (`CLIENT_BASE`)** first: click **Grab Connected** next to *Remote Admin Public Key* and **Save Blueprint** so OTA Fleet Mode Switching works later.
   - Click **1. Backup Current** → **3. Provision Profile** → confirm all rows show **PASS** in the **2.8 Configuration Audit** table.
   - *(On Heltec V4, tick `Apply Heltec V4 L76K pins (39/38/34)` only if your V4 reports `No GPS present`.)*
   - *(If connecting to a PA base over **Wi-Fi / TCP**, tick **Enable / Keep V4 Wi-Fi ON** in Fleet Setup; leave SSID/password blank to preserve saved credentials. Provisioning refuses to disable Wi-Fi while connected over TCP.)*
4. **Secrets & Guest Invites (Never Commit to Git)**:
   - Backups live in `data/backups/` (gitignored). **Key-Guard** defaults to **Settings Only** (stripping `private_key`, `public_key`, and owner names) and blocks cross-node private key cloning.
   - **Export 1Password JSON** (`sahara_secrets_bundle.json`): full owner backup (all profiles, bindings, Wi-Fi creds, and YAML private-key backups) for your own 1Password vault.
   - **Export Guest Invite JSON** / **Tailor Guest Invite…** (`sahara_guest_invite.json`): sanitized invite containing **only** shared RF settings, `Ch 0` PSK, Fixed BLE PIN, and isolated guest profile(s) — zero other node names, IDs, Wi-Fi creds, or private keys.
5. **Phone QR Pairing**:
   - Click **Public+Convoy QR** (or **Secure QR**) in Fleet Setup and scan straight from the Meshtastic Android/iOS app — 100% offline SVG QR generation.

---

## 5. ATAK-CIV 2.8 Setup (No Legacy Plugin)

1. Uninstall the old **Meshtastic ATAK Plugin** (broken on app 2.8+ since AIDL was removed).
2. In Meshtastic Android App 2.8+: `Settings → Advanced → TAK Server` → **Enable Local TAK Server** (`127.0.0.1:8089`).
3. Set **TAK Mesh Channel** = `Ch 0 (Convoy)` and **Mesh to CoT Converter = ON** (so `CLIENT`, `CLIENT_BASE`, and `CLIENT_MUTE` nodes appear seamlessly on ATAK).
4. Tap **Export TAK Data Package** → import the `.zip` into **ATAK-CIV** Import Manager.

---

## 6. Switching Public ↔ Off-Grid Secure Mode

In **Backups & Mode**:
- **Mode A (Public + Convoy)**: `Ch 0 Convoy` (32-bit exact GPS) + `Ch 1 LongFast` (muted, `position_precision = 0`), Rebroadcast `ALL`.
- **Mode B (Off-Grid Secure)**: Disables `Ch 1 LongFast`, switches Rebroadcast to `LOCAL_ONLY`, optionally switches to `MEDIUM_FAST` (3× faster ATAK shapes/routes) or `LONG_MODERATE` (max dune range).
- Switch a single USB-connected node (**Local USB**) or broadcast across the convoy (**OTA Fleet**, requires Admin Key provisioned).

---

## 7. Camp Logging & Data Exports

- All packets are logged live to `data/sahara_mesh_ops.db` (SQLite WAL) **and** mirrored to `data/logs/packets_YYYY-MM-DD.jsonl`.
- Enable Wi-Fi on the **Heltec V4** at camp, click **Pull CSV** in *Packet Log & Tools* to import on-flash `rangetest.csv` points straight onto the map.
- One-click exports: **Packets CSV**, **Packets JSONL**, **Telemetry CSV**, **RangeTest CSV**, **Convoy GPX**, **ATAK KML**, and full **SQLite DB**.

---

## 8. Running Automated Tests

```bash
source .venv/bin/activate   # or .venv\Scripts\activate.bat on Windows
pytest -v
```
