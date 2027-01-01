# Android Setup: Meshtastic 2.8 + ATAK-CIV + Offline Topo Maps

Complete phone/tablet setup guide for running **Meshtastic Android `2.8.x`**, **stock ATAK-CIV** (native Local TAK Server — no legacy plugin), **Offline OpenTopoMap MBTiles**, and GPX routes completely off-grid (including the bundled Morocco 2027 GPX routes and Offline OpenTopoMap pack).

> **Do your radio first:** Make sure your radio is already flashed to **`2.8.4`** and provisioned `PASS` via Convoy Mesh Ops before starting — see [`JOINING_THE_CONVOY.md`](JOINING_THE_CONVOY.md).

---

## Part 1 — Meshtastic Android App `2.8.x` Setup

1. **Install Meshtastic Android `2.8.x`** (matching firmware `2.8.4` — avoid older `2.6`/`2.7` builds).
2. **Uninstall the legacy *Meshtastic ATAK Plugin*** from `Android Settings → Apps` if you ever installed it. App `2.8` removed the cross-process AIDL API, so the old plugin cannot work.
3. **Grant required Android permissions** (`Android Settings → Apps → Meshtastic`):
   - **Location:** `Allow all the time` + **`Use precise location = ON`**
   - **Nearby devices / Bluetooth:** `Allow`
   - **Notifications:** `Allow`
   - **Battery:** **`Unrestricted`** *(disable battery optimization so Android does not kill the Local TAK Server when the screen locks)*
4. **Disconnect Windows USB first** — nRF52840 radios (*T114, Wio Tracker L1 Pro, T-Echo, MeshPocket, RAK4631 / WisMesh Tag, T1000-E*) only serve one client API session at a time, so close/disconnect Convoy Mesh Ops on the laptop before connecting your phone.
5. **Pair your phone to your radio:**
   - **Forget any old Bluetooth pairing** from previous firmware flashes.
   - Open **Meshtastic → Connections**, pick your radio, and pair over **Bluetooth** using the convoy's **6-digit `FIXED_PIN`** *(never `123456`)*.
   - **Vehicle tip:** On corrugated *piste*, a **USB-OTG cable** between the T114/V4 and your cab tablet avoids Bluetooth drops.
6. **No-GPS radio users (*MeshPocket, LilyGO T3-S3, Heltec V3 no-GPS, etc.*):** In the Meshtastic app, toggle **`Provide phone location to mesh` = ON**.
7. *(Optional)* **Sync channels via QR:** In Convoy Mesh Ops **Fleet Setup → Public+Convoy QR**, scan the code from the Meshtastic app to confirm `Ch 0 (Convoy)` + `Ch 1 (LongFast)` match.

---

## Part 2 — ATAK-CIV & Built-In Local TAK Server (`127.0.0.1:8089`)

### 1. Install & Prepare ATAK-CIV

1. Install stock **ATAK-CIV** (Play Store or official `tak.gov`).
2. **Launch ATAK-CIV once** so Android creates `Internal Storage/atak/` (and its `imagery/` subfolders).
3. Grant **Location (`Allow all the time` + `Precise`)** and set **Battery → `Unrestricted`** in Android App Settings.

### 2. Enable Meshtastic's Built-In Local TAK Server

In **Meshtastic Android**:

1. Open **`Settings → Advanced → TAK Server`**.
2. Set:
   - **Enable Local TAK Server** = **`ON`** *(listens strictly on loopback `127.0.0.1:8089` with mTLS certs)*
   - **TAK Mesh Channel** = **`Ch 0 (Convoy)`** *(incoming TAK is accepted on any channel; outgoing MUST use private encrypted Ch 0)*
   - **Mesh to CoT Converter** = **`ON`** *(critical so `CLIENT`, `CLIENT_BASE`, and `CLIENT_MUTE` convoy nodes appear as live blue-force dots on your ATAK map!)*
3. Tap **Export TAK Data Package** and save the `.zip` file (e.g. into `Downloads/`).

### 3. Import the Data Package into ATAK-CIV

1. Open **ATAK-CIV**.
2. Tap the **Toolbar / Menu (`≡`) → `Import` (Import Manager) → `Local SD`**.
3. Browse to the `.zip` you just exported and tap it to import.
4. Confirm the **TAK Server status turns green** (and Meshtastic shows **`1 client connected`**).

### 4. Tune ATAK-CIV for `EU_868` LoRa (Do Not Skip!)

ATAK defaults to fast Wi-Fi/LTE reporting rates that will burn through Meshtastic's **10% hourly EU duty-cycle limit** and trigger silent TX lockout:

| Setting | Path in ATAK-CIV | Recommended LoRa Value |
| :--- | :--- | :--- |
| **My Callsign** | `Settings → Callsign and Device Preferences → My Callsign` | Match your radio short name (e.g. `BASE`, `MOB1`, `SCV4`, `SCT1`) |
| **Team Color** | `Settings → Callsign and Device Preferences → Team` | `Blue` (vehicles), `Cyan` (navigator) |
| **Stationary Reporting Rate** | `Settings → Network Preferences → Reporting Rate` | **`180–300 s`** (3–5 min) |
| **Moving / Dynamic Rate** | `Settings → Network Preferences → Reporting Rate` | **`30–60 s`** (smart/reliable reporting ON) |
| **Local Breadcrumbs** | `Settings → Device Preferences → Tracks` | **`ON`** (records local GPX/KML backup on phone) |

*(Keep ATAK using the phone's own 1 Hz GPS for smooth driving navigation.)*

---

## Part 3 — Offline Topographic Maps (OpenTopoMap) & Morocco 2027 Routes

### 1. Prepare Your Topo Pack While on Wi-Fi

Convoy Mesh Ops bundles **`assets/morocco_opentopo_starter.mbtiles`** (raster PNG MBTiles 1.3, ~18 MB, `z5–z8` full Morocco/Western Sahara, `z9` all 5 routes, `z10` main 4 routes), automatically copied to **`data/tiles/morocco_opentopo.mbtiles`** on first run.

Before leaving internet, optionally extend **`data/tiles/morocco_opentopo.mbtiles`** to **`z11`** (sharper dune/pass contours) or **`z12`** (select stages):
- **In Convoy Mesh Ops:** `Offline Map → Offline OpenTopoMap Pack` → select **`Hybrid v3 (Recommended)`**, target **`z11`**, click **Download / Extend**.
- **Via CLI:**
  ```powershell
  .venv\Scripts\python.exe scripts\download_opentopo.py --route Morocco_2027_OSM_Hybrid_v3.gpx --minzoom 11 --maxzoom 11 --pad 0
  ```

### 2. Copy & Load `morocco_opentopo.mbtiles` into ATAK-CIV

> **Raster requirement:** ATAK requires **raster** PNG/JPG `.mbtiles` (which our pack produces). Vector `.mbtiles` will not render as a base layer.

**Method A — Direct Folder Copy *(most reliable for large packs)***
1. Connect your Android phone to your laptop over USB (`File Transfer / MTP`).
2. Copy **`data/tiles/morocco_opentopo.mbtiles`** into:
   ```text
   Internal Storage/atak/imagery/mobile/
   ```
   *(If `mobile/` does not exist, create it or copy into `Internal Storage/atak/imagery/`.)*
3. **Force-close and restart ATAK-CIV**.

**Method B — ATAK Import Manager**
1. Copy `morocco_opentopo.mbtiles` into your phone's **`Downloads/`** folder.
2. Open **ATAK-CIV → `≡` → `Import` (Import Manager) → `Local SD`**.
3. Select `morocco_opentopo.mbtiles` and wait for registration to complete.

**Turn the Topo Map On:**
1. Tap **Maps & Favorites** (top-right layers/globe icon in ATAK-CIV).
2. Switch to the **`Mobile`** tab.
3. Select **`morocco_opentopo`** — contour lines, passes, wadis, and desert tracks now render 100% offline.

### 3. Import the Morocco 2027 GPX Expedition Routes

1. Copy the GPX files from `routes/` in this repo (at minimum **`Morocco_2027_OSM_Hybrid_v3.gpx`**; optionally `Max_Sand`, `Master_Expedition`, `Chris_Scott_OSM_Appendix`, `Dakhla_Challenge_2012`) to your phone's `Downloads/` folder.
2. In ATAK-CIV: **`≡` → `Import` → `Local SD`** → pick each `.gpx` file.
3. Toggle tracks on/off anytime in **`Overlay Manager → File Overlays`**.

> **Critical MO4 F6 Safety Note (`KM218`):** Southbound from Assa on **F6 (`Assa – Labouriat – Smara`)**, at **`KM218` (`27.4837, -10.6481`, F7 Crossroads)** always stay **South** toward `KM249` pinch point and Chott Mezwat — turning **SE** leads into restricted military ground.

### 4. Optional Offline Extras (Before Departure)
- **High-res Satellite Strips:** Inside ATAK-CIV, use the built-in **Map Downloader** (polygon/route box) on Wi-Fi to cache key dune fields, wadis, and camp spots.
- **Terrain Elevation (DTED):** Drop Morocco SRTM `.dt2` / DTED elevation tiles into `Internal Storage/atak/DTED/` for offline elevation readouts and radio line-of-sight viewsheds.

---

## Part 4 — What Syncs Over LoRa vs What Stays Offline

On **Meshtastic `2.8.4` (`ATAK_PLUGIN_V2`, Port 78)**, CoT XML is compressed with zstd dictionaries down to ~60–200 bytes:

| Syncs Live Over Encrypted `Ch 0` LoRa | Does NOT Sync Over LoRa (Pre-load Offline) |
| :--- | :--- |
| Live vehicle/scout **PLI dots** | `.mbtiles` topo / satellite map packs |
| **Drop Pins / Markers** (`b-m-p-*`: fuel, water, hazard, bivouac) | Photos & attachments |
| Compact **Drawn Shapes** (`u-d-*`: polygons, circles, no-go zones) | Large multi-day GPX/KML route packs |
| **Short Routes** (~5–15 waypoints detours) | ATAK Data Packages (`.zip`) |
| **ATAK GeoChat** (with delivery receipts) | |
| **Emergency / SOS & CASEVAC (9-Line)** | |
| **Bloodhound** *(local bearing/distance arrow locked to any LoRa dot)* | |

---

## Part 5 — Airplane Mode Pre-Departure Test

Do this once on every phone **before leaving Wi-Fi**:

- [ ] Turn **Airplane Mode ON**, then re-enable **Bluetooth only** (or plug in **USB-OTG**).
- [ ] **Meshtastic** connects cleanly and shows **`1 client connected`** under Local TAK Server.
- [ ] **ATAK-CIV** shows the **green TAK server indicator** and displays **`morocco_opentopo`** contours when zoomed/panned along the Erg Chebbi → Erg Chigaga corridor.
- [ ] **Morocco 2027 GPX route** renders cleanly over the topo map.
- [ ] All other convoy radios appear on the ATAK map; drop a test pin → **Send → All** and confirm it pops up on a second phone over LoRa.

### Quick Troubleshooting

| Symptom | Fix |
| :--- | :--- |
| **TAK Server icon stays red / disconnected** | Re-check `Enable Local TAK Server = ON`, confirm old *Meshtastic ATAK Plugin* is uninstalled, verify **Battery = Unrestricted** for both apps, and re-import that phone's `.zip` Data Package. |
| **Phone won't connect over BLE** | Disconnect Windows USB / Convoy Mesh Ops first (nRF52840 serves one client API at a time), forget old BLE pairing, and use the convoy `FIXED_PIN`. |
| **Can't see my own radio short name on ATAK** | Expected — ATAK draws your phone as your own **self-marker** (`My Callsign`) rather than duplicating your tethered radio on top of you. |
| **No-GPS radio doesn't show on others' maps** | It has no onboard GPS (*MeshPocket, T3-S3, Heltec V3 no-GPS, etc.*) — turn ON **`Provide phone location to mesh`** and grant **`Allow all the time` + `Precise`** location. |
| **Radio shows `AirTX` > `6.5%` / stops sending** | Lower ATAK **Reporting Rate** (`Stationary 180–300 s`, `Moving 30–60 s`) to stay under the EU 10% hourly duty limit. |
| **`morocco_opentopo` missing from ATAK Maps** | Confirm file is inside `Internal Storage/atak/imagery/mobile/` (and not double-nested or vector), then force-close & restart ATAK. |
