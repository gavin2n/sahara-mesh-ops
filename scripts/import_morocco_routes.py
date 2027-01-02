"""Download and catalog all 5 canonical GPX route files from gavin2n/morocco-2027."""
from __future__ import annotations

import json
import math
import shutil
import sys
import tempfile
import threading
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List

import httpx

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from app.paths import replace_file  # noqa: E402

ROUTES_DIR = REPO_ROOT / "routes"
MANIFEST_PATH = ROUTES_DIR / "manifest.json"
RAW_BASE = "https://raw.githubusercontent.com/gavin2n/morocco-2027/main"
MAX_ROUTE_BYTES = 50 * 1024 * 1024
_SYNC_LOCK = threading.Lock()

MOROCCO_ROUTE_SPECS: List[Dict[str, Any]] = [
    {
        "id": "Morocco_2027_OSM_Hybrid_v3.gpx",
        "label": "Option 3 — Grand Sahara Hybrid v3",
        "short_label": "Hybrid v3 (Best)",
        "color": "#e09f3e",
        "default_visible": True,
        "tier": "Primary",
        "provenance": "Eastern/Chigaga sand + MO4 F6 (KM218 S, avoiding military SE) + Boujdour → Dakhla",
    },
    {
        "id": "Morocco_2027_OSM_Max_Sand.gpx",
        "label": "Option 2 — Max-Sand Variant",
        "short_label": "Max Sand",
        "color": "#e07a5f",
        "default_visible": False,
        "tier": "Variant",
        "provenance": "Zero F6 frontier gamble; dunes, oueds, and lagoons focus",
    },
    {
        "id": "Morocco_2027_OSM_Master_Expedition.gpx",
        "label": "Option 1 — Baseline v2 (MO4 F6)",
        "short_label": "Baseline v2",
        "color": "#4ea8de",
        "default_visible": False,
        "tier": "Variant",
        "provenance": "Original expedition master with MO4 F6 photo-verified correction",
    },
    {
        "id": "Morocco_Overland_Chris_Scott_OSM_Appendix.gpx",
        "label": "Chris Scott / TMT v4.13 / H.A.T Atlas (112 Routes)",
        "short_label": "MO/TMT/HAT Atlas",
        "color": "#52b788",
        "default_visible": False,
        "tier": "Atlas",
        "provenance": "TMT v4.13 + H.A.T v2.27 + MO4 Photo-Verified + MO3/MO4 OSM Corridors",
    },
    {
        "id": "Dakhla_Challenge_2012.gpx",
        "label": "Route 4 Ref — Dakhla Challenge 2012 (Midelt→Foum Zguid)",
        "short_label": "Dakhla 2012 Ref",
        "color": "#f4c95d",
        "default_visible": False,
        "tier": "Reference",
        "provenance": "7-day historical GPS reference track (not to Dakhla; Day 5 has abandoned track)",
    },
]


def _haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2.0) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2.0) ** 2
    return r * 2.0 * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))


def _strip_ns(tag: str) -> str:
    return tag.split("}", 1)[-1] if "}" in tag else tag


def compute_gpx_stats(gpx_path: Path) -> Dict[str, Any]:
    xml_text = gpx_path.read_text(encoding="utf-8", errors="replace")
    root = ET.fromstring(xml_text)
    tracks = 0
    waypoints = 0
    points = 0
    total_km = 0.0
    lats: List[float] = []
    lons: List[float] = []

    for elem in root.iter():
        tag = _strip_ns(elem.tag)
        if tag == "wpt":
            waypoints += 1
            lats.append(float(elem.attrib["lat"]))
            lons.append(float(elem.attrib["lon"]))
        elif tag == "trk":
            tracks += 1
        elif tag == "trkseg":
            prev = None
            for pt in elem:
                if _strip_ns(pt.tag) == "trkpt":
                    lat = float(pt.attrib["lat"])
                    lon = float(pt.attrib["lon"])
                    points += 1
                    lats.append(lat)
                    lons.append(lon)
                    if prev is not None:
                        total_km += _haversine_km(prev[0], prev[1], lat, lon)
                    prev = (lat, lon)
        elif tag == "rte":
            tracks += 1
            prev = None
            for pt in elem:
                if _strip_ns(pt.tag) == "rtept":
                    lat = float(pt.attrib["lat"])
                    lon = float(pt.attrib["lon"])
                    points += 1
                    lats.append(lat)
                    lons.append(lon)
                    if prev is not None:
                        total_km += _haversine_km(prev[0], prev[1], lat, lon)
                    prev = (lat, lon)

    bbox = (
        [round(min(lats), 5), round(min(lons), 5), round(max(lats), 5), round(max(lons), 5)]
        if lats
        else None
    )
    return {
        "tracks": tracks,
        "waypoints": waypoints,
        "points": points,
        "distance_km": round(total_km, 1),
        "bbox": bbox,  # [south, west, north, east]
        "size_bytes": gpx_path.stat().st_size,
    }


def _download(client: httpx.Client, url: str, dest: Path) -> None:
    size = 0
    with client.stream("GET", url) as resp:
        resp.raise_for_status()
        with dest.open("wb") as fh:
            for chunk in resp.iter_bytes():
                size += len(chunk)
                if size > MAX_ROUTE_BYTES:
                    raise ValueError(f"{dest.name} is larger than {MAX_ROUTE_BYTES} bytes.")
                fh.write(chunk)


def _validated_stats(path: Path) -> Dict[str, Any]:
    root = ET.fromstring(path.read_text(encoding="utf-8", errors="replace"))
    if _strip_ns(root.tag) != "gpx":
        raise ValueError(f"{path.name} is not a GPX file.")
    for elem in root.iter():
        if _strip_ns(elem.tag) in ("wpt", "trkpt", "rtept"):
            lat, lon = float(elem.attrib["lat"]), float(elem.attrib["lon"])
            if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
                raise ValueError(f"{path.name} has invalid coordinates.")
    stats = compute_gpx_stats(path)
    if stats["points"] <= 0 or stats["tracks"] <= 0:
        raise ValueError(f"{path.name} has no track points.")
    return stats


def _commit(staging: Path, routes_dir: Path, names: List[str]) -> None:
    """Move the staged files into place, restoring the previous ones if any step fails."""
    backup = staging / "backup"
    backup.mkdir()
    existed = set()
    for name in names:
        if (routes_dir / name).exists():
            shutil.copy2(routes_dir / name, backup / name)
            existed.add(name)
    touched: List[str] = []
    try:
        for name in names:
            replace_file(staging / name, routes_dir / name)
            touched.append(name)
    except BaseException as exc:
        failed: List[str] = []
        for name in touched:
            try:
                if name in existed:
                    replace_file(backup / name, routes_dir / name)
                else:
                    (routes_dir / name).unlink(missing_ok=True)
            except OSError:
                failed.append(name)
        if failed:
            raise RuntimeError(
                f"Route sync failed and could not restore {', '.join(failed)}; the originals are in {backup}."
            ) from exc
        raise


def sync_morocco_routes(routes_dir: Path = ROUTES_DIR, timeout: float = 30.0) -> Dict[str, Any]:
    routes_dir = Path(routes_dir)
    routes_dir.mkdir(parents=True, exist_ok=True)
    with _SYNC_LOCK:
        staging = Path(tempfile.mkdtemp(prefix=".sync-", dir=str(routes_dir)))
        keep_staging = False
        try:
            entries: List[Dict[str, Any]] = []
            with httpx.Client(
                timeout=timeout, follow_redirects=True, headers={"User-Agent": "SaharaMeshOps/1.0"}
            ) as client:
                for spec in MOROCCO_ROUTE_SPECS:
                    url = f"{RAW_BASE}/{spec['id']}"
                    staged = staging / spec["id"]
                    _download(client, url, staged)
                    stats = _validated_stats(staged)
                    entries.append({**spec, "source_repo": "gavin2n/morocco-2027", "source_url": url, **stats})

            manifest = {
                "source_repo": "gavin2n/morocco-2027",
                "source_pages": "https://gavin2n.github.io/morocco-2027/",
                "updated_at": datetime.now(timezone.utc).isoformat(),
                "routes": entries,
            }
            (staging / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
            try:
                # The manifest goes last, so it never describes files that are not in place yet
                _commit(staging, routes_dir, [e["id"] for e in entries] + ["manifest.json"])
            except RuntimeError:
                keep_staging = True  # it holds the only copy of the originals
                raise
            return manifest
        finally:
            if not keep_staging:
                shutil.rmtree(staging, ignore_errors=True)


if __name__ == "__main__":
    result = sync_morocco_routes()
    print(f"Synced {len(result['routes'])} routes from {result['source_repo']}:")
    for r in result["routes"]:
        print(
            f"  - {r['id']}: {r['tracks']} trks, {r['waypoints']} wpts, "
            f"{r['distance_km']} km, {r['size_bytes']} bytes, bbox={r['bbox']}"
        )
