# ATAK-CIV 2.8, Bundled Routes & Offline OpenTopoMap

This page covers pairing Android EUDs with **ATAK-CIV**, logging RF/telemetry across any off-grid convoy, and working with the bundled **`gavin2n/morocco-2027`** demo/expedition GPX routes and **Offline OpenTopoMap** pack (or adding your own `.gpx`/`.kml`/`.mbtiles`).

---

## 1. ATAK-CIV 2.8 Native Setup (No Legacy Plugin)

Meshtastic Android App **2.8** removed the cross-process AIDL API, so the legacy Meshtastic ATAK Plugin **cannot work**. Use the built-in **Local TAK Server** instead:

1. **Uninstall** any old Meshtastic ATAK Plugin from Android `Settings → Apps`.
2. Install **Meshtastic Android App `2.8.x`** and stock **ATAK-CIV**.
3. Pair the phone/tablet to its radio (BLE, or **USB-OTG** inside bouncing vehicles).
4. On the paired phone, open Meshtastic → `Settings → Advanced → TAK Server`:
   - **Enable Local TAK Server** = **ON** (listens only on loopback `127.0.0.1:8089` with mTLS certs).
   - **TAK Mesh Channel** = **`Ch 0 (Convoy)`** *(incoming TAK is accepted from any channel; outgoing MUST go on private Ch 0)*.
   - **Mesh to CoT Converter** = **ON** *(critical so `CLIENT`, `CLIENT_BASE`, `CLIENT_MUTE`, and `ROUTER_LATE` nodes appear as live contacts on the ATAK map!)*.
   - Tap **Export TAK Data Package** → saves a `.zip` containing that phone's unique certificates.
5. Open **ATAK-CIV** → `Import Manager` → import that `.zip`. Confirm the TAK server line turns green and Meshtastic shows **`1 client connected`**.
6. **Prevent duplicate markers & airtime spikes:**
   - Keep ATAK using the **phone's own 1 Hz GPS** for smooth driving navigation.
   - Set ATAK's CoT PLI reporting rate to **~30–60 s moving / 5–10 min stationary** so you don't crowd duty-cycled bands (like `EU_868` 10% or `UA_868` 1%).
   - Enable **ATAK Tracks / Breadcrumbs** to record GPX/KML backups on each phone as well.

*(On Windows laptops running **WinTAK**, the official Meshtastic Desktop App `2.8+` exposes an equivalent Local TAK Server on `127.0.0.1:8089`.)*

---

## 2. Telemetry & RF Signal Logging Matrix

| Capability | `car_powered` | `phone_client` | `battery_saving` | `standalone_tracker` | `solar` | How It Is Captured |
| :--- | :---: | :---: | :---: | :---: | :---: | :--- |
| **Device Telemetry** (Bat %, V, Ch Util %, Air TX %) | `1800 s` | `1800 s` | `3600 s` | `3600 s` | `3600 s` | Logged automatically in SQLite (`telemetry`) + JSONL + **Monitor** sparklines. |
| **Neighbor Info 0-Hop SNR** | `14400 s` | `CLIENT` only (`14400 s`) | Off | Off | `14400 s` | Private Ch 0 only → **Monitor** SNR matrix & **Offline Map** link lines. |
| **On-Flash `rangetest.csv`** | **ESP32 only** | **ESP32 only** | **ESP32 only** | **ESP32 only** | **ESP32 only** | Enable Wi-Fi at camp → click **Pull CSV** in *Packet Log & Tools*. |
| **Continuous Packet Archive** | Yes | Yes | Yes | RX'd | RX'd | SQLite `WAL` (`data/sahara_mesh_ops.db`) + daily `data/logs/packets_YYYY-MM-DD.jsonl`. |
| **Tracks (GPX / ATAK KML)** | Yes | Yes / Phone GPS | Yes | Yes | Fixed Pos | Export anytime via *Offline Map* or *Offline Export Center*. |
| **Optional I2C Sensors** | BME280 / INA219 | BME280 / INA219 | If wired | Sealed | INA219 / BME280 | Auto-detected at boot if enabled (great for 12V aux voltage/current or solar enclosure temp). |

---

## 3. Bundled `gavin2n/morocco-2027` Routes *(Plus Your Own GPX/KML)*

All 5 canonical GPX files from [`gavin2n/morocco-2027`](https://github.com/gavin2n/morocco-2027) (`https://gavin2n.github.io/morocco-2027/`) are bundled in `routes/` alongside the demo simulator and toggleable individually on the **Offline Map** tab:

| File | Map Label | Default | Role / Provenance Notes |
| :--- | :--- | :---: | :--- |
| `Morocco_2027_OSM_Hybrid_v3.gpx` | **Option 3 — Grand Sahara Hybrid v3** | **ON** | Primary expedition route: Eastern/Chigaga sand + **MO4 F6** Assa → Smara + Boujdour → Dakhla. |
| `Morocco_2027_OSM_Max_Sand.gpx` | **Option 2 — Max-Sand Variant** | Off | Alternative with zero F6 frontier gamble; focuses on dunes, oueds, and lagoons. |
| `Morocco_2027_OSM_Master_Expedition.gpx` | **Option 1 — Baseline v2 (MO4 F6)** | Off | Earlier master expedition track with MO4 F6 photo-verified correction. |
| `Morocco_Overland_Chris_Scott_OSM_Appendix.gpx` | **Chris Scott / TMT / H.A.T Atlas (112 Routes)** | Off | Regional piste appendix combining TMT v4.13, H.A.T v2.27, MO4 photo-verified F-tracks, and OSM corridors. |
| `Dakhla_Challenge_2012.gpx` | **Route 4 Ref — Dakhla Challenge 2012** | Off | Historical 7-day Midelt → Foum Zguid GPS reference track (not to Dakhla; Day 5 hits an abandoned track). |

> **Critical MO4 F6 Safety Note (`KM218`):** Southbound from Assa on **F6 (`Assa – Labouriat – Smara`)**, at **`KM218` (`27.4837, -10.6481`, F7 Crossroads)** always stay **South** toward `KM249` pinch point and Chott Mezwat. Turning **SE** leads into restricted military ground. The bundled `Hybrid_v3` and `Master_Expedition` GPXs reflect this corrected South routing.

To drop your own trip routes onto the map, drag-and-drop `.gpx` or `.kml` files onto the **Offline Map** sidebar (stored in `data/tracks/`, or `<data-dir>/tracks/` with `--data-dir`; 20 MB per file, and a same-named file with different content is saved as `name_2.gpx`). With `--data-dir`, **Sync** writes to `<data-dir>/routes/` and leaves the bundled files alone. To refresh the bundled Morocco GPXs from GitHub later, run:
```powershell
.venv\Scripts\python.exe scripts\import_morocco_routes.py
```
or click **Sync** on the **Offline Map** sidebar while online.

---

## 4. Offline OpenTopoMap Pack

Convoy Mesh Ops ships with a pre-bundled starter pack (**`assets/morocco_opentopo_starter.mbtiles`**) that automatically copies into `data/tiles/morocco_opentopo.mbtiles` on first run and loads as the **default offline base map** — showing real **contour lines, relief shading, passes, wadis, and tracks** with zero internet.

### What's Inside the Starter Pack
- **z5 – z8:** Full Morocco & Western Sahara bounding box (`21.8°N – 36.1°N`, `17.0°W – 1.0°W`).
- **z9:** Corridor (`pad=1`) around **all 5 imported Morocco routes**.
- **z10:** Exact corridor (`pad=0`) along the **4 main expedition routes** (`Hybrid v3`, `Max Sand`, `Baseline v2`, `Dakhla 2012`).
- Zooming past `z10` smoothly over-zooms cached topo contours (`maxNativeZoom`) instead of displaying broken tiles.

### Extending to z11 / z12 (or Caching Any Other Region)
1. **In the Web UI (*Offline Map → Offline OpenTopoMap Pack*):** Pick which route(s) to cache, select target zoom (`z10`, `z11`, or `z12`), review the tile/MB estimate, and click **Download / Extend**.
2. **Via CLI:**
   ```powershell
   .venv\Scripts\python.exe scripts\download_opentopo.py --route Morocco_2027_OSM_Hybrid_v3.gpx --minzoom 11 --maxzoom 11 --pad 0
   ```
3. **Live Auto-Cache:** While online on hotel/home Wi-Fi, switch **Base Map Source** to **`OpenTopoMap Live + Cache`** — every tile you pan/zoom over saves permanently into `data/tiles/morocco_opentopo.mbtiles` for offline use (works anywhere in the world). You can also drop custom MOBAC/QGIS `.mbtiles` packs directly into `data/tiles/`.

> **Tile etiquette & ATAK reuse:** OpenTopoMap is volunteer-run (`CC-BY-SA`, © OpenStreetMap contributors, SRTM). Our downloader gently paces requests (`0.22 s` delay, PNG validation, `Retry-After` backoff). Standard **MBTiles 1.3** files copy straight into **ATAK-CIV** (`atak/imagery/mobile/` or `Import Manager`) or **Meshtastic Android**.

---

## 5. Pre-Departure Customs & Field Checks

- **Customs & Spectrum:** Verify local import/licensing rules for external-antenna LoRa radios and GPS trackers, and confirm your **LoRa Region** matches the destination country before transmitting.
- **Dust & Heat:** Tape/cap unused USB and SMA ports against fine dust; keep LiPo cells shaded below 45°C (especially Qi2 powerbanks like MeshPocket).
- **Pre-Trip Bench Test:** Confirm every radio runs the same **`2.8.x`** firmware, test an ATAK drawn marker/route over LoRa (Port 78 V2), test `CLIENT_BASE` Store & Forward catch-up on a muted node, verify `standalone_tracker` PLI dots, and back up all YAMLs onto a spare encrypted USB stick.
