"""Offline MBTiles/XYZ raster tile server and bundled/uploaded GPX/KML route catalog."""
from __future__ import annotations

import json
import math
import re
import shutil
import sqlite3
import threading
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .paths import BUNDLE_ROOT, DATA_DIR, atomic_write_bytes

REPO_ROOT = BUNDLE_ROOT
DEFAULT_TILES_DIR = DATA_DIR / "tiles"
DEFAULT_TRACKS_DIR = DATA_DIR / "tracks"
DEFAULT_ROUTES_DIR = BUNDLE_ROOT / "routes"
DEFAULT_STARTER_MBTILES = BUNDLE_ROOT / "assets" / "morocco_opentopo_starter.mbtiles"
DEFAULT_ACTIVE_OPENTOPO = DEFAULT_TILES_DIR / "morocco_opentopo.mbtiles"

_SAFE_RE = re.compile(r"[^A-Za-z0-9._-]+")
_GEOJSON_CACHE: Dict[str, Tuple[float, Dict[str, Any]]] = {}
MAX_TRACK_BYTES = 20 * 1024 * 1024
_MAX_STEM_CHARS = 100
_UPLOAD_LOCK = threading.Lock()


def ensure_starter_mbtiles(
    starter_path: Optional[Path] = None,
    tiles_dir: Optional[Path] = None,
) -> Optional[Path]:
    """Copy pre-bundled Morocco OpenTopoMap starter pack into data/tiles/ on first run."""
    src = Path(starter_path) if starter_path else DEFAULT_STARTER_MBTILES
    dst_dir = Path(tiles_dir) if tiles_dir else DEFAULT_TILES_DIR
    dst_dir.mkdir(parents=True, exist_ok=True)
    dst = dst_dir / "morocco_opentopo.mbtiles"
    if not dst.exists() and src.exists():
        shutil.copy2(src, dst)
    return dst if dst.exists() else None


def _mbtiles_meta(path: Path) -> Dict[str, Any]:
    info: Dict[str, Any] = {
        "id": path.stem,
        "name": path.stem,
        "type": "mbtiles",
        "format": "png",
        "minzoom": 0,
        "maxzoom": 14,
        "bounds": None,
        "filename": path.name,
        "size_mb": round(path.stat().st_size / (1024 * 1024), 2),
    }
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        cur = conn.cursor()
        for k, v in cur.execute("SELECT name, value FROM metadata"):
            if k == "name" and v:
                info["name"] = v
            elif k == "format" and v:
                info["format"] = v.lower()
            elif k == "minzoom" and v:
                info["minzoom"] = int(v)
            elif k == "maxzoom" and v:
                info["maxzoom"] = int(v)
            elif k == "bounds" and v:
                try:
                    info["bounds"] = [float(x) for x in v.split(",")]
                except ValueError:
                    pass
        cnt_row = cur.execute("SELECT COUNT(*) FROM tiles").fetchone()
        info["tile_count"] = int(cnt_row[0]) if cnt_row else 0
        conn.close()
    except sqlite3.Error:
        info["tile_count"] = 0
    return info


def list_tile_sources(tiles_dir: Optional[Path] = None) -> List[Dict[str, Any]]:
    base = Path(tiles_dir) if tiles_dir else DEFAULT_TILES_DIR
    ensure_starter_mbtiles(tiles_dir=base)
    if not base.exists():
        return []
    sources: List[Dict[str, Any]] = []
    for p in sorted(base.glob("*.mbtiles")):
        sources.append(_mbtiles_meta(p))
    for p in sorted(base.iterdir()):
        if p.is_dir() and not p.name.startswith("."):
            zooms = [int(d.name) for d in p.iterdir() if d.is_dir() and d.name.isdigit()]
            if zooms:
                sources.append(
                    {
                        "id": p.name,
                        "name": p.name,
                        "type": "xyz",
                        "format": "png",
                        "minzoom": min(zooms),
                        "maxzoom": max(zooms),
                        "bounds": None,
                    }
                )
    return sources


def get_tile(
    source_id: str,
    z: int,
    x: int,
    y: int,
    tiles_dir: Optional[Path] = None,
) -> Optional[Tuple[bytes, str]]:
    """Fetch raster tile bytes and MIME type from MBTiles (TMS Y-flip) or XYZ folder."""
    if "/" in source_id or "\\" in source_id or ".." in source_id:
        return None
    base = Path(tiles_dir) if tiles_dir else DEFAULT_TILES_DIR

    mbtiles_path = (base / f"{source_id}.mbtiles").resolve()
    if mbtiles_path.exists() and mbtiles_path.parent == base.resolve():
        tms_y = (1 << z) - 1 - y
        try:
            conn = sqlite3.connect(f"file:{mbtiles_path}?mode=ro", uri=True)
            row = conn.execute(
                "SELECT tile_data FROM tiles WHERE zoom_level=? AND tile_column=? AND tile_row=?",
                (z, x, tms_y),
            ).fetchone()
            fmt_row = conn.execute("SELECT value FROM metadata WHERE name='format'").fetchone()
            conn.close()
            if row and row[0]:
                fmt = (fmt_row[0] if fmt_row else "png").lower()
                mime = {
                    "png": "image/png",
                    "jpg": "image/jpeg",
                    "jpeg": "image/jpeg",
                    "webp": "image/webp",
                    "pbf": "application/x-protobuf",
                }.get(fmt, "image/png")
                return (bytes(row[0]), mime)
        except sqlite3.Error:
            return None
        return None

    xyz_dir = (base / source_id).resolve()
    if xyz_dir.is_dir() and xyz_dir.parent == base.resolve():
        for ext, mime in (("png", "image/png"), ("jpg", "image/jpeg"), ("jpeg", "image/jpeg"), ("webp", "image/webp")):
            candidate = xyz_dir / str(z) / str(x) / f"{y}.{ext}"
            if candidate.exists():
                return (candidate.read_bytes(), mime)
    return None


def _strip_ns(tag: str) -> str:
    return tag.split("}", 1)[-1] if "}" in tag else tag


def _haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2.0) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2.0) ** 2
    return r * 2.0 * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))


def _geojson_stats(geo: Dict[str, Any]) -> Dict[str, Any]:
    lats: List[float] = []
    lons: List[float] = []
    tracks = 0
    waypoints = 0
    total_km = 0.0
    for feat in geo.get("features") or []:
        geom = feat.get("geometry") or {}
        gtype = geom.get("type")
        coords = geom.get("coordinates") or []
        if gtype == "Point" and len(coords) >= 2:
            waypoints += 1
            lons.append(float(coords[0]))
            lats.append(float(coords[1]))
        elif gtype == "LineString" and len(coords) >= 2:
            tracks += 1
            prev = None
            for c in coords:
                lo, la = float(c[0]), float(c[1])
                lons.append(lo)
                lats.append(la)
                if prev is not None:
                    total_km += _haversine_km(prev[0], prev[1], la, lo)
                prev = (la, lo)
    bbox = [round(min(lats), 5), round(min(lons), 5), round(max(lats), 5), round(max(lons), 5)] if lats else None
    return {
        "feature_count": len(geo.get("features") or []),
        "tracks": tracks,
        "waypoints": waypoints,
        "distance_km": round(total_km, 1),
        "bbox": bbox,
    }


def parse_gpx_to_geojson(xml_text: str, name: str = "GPX Route") -> Dict[str, Any]:
    root = ET.fromstring(xml_text)
    features: List[Dict[str, Any]] = []

    for elem in root.iter():
        tag = _strip_ns(elem.tag)
        if tag == "wpt":
            lat = float(elem.attrib["lat"])
            lon = float(elem.attrib["lon"])
            wname = ""
            for ch in elem:
                if _strip_ns(ch.tag) == "name" and ch.text:
                    wname = ch.text.strip()
            features.append(
                {
                    "type": "Feature",
                    "properties": {"name": wname or "Waypoint", "source": name},
                    "geometry": {"type": "Point", "coordinates": [lon, lat]},
                }
            )
        elif tag == "trk":
            tname = name
            for ch in elem:
                ctag = _strip_ns(ch.tag)
                if ctag == "name" and ch.text:
                    tname = ch.text.strip()
                elif ctag == "trkseg":
                    coords = []
                    for pt in ch:
                        if _strip_ns(pt.tag) == "trkpt":
                            coords.append([float(pt.attrib["lon"]), float(pt.attrib["lat"])])
                    if len(coords) >= 2:
                        features.append(
                            {
                                "type": "Feature",
                                "properties": {"name": tname, "source": name},
                                "geometry": {"type": "LineString", "coordinates": coords},
                            }
                        )
        elif tag == "rte":
            rname = name
            coords = []
            for ch in elem:
                ctag = _strip_ns(ch.tag)
                if ctag == "name" and ch.text:
                    rname = ch.text.strip()
                elif ctag == "rtept":
                    coords.append([float(ch.attrib["lon"]), float(ch.attrib["lat"])])
            if len(coords) >= 2:
                features.append(
                    {
                        "type": "Feature",
                        "properties": {"name": rname, "source": name},
                        "geometry": {"type": "LineString", "coordinates": coords},
                    }
                )

    return {"type": "FeatureCollection", "name": name, "features": features}


def parse_kml_to_geojson(xml_text: str, name: str = "KML Layer") -> Dict[str, Any]:
    root = ET.fromstring(xml_text)
    features: List[Dict[str, Any]] = []

    for elem in root.iter():
        if _strip_ns(elem.tag) != "Placemark":
            continue
        pname = name
        pdesc = ""
        for ch in elem:
            ctag = _strip_ns(ch.tag)
            if ctag == "name" and ch.text:
                pname = ch.text.strip()
            elif ctag == "description" and ch.text:
                pdesc = ch.text.strip()
        for sub in elem.iter():
            stag = _strip_ns(sub.tag)
            if stag == "Point":
                for c in sub.iter():
                    if _strip_ns(c.tag) == "coordinates" and c.text:
                        parts = c.text.strip().split(",")
                        if len(parts) >= 2:
                            features.append(
                                {
                                    "type": "Feature",
                                    "properties": {"name": pname, "description": pdesc, "source": name},
                                    "geometry": {"type": "Point", "coordinates": [float(parts[0]), float(parts[1])]},
                                }
                            )
            elif stag == "LineString":
                for c in sub.iter():
                    if _strip_ns(c.tag) == "coordinates" and c.text:
                        coords = []
                        for tok in c.text.replace("\n", " ").split():
                            parts = tok.split(",")
                            if len(parts) >= 2:
                                coords.append([float(parts[0]), float(parts[1])])
                        if len(coords) >= 2:
                            features.append(
                                {
                                    "type": "Feature",
                                    "properties": {"name": pname, "description": pdesc, "source": name},
                                    "geometry": {"type": "LineString", "coordinates": coords},
                                }
                            )
    return {"type": "FeatureCollection", "name": name, "features": features}


def _load_parsed_file(path: Path) -> Dict[str, Any]:
    key = str(path.resolve())
    mtime = path.stat().st_mtime
    cached = _GEOJSON_CACHE.get(key)
    if cached and cached[0] == mtime:
        return cached[1]
    text = path.read_text(encoding="utf-8", errors="replace")
    geo = parse_kml_to_geojson(text, name=path.name) if path.suffix.lower() == ".kml" else parse_gpx_to_geojson(text, name=path.name)
    _GEOJSON_CACHE[key] = (mtime, geo)
    return geo


def _load_route_manifest(routes_dir: Path) -> Dict[str, Dict[str, Any]]:
    manifest_file = routes_dir / "manifest.json"
    if not manifest_file.exists():
        return {}
    try:
        data = json.loads(manifest_file.read_text(encoding="utf-8"))
        return {r["id"]: r for r in (data.get("routes") or []) if "id" in r}
    except Exception:
        return {}


def _route_dirs(routes_dir: Optional[Path], synced_routes_dir: Optional[Path]) -> List[Path]:
    """Route folders in lookup order: routes synced into the data dir shadow the bundled ones."""
    rdir = Path(routes_dir) if routes_dir else DEFAULT_ROUTES_DIR
    return [Path(synced_routes_dir), rdir] if synced_routes_dir else [rdir]


def resolve_track_path(
    track_id: str,
    routes_dir: Optional[Path] = None,
    tracks_dir: Optional[Path] = None,
    *,
    synced_routes_dir: Optional[Path] = None,
) -> Optional[Path]:
    if "/" in track_id or "\\" in track_id or ".." in track_id:
        return None
    tdir = Path(tracks_dir) if tracks_dir else DEFAULT_TRACKS_DIR
    for base in (*_route_dirs(routes_dir, synced_routes_dir), tdir):
        if base.exists():
            cand = (base / track_id).resolve()
            if cand.parent == base.resolve() and cand.exists():
                return cand
    return None


def list_track_catalog(
    routes_dir: Optional[Path] = None,
    tracks_dir: Optional[Path] = None,
    *,
    synced_routes_dir: Optional[Path] = None,
) -> List[Dict[str, Any]]:
    """Return lightweight metadata for bundled Morocco 2027 routes and user-uploaded tracks."""
    route_dirs = _route_dirs(routes_dir, synced_routes_dir)
    tdir = Path(tracks_dir) if tracks_dir else DEFAULT_TRACKS_DIR
    catalog: List[Dict[str, Any]] = []
    seen = set()

    # Ordered manifest entries first
    manifest_entries = [
        (rdir, rid, meta) for rdir in route_dirs for rid, meta in _load_route_manifest(rdir).items()
    ]
    for rdir, rid, meta in manifest_entries:
        p = rdir / rid
        if rid in seen or not p.exists():
            continue
        seen.add(rid)
        catalog.append(
            {
                "id": rid,
                "filename": rid,
                "label": meta.get("label") or rid,
                "short_label": meta.get("short_label") or rid,
                "color": meta.get("color") or "#e09f3e",
                "default_visible": bool(meta.get("default_visible", False)),
                "tier": meta.get("tier") or "Route",
                "provenance": meta.get("provenance") or "",
                "bundled": True,
                "tracks": meta.get("tracks", 0),
                "waypoints": meta.get("waypoints", 0),
                "distance_km": meta.get("distance_km", 0.0),
                "bbox": meta.get("bbox"),
                "size_bytes": p.stat().st_size,
            }
        )

    # Any extra GPX/KML in routes/ not in manifest
    for rdir in route_dirs:
        if not rdir.exists():
            continue
        for p in sorted(rdir.iterdir()):
            if p.is_file() and p.suffix.lower() in (".gpx", ".kml") and p.name not in seen:
                seen.add(p.name)
                geo = _load_parsed_file(p)
                st = _geojson_stats(geo)
                catalog.append(
                    {
                        "id": p.name,
                        "filename": p.name,
                        "label": p.stem.replace("_", " "),
                        "short_label": p.stem[:20],
                        "color": "#e09f3e",
                        "default_visible": False,
                        "tier": "Bundled",
                        "provenance": "",
                        "bundled": True,
                        **st,
                        "size_bytes": p.stat().st_size,
                    }
                )

    # User-uploaded tracks in data/tracks/
    if tdir.exists():
        for p in sorted(tdir.iterdir()):
            if p.is_file() and p.suffix.lower() in (".gpx", ".kml"):
                try:
                    geo = _load_parsed_file(p)
                    st = _geojson_stats(geo)
                    catalog.append(
                        {
                            "id": p.name,
                            "filename": p.name,
                            "label": p.name,
                            "short_label": p.stem[:20],
                            "color": "#f59e0b",
                            "default_visible": True,
                            "tier": "Uploaded",
                            "provenance": "User uploaded GPX/KML overlay",
                            "bundled": False,
                            **st,
                            "size_bytes": p.stat().st_size,
                        }
                    )
                except Exception:
                    continue
    return catalog


def get_track_geojson(
    track_id: str,
    routes_dir: Optional[Path] = None,
    tracks_dir: Optional[Path] = None,
    *,
    synced_routes_dir: Optional[Path] = None,
) -> Optional[Dict[str, Any]]:
    path = resolve_track_path(
        track_id, routes_dir=routes_dir, tracks_dir=tracks_dir, synced_routes_dir=synced_routes_dir
    )
    if not path:
        return None
    return _load_parsed_file(path)


def _check_coordinates(geo: Dict[str, Any]) -> None:
    """NaN or out-of-range values would break the map and the JSON responses."""
    for feat in geo["features"]:
        geom = feat["geometry"]
        coords = geom["coordinates"]
        for lon, lat in [coords] if geom["type"] == "Point" else coords:
            # Comparisons with NaN are False, so this rejects it too
            if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
                raise ValueError("Track has coordinates outside the valid latitude/longitude range.")


def save_and_parse_track(
    filename: str,
    content_bytes: bytes,
    tracks_dir: Optional[Path] = None,
    *,
    synced_routes_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Validate an uploaded track, then store it without replacing a different file."""
    if len(content_bytes) > MAX_TRACK_BYTES:
        raise ValueError(f"Track file is larger than {MAX_TRACK_BYTES // (1024 * 1024)} MB.")
    safe_name = _SAFE_RE.sub("_", Path(filename).name).strip("_") or "route.gpx"
    safe_name = re.sub(r"\.{2,}", ".", safe_name)  # resolve_track_path rejects ".."
    suffix = Path(safe_name).suffix
    if suffix.lower() not in (".gpx", ".kml"):
        raise ValueError("Only .gpx and .kml files are accepted.")
    stem = Path(safe_name).stem[:_MAX_STEM_CHARS].rstrip(".")

    text = content_bytes.decode("utf-8", errors="replace").replace("\r\n", "\n").replace("\r", "\n")
    parse = parse_kml_to_geojson if suffix.lower() == ".kml" else parse_gpx_to_geojson
    geo = parse(text, name=safe_name)
    if not geo["features"]:
        raise ValueError("No waypoints, tracks or routes found in the file.")
    _check_coordinates(geo)

    target_dir = Path(tracks_dir) if tracks_dir else DEFAULT_TRACKS_DIR
    target_dir.mkdir(parents=True, exist_ok=True)
    with _UPLOAD_LOCK:
        number = 1
        while True:
            name = f"{stem}{suffix}" if number == 1 else f"{stem}_{number}{suffix}"
            out_path = target_dir / name
            # A route of the same name would be served instead of the upload
            if not any((base / name).exists() for base in _route_dirs(None, synced_routes_dir)):
                if not out_path.exists():
                    atomic_write_bytes(out_path, content_bytes)
                    break
                if out_path.read_bytes() == content_bytes:
                    break
            number += 1
    geo = _load_parsed_file(out_path)
    return {"id": name, "filename": name, "geojson": geo, **_geojson_stats(geo)}


def list_saved_tracks(tracks_dir: Optional[Path] = None) -> List[Dict[str, Any]]:
    """Back-compat helper listing catalog entries with geojson attached."""
    out = []
    for item in list_track_catalog(tracks_dir=tracks_dir):
        geo = get_track_geojson(item["id"], tracks_dir=tracks_dir)
        out.append({**item, "geojson": geo, "feature_count": len((geo or {}).get("features") or [])})
    return out
