# ATAK-CIV 2.8, Morocco 2027 Routes & Offline OpenTopoMap

This page covers pairing Android EUDs with **ATAK-CIV**, logging RF/telemetry across the Sahara, working with the 5 imported **`gavin2n/morocco-2027`** GPX routes, and extending your bundled **Offline OpenTopoMap** pack.

---

## 1. ATAK-CIV 2.8 Native Setup (No Legacy Plugin)

Meshtastic Android App **2.8** removed the cross-process AIDL API, so the legacy Meshtastic ATAK Plugin **cannot work**. Use the built-in **Local TAK Server** instead:

1. **Uninstall** any old Meshtastic ATAK Plugin from Android `Settings → Apps`.
2. Install **Meshtastic Android App 2.8.x** and stock **ATAK-CIV**.
3. Pair the phone/tablet to its radio (BLE, or **USB-OTG** inside bouncing vehicles).
4. On the paired phone, open Meshtastic → `Settings → Advanced → TAK Server`:
   - **Enable Local TAK Server** = **ON** (listens only on loopback `127.0.0.1:8089` with mTLS certs).
   - **TAK Mesh Channel** = **`Ch 0 (Convoy)`** *(incoming TAK is accepted from any channel, outgoing MUST go on private Ch 0)*.
   - **Mesh to CoT Converter** = **ON** *(critical so `LEAD-V4` and `NAV-PKT` — which don't use `TAK` roles — still appear as live contacts on the ATAK map!)*.
   - Tap **Export TAK Data Package** → saves a `.zip` containing that phone's unique certificates.
5. Open **ATAK-CIV** → `Import Manager` → import that `.zip`. Confirm the TAK server line turns green and Meshtastic shows **`1 client connected`**.
6. **Prevent duplicate markers & airtime spikes:**
   - Keep ATAK using the **phone's own 1 Hz GPS** for smooth driving navigation.
   - Set ATAK's CoT PLI reporting rate to **~30–60s moving / 5–10 min stationary** so you don't crowd `EU_868`'s 10% duty cycle.
   - Enable **ATAK Tracks / Breadcrumbs** to record GPX/KML backups on each phone as well.

*(On Windows laptops running **WinTAK**, the official Meshtastic Desktop App 2.8+ exposes an equivalent Local TAK Server on `127.0.0.1:8089`.)*

---

## 2. Telemetry & RF Signal Logging Matrix

| Capability | `LEAD-V4` | `2× T114` | `NAV-PKT` | `SCOUT-TAG` | How It Is Captured |
| :--- | :---: | :---: | :---: | :---: | :--- |
| **Device Telemetry** (Bat %, V, Ch Util %, Air TX %) | `1800s` | `1800s` | `1800s` | `3600s` | Logged automatically in SQLite (`telemetry`) + JSONL + **Monitor** sparklines. |
| **Neighbor Info 0-Hop SNR** | `14400s` | `14400s` | Off | Off | Private Ch 0 only → **Monitor** SNR matrix & **Offline Map** link lines. |
| **On-Flash `rangetest.csv`** | **Yes** | No | No | No | ESP32-only. Enable Wi-Fi on V4 at camp → click **Pull CSV** in *Packet Log & Tools*. |
| **Continuous Packet Archive** | Yes | Yes | Yes | RX'd | SQLite `WAL` (`data/sahara_mesh_ops.db`) + daily `data/logs/packets_YYYY-MM-DD.jsonl`. |
| **Tracks (GPX / ATAK KML)** | Yes | Yes | Phone GPS | Yes | Export anytime via *Offline Map* or *Offline Export Center*. |
| **Optional I2C Sensors** | BME280 / INA219 | BME280 / INA219 | Sealed | Sealed | Auto-detected at boot if enabled (great for 12V aux battery voltage/current or desert temp). |

---

## 3. Imported `gavin2n/morocco-2027` Routes

All 5 canonical GPX files from [`gavin2n/morocco-2027`](https://github.com/gavin2n/morocco-2027) (`https://gavin2n.github.io/morocco-2027/`) are bundled in `routes/` and toggleable individually on the **Offline Map** tab:

| File | Map Label | Default | Role / Provenance Notes |
| :--- | :--- | :---: | :--- |
| `Morocco_2027_OSM_Hybrid_v3.gpx` | **Option 3 — Grand Sahara Hybrid v3** | **ON** | Primary expedition route: Eastern/Chigaga sand + **MO4 F6** Assa → Smara + Boujdour → Dakhla. |
| `Morocco_2027_OSM_Max_Sand.gpx` | **Option 2 — Max-Sand Variant** | Off | Alternative with zero F6 frontier gamble; focuses on dunes, oueds, and lagoons. |
| `Morocco_2027_OSM_Master_Expedition.gpx` | **Option 1 — Baseline v2 (MO4 F6)** | Off | Earlier master expedition track with MO4 F6 photo-verified correction. |
| `Morocco_Overland_Chris_Scott_OSM_Appendix.gpx` | **Chris Scott / TMT / H.A.T Atlas (112 Routes)** | Off | Regional piste appendix combining TMT v4.13, H.A.T v2.27, MO4 photo-verified F-tracks, and OSM corridors. |
| `Dakhla_Challenge_2012.gpx` | **Route 4 Ref — Dakhla Challenge 2012** | Off | Historical 7-day Midelt → Foum Zguid GPS reference track (not to Dakhla; Day 5 hits an abandoned track). |

> **Critical MO4 F6 Safety Note (`KM218`):** Southbound from Assa on **F6 (`Assa – Labouriat – Smara`)**, at **`KM218` (`27.4837, -10.6481`, F7 Crossroads)** always stay **South** toward `KM249` pinch point and Chott Mezwat. Turning **SE** leads into restricted military ground. The bundled `Hybrid_v3` and `Master_Expedition` GPXs reflect this corrected South routing.

To refresh the bundled GPXs from GitHub later, run:
```powershell
.venv\Scripts\python.exe scripts\import_morocco_routes.py
```
or click **Sync Morocco Routes** on the **Offline Map** sidebar while online.

---

## 4. Offline OpenTopoMap Pack

Sahara Mesh Ops ships with a pre-bundled starter pack (**`assets/morocco_opentopo_starter.mbtiles`**) that automatically copies into `data/tiles/morocco_opentopo.mbtiles` on first run and loads as the **default offline base map** — showing real **contour lines, relief shading, passes, wadis, and desert tracks** with zero internet.

### What's Inside the Starter Pack
- **z5 – z8:** Full Morocco & Western Sahara bounding box (`21.8°N – 36.1°N`, `17.0°W – 1.0°W`).
- **z9:** Corridor (`pad=1`) around **all 5 imported Morocco routes**.
- **z10:** Exact corridor (`pad=0`) along the **4 main expedition routes** (`Hybrid v3`, `Max Sand`, `Baseline v2`, `Dakhla 2012`).
- Zooming past `z10` smoothly over-zooms cached topo contours (`maxNativeZoom`) instead of displaying broken tiles.

### Extending to z11 / z12 Before Leaving Internet
You have two easy ways to add sharper close-up topo detail into `data/tiles/morocco_opentopo.mbtiles` (all additions are resumable and skip already-cached tiles):

1. **In the Web UI (*Offline Map → Offline OpenTopoMap Pack*):** Pick which route(s) to cache (`Hybrid v3` recommended to keep size compact), select target zoom (`z10`, `z11`, or `z12`), review the tile/MB estimate, and click **Download / Extend Pack**.
2. **Via CLI:**
   ```powershell
   .venv\Scripts\python.exe scripts\download_opentopo.py --route Morocco_2027_OSM_Hybrid_v3.gpx --minzoom 11 --maxzoom 11 --pad 0
   ```
3. **Live Auto-Cache:** While online on hotel/home Wi-Fi, switch **Base Map Source** to **`OpenTopoMap Live + Auto-Cache`** — every tile you pan/zoom over saves permanently into `data/tiles/morocco_opentopo.mbtiles` for offline desert use.

> **Tile etiquette & ATAK reuse:** OpenTopoMap is volunteer-run (`CC-BY-SA`, © OpenStreetMap contributors, SRTM). Our downloader gently paces requests (`0.22s` delay, PNG validation, `Retry-After` backoff) — keep `z12` focused on specific sand/pass stages rather than downloading the entire country. Because `data/tiles/morocco_opentopo.mbtiles` uses standard **MBTiles 1.3**, you can copy that exact file straight onto your Android phones for **ATAK-CIV** (`atak/imagery/mobile/` or `Import Manager`) or **Meshtastic Android** too!

---

## 5. Pre-Departure Customs & Field Checks

- **Customs:** Morocco, Algeria, Tunisia, and Mauritania apply varying rules to external-antenna radios and GPS trackers — check current border permit rules for your route before crossing.
- **Dust & Heat:** Tape/cap unused USB and SMA ports against fine *fesh-fesh* dust; keep all LiPo cells shaded (especially the 45°C-rated MeshPocket).
- **Pre-Trip Bench Test:** Confirm all 5 nodes run the same **2.8.x** firmware, verify an ATAK drawn marker/route crosses LoRa (port 78 V2), test V4 Store & Forward catch-up on a muted T114, test the unattached RAK Tag PLI dot, and back up all 5 YAMLs onto a spare USB stick.
