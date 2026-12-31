"""Offline MBTiles/XYZ raster tile server and GPX/KML route overlay parser."""
from __future__ import annotations

import re
import sqlite3
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

DEFAULT_TILES_DIR = Path(__file__).resolve().parent.parent / "data" / "tiles"
DEFAULT_TRACKS_DIR = Path(__file__).resolve().parent.parent / "data" / "tracks"
_SAFE_RE = re.compile(r"[^A-Za-z0-9._-]+")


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
        conn.close()
    except sqlite3.Error:
        pass
    return info


def list_tile_sources(tiles_dir: Optional[Path] = None) -> List[Dict[str, Any]]:
    base = Path(tiles_dir) if tiles_dir else DEFAULT_TILES_DIR
    if not base.exists():
        return []
    sources: List[Dict[str, Any]] = []
    for p in sorted(base.glob("*.mbtiles")):
        sources.append(_mbtiles_meta(p))
    for p in sorted(base.iterdir()):
        if p.is_dir() and not p.name.startswith("."):
            # Check if contains numeric zoom subfolders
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


def save_and_parse_track(
    filename: str,
    content_bytes: bytes,
    tracks_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    target_dir = Path(tracks_dir) if tracks_dir else DEFAULT_TRACKS_DIR
    target_dir.mkdir(parents=True, exist_ok=True)
    safe_name = _SAFE_RE.sub("_", Path(filename).name).strip("_") or "route.gpx"
    out_path = target_dir / safe_name
    out_path.write_bytes(content_bytes)
    text = content_bytes.decode("utf-8", errors="replace")
    lower = safe_name.lower()
    if lower.endswith(".kml"):
        geo = parse_kml_to_geojson(text, name=safe_name)
    else:
        geo = parse_gpx_to_geojson(text, name=safe_name)
    return {"filename": safe_name, "geojson": geo}


def list_saved_tracks(tracks_dir: Optional[Path] = None) -> List[Dict[str, Any]]:
    target_dir = Path(tracks_dir) if tracks_dir else DEFAULT_TRACKS_DIR
    if not target_dir.exists():
        return []
    out = []
    for p in sorted(target_dir.iterdir()):
        if p.is_file() and p.suffix.lower() in (".gpx", ".kml"):
            try:
                text = p.read_text(encoding="utf-8", errors="replace")
                geo = parse_kml_to_geojson(text, name=p.name) if p.suffix.lower() == ".kml" else parse_gpx_to_geojson(text, name=p.name)
                out.append({"filename": p.name, "feature_count": len(geo["features"]), "geojson": geo})
            except Exception:
                continue
    return out
