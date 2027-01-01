"""Download and catalog all 5 canonical GPX route files from gavin2n/morocco-2027."""
from __future__ import annotations

import json
import math
import os
import tempfile
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List

import httpx

REPO_ROOT = Path(__file__).resolve().parent.parent
ROUTES_DIR = REPO_ROOT / "routes"
MANIFEST_PATH = ROUTES_DIR / "manifest.json"
RAW_BASE = "https://raw.githubusercontent.com/gavin2n/morocco-2027/main"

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


def _validate_route_payload(data: bytes, staged: Path) -> Dict[str, Any]:
    """Validate a downloaded GPX payload by writing it to a staging path; raise ValueError if unusable."""
    if not data.strip():
        raise ValueError(f"{staged.name}: empty payload")
    try:
        root = ET.fromstring(data)
    except ET.ParseError as exc:
        raise ValueError(f"{staged.name}: malformed XML ({exc})") from exc
    if _strip_ns(root.tag) != "gpx":
        raise ValueError(f"{staged.name}: root element is not <gpx>")
    staged.write_bytes(data)
    try:
        stats = compute_gpx_stats(staged)
    except (KeyError, ValueError) as exc:
        raise ValueError(f"{staged.name}: invalid GPX coordinates ({exc})") from exc
    if stats["points"] + stats["waypoints"] == 0:
        raise ValueError(f"{staged.name}: no track, route or waypoint points")
    return stats


def sync_morocco_routes(routes_dir: Path = ROUTES_DIR, timeout: float = 30.0) -> Dict[str, Any]:
    routes_dir.mkdir(parents=True, exist_ok=True)
    entries: List[Dict[str, Any]] = []
    # Stage inside routes_dir so the final os.replace stays on one filesystem.
    with tempfile.TemporaryDirectory(prefix=".sync-", dir=routes_dir) as staging_name:
        staging = Path(staging_name)
        with httpx.Client(timeout=timeout, follow_redirects=True, headers={"User-Agent": "SaharaMeshOps/1.0"}) as client:
            for spec in MOROCCO_ROUTE_SPECS:
                url = f"{RAW_BASE}/{spec['id']}"
                resp = client.get(url)
                resp.raise_for_status()
                stats = _validate_route_payload(resp.content, staging / spec["id"])
                entries.append({**spec, "source_repo": "gavin2n/morocco-2027", "source_url": url, **stats})

        manifest = {
            "source_repo": "gavin2n/morocco-2027",
            "source_pages": "https://gavin2n.github.io/morocco-2027/",
            "updated_at": datetime.now(timezone.utc).isoformat(),
            "routes": entries,
        }
        staged_manifest = staging / "manifest.json"
        staged_manifest.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        json.loads(staged_manifest.read_text(encoding="utf-8"))  # well-formed JSON before any swap

        # Every payload validated: only now replace the bundled files.
        for spec in MOROCCO_ROUTE_SPECS:
            os.replace(staging / spec["id"], routes_dir / spec["id"])
        os.replace(staged_manifest, routes_dir / "manifest.json")
    return manifest


if __name__ == "__main__":
    result = sync_morocco_routes()
    print(f"Synced {len(result['routes'])} routes from {result['source_repo']}:")
    for r in result["routes"]:
        print(
            f"  - {r['id']}: {r['tracks']} trks, {r['waypoints']} wpts, "
            f"{r['distance_km']} km, {r['size_bytes']} bytes, bbox={r['bbox']}"
        )
