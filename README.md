# Sahara Mesh Ops

Offline-first Windows laptop console for provisioning, backing up, mode-switching, monitoring, and logging a **5-radio Meshtastic 2.8 + ATAK** Sahara convoy fleet:

- **Heltec WiFi LoRa 32 V4** (`LEAD-V4`, `CLIENT_BASE`, Store & Forward server, GC1109 PA capped at 22 dBm for desert heat/ERP, L76K GPS, Wi-Fi `rangetest.csv`)
- **2× Heltec Mesh Node T114** (`VEH2-T114`, `VEH3-T114`, `TAK` role paired to Android ATAK-CIV, L76K GPS)
- **Heltec MeshPocket** (`NAV-PKT`, `CLIENT_MUTE`, **no GPS** — uses paired phone location, Qi2 heat advisory)
- **RAK WisMesh Tag** (`SCOUT-TAG`, `TAK_TRACKER`, `rebroadcast_mode=NONE`, RX boost OFF for 2–3 day battery, mandatory non-default BLE PIN)

Everything runs locally at `http://127.0.0.1:8765` with **zero CDN dependencies** and automatic **SQLite WAL + daily JSONL** logging.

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

---

## 2. Pre-Caching Offline Sahara Maps (Optional Satellite / Topo)

Out of the box, the **Offline Map** tab includes a zero-dependency **Sahara Lat/Lon Graticule + Erg Chebbi → Erg Chigaga landmarks** canvas.

To add high-res offline satellite or topo imagery:
1. Build an `.mbtiles` pack (e.g. via **MOBAC** or **QGIS → Generate XYZ tiles (MBTiles)**) covering your Sahara corridor at zoom levels `6–13` (or `6–14`).
2. Drop the `.mbtiles` file into `data/tiles/` (or extract an XYZ folder as `data/tiles/my_map/{z}/{x}/{y}.png`).
3. Reload the UI — it automatically appears under **Base Map Source** as `Offline: <name>`.
4. Drag-and-drop planned `.gpx` or `.kml` piste tracks onto the map sidebar to persist them in `data/tracks/`.

---

## 3. Fresh 5-Radio Provisioning Workflow (Meshtastic 2.8)

1. **Clean Wipe First**:
   - **Heltec V4**: `https://flasher.meshtastic.org/` → **Full Erase and Install** (2.8.x build).
   - **T114 / MeshPocket / RAK Tag**: `https://flasher.meshtastic.org/` → Trash-can **Factory Erase UF2** → flash matching 2.8.x `.uf2`.
   - Forget old Bluetooth pairings on all phones.
2. Open **Fleet Setup** tab in Sahara Mesh Ops:
   - Verify **Region = `EU_868`**, **Frequency Slot Pin = `1`** (`869.525 MHz`).
   - Click **New Key** to generate a random 32-byte AES-256 PSK for `Ch 0 (Convoy)`.
   - Click **Random** for your fleet **Fixed BLE PIN** (replaces `123456` on the screenless RAK Tag).
   - Click **Save Blueprint**.
3. Connect each radio one by one over USB (`USB Serial → Scan → Connect`):
   - Select its matching profile (`lead_v4`, `veh2_t114`, `veh3_t114`, `nav_pocket`, `scout_tag`).
   - On **Lead V4** first: click **Grab Connected** next to *Remote Admin Public Key* and **Save Blueprint** so OTA Fleet Mode Switching works later.
   - Click **1. Backup Current** → **3. Provision Profile** → confirm all rows show **PASS** in the **2.8 Configuration Audit** table.
   - *(On Heltec V4, tick `Apply Heltec V4 L76K pins (39/38/34)` only if your V4 reports `No GPS present`.)*
4. **Never clone backups across radios**:
   - Backups live in `data/backups/` (ignored by git so secrets never leak).
   - The **Key-Guard** modal defaults to **Settings Only** (stripping `private_key`, `public_key`, and owner names) and blocks cross-node private key overwrites unless explicitly overridden.
5. **Phone QR Pairing**:
   - Click **Public+Convoy QR** (or **Secure QR**) in Fleet Setup and scan straight from the Meshtastic Android/iOS app — 100% offline SVG QR generation.

---

## 4. ATAK-CIV 2.8 Setup (No Legacy Plugin)

1. Uninstall the old **Meshtastic ATAK Plugin** (broken on app 2.8+ since AIDL was removed).
2. In Meshtastic Android App 2.8+: `Settings → Advanced → TAK Server` → **Enable Local TAK Server** (`127.0.0.1:8089`).
3. Set **TAK Mesh Channel** = `Ch 0 (Convoy)` and **Mesh to CoT Converter = ON** (so `LEAD-V4` and `NAV-PKT` appear alongside `TAK`/`TAK_TRACKER` nodes).
4. Tap **Export TAK Data Package** → import the `.zip` into **ATAK-CIV** Import Manager.

---

## 5. Switching Public ↔ Off-Grid Secure Mode

In **Backups & Mode**:
- **Mode A (Public + Convoy)**: `Ch 0 Convoy` (32-bit exact GPS) + `Ch 1 LongFast` (muted, `position_precision = 0`), Rebroadcast `ALL`.
- **Mode B (Off-Grid Secure)**: Disables `Ch 1 LongFast`, switches Rebroadcast to `LOCAL_ONLY`, optionally switches to `MEDIUM_FAST` (3× faster ATAK shapes/routes) or `LONG_MODERATE` (max dune range).
- Switch a single USB-connected node (**Local USB**) or broadcast across the convoy (**OTA Fleet**, requires Admin Key provisioned).

---

## 6. Camp Logging & Data Exports

- All packets are logged live to `data/sahara_mesh_ops.db` (SQLite WAL) **and** mirrored to `data/logs/packets_YYYY-MM-DD.jsonl`.
- Enable Wi-Fi on the **Heltec V4** at camp, click **Pull CSV** in *Packet Log & Tools* to import on-flash `rangetest.csv` points straight onto the map.
- One-click exports: **Packets CSV**, **Packets JSONL**, **Telemetry CSV**, **RangeTest CSV**, **Convoy GPX**, **ATAK KML**, and full **SQLite DB**.

---

## 7. Running Automated Tests

```bash
source .venv/bin/activate   # or .venv\Scripts\activate.bat on Windows
pytest -v
```
