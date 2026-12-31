"""Pure-Python MBTiles 1.3 reader/writer, corridor planner, and polite OpenTopoMap downloader."""
from __future__ import annotations

import math
import sqlite3
import threading
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Set, Tuple

import httpx

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
OPENTOPO_HOSTS = (
    "https://a.tile.opentopomap.org",
    "https://b.tile.opentopomap.org",
    "https://c.tile.opentopomap.org",
)
USER_AGENT = "SaharaMeshOps/1.0 (+https://github.com/gavin2n/sahara-mesh-ops)"
AVG_TILE_BYTES = 24000  # conservative estimate for desert/mountain OpenTopoMap PNGs


def deg2tile(lat: float, lon: float, z: int) -> Tuple[int, int]:
    """Convert WGS84 lat/lon to Web Mercator Slippy tile (x, y)."""
    lat_c = max(-85.05112878, min(85.05112878, lat))
    n = 1 << z
    x = int((lon + 180.0) / 360.0 * n)
    lat_r = math.radians(lat_c)
    y = int((1.0 - math.asinh(math.tan(lat_r)) / math.pi) / 2.0 * n)
    x = max(0, min(n - 1, x))
    y = max(0, min(n - 1, y))
    return (x, y)


def xyz_to_tms_y(z: int, y: int) -> int:
    return (1 << z) - 1 - y


def init_mbtiles(
    path: Path,
    name: str = "Morocco OpenTopoMap",
    description: str = "Offline OpenTopoMap raster tiles for Morocco & Sahara convoy routes (CC-BY-SA, © OpenStreetMap / SRTM / OpenTopoMap).",
    bounds: str = "-17.0,21.8,-1.0,36.1",
    minzoom: int = 5,
    maxzoom: int = 12,
) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    try:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS metadata (
                name TEXT,
                value TEXT
            );
            CREATE UNIQUE INDEX IF NOT EXISTS metadata_name_idx ON metadata (name);
            CREATE TABLE IF NOT EXISTS tiles (
                zoom_level INTEGER,
                tile_column INTEGER,
                tile_row INTEGER,
                tile_data BLOB
            );
            CREATE UNIQUE INDEX IF NOT EXISTS tile_index ON tiles (zoom_level, tile_column, tile_row);
            """
        )
        meta = {
            "name": name,
            "type": "baselayer",
            "version": "1.3",
            "description": description,
            "format": "png",
            "bounds": bounds,
            "minzoom": str(minzoom),
            "maxzoom": str(maxzoom),
            "attribution": "Map data: © OpenStreetMap contributors, SRTM | Map style: © OpenTopoMap (CC-BY-SA)",
        }
        for k, v in meta.items():
            conn.execute(
                "INSERT INTO metadata(name, value) VALUES(?, ?) "
                "ON CONFLICT(name) DO UPDATE SET value = excluded.value",
                (k, v),
            )
        conn.commit()
    finally:
        conn.close()
    return path


def update_mbtiles_zoom_metadata(path: Path) -> None:
    if not path.exists():
        return
    conn = sqlite3.connect(str(path))
    try:
        row = conn.execute("SELECT MIN(zoom_level), MAX(zoom_level) FROM tiles").fetchone()
        if row and row[0] is not None and row[1] is not None:
            for k, v in (("minzoom", str(row[0])), ("maxzoom", str(row[1]))):
                conn.execute(
                    "INSERT INTO metadata(name, value) VALUES(?, ?) "
                    "ON CONFLICT(name) DO UPDATE SET value = excluded.value",
                    (k, v),
                )
            conn.commit()
    finally:
        conn.close()


def mbtiles_stats(path: Path) -> Dict[str, Any]:
    path = Path(path)
    if not path.exists():
        return {"exists": False, "path": str(path), "total_tiles": 0, "size_mb": 0.0, "zooms": {}}
    size_bytes = path.stat().st_size
    zooms: Dict[str, int] = {}
    total = 0
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        for z, cnt in conn.execute(
            "SELECT zoom_level, COUNT(*) FROM tiles GROUP BY zoom_level ORDER BY zoom_level"
        ):
            zooms[str(z)] = int(cnt)
            total += int(cnt)
        conn.close()
    except sqlite3.Error:
        pass
    return {
        "exists": True,
        "filename": path.name,
        "total_tiles": total,
        "size_mb": round(size_bytes / (1024 * 1024), 2),
        "size_bytes": size_bytes,
        "zooms": zooms,
        "minzoom": min((int(z) for z in zooms), default=None),
        "maxzoom": max((int(z) for z in zooms), default=None),
    }


def load_existing_tile_set(path: Path) -> Set[Tuple[int, int, int]]:
    """Return set of existing (z, x, y_xyz) tuples stored in MBTiles."""
    existing: Set[Tuple[int, int, int]] = set()
    if not path.exists():
        return existing
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        for z, col, tms_row in conn.execute("SELECT zoom_level, tile_column, tile_row FROM tiles"):
            y_xyz = (1 << int(z)) - 1 - int(tms_row)
            existing.add((int(z), int(col), y_xyz))
        conn.close()
    except sqlite3.Error:
        pass
    return existing


def write_tile_bytes(path: Path, z: int, x: int, y: int, data: bytes) -> None:
    if not data.startswith(PNG_MAGIC):
        raise ValueError("Refusing to store non-PNG payload in MBTiles.")
    if not path.exists():
        init_mbtiles(path)
    tms_y = xyz_to_tms_y(z, y)
    conn = sqlite3.connect(str(path), timeout=15.0)
    try:
        conn.execute(
            "INSERT INTO tiles(zoom_level, tile_column, tile_row, tile_data) VALUES(?, ?, ?, ?) "
            "ON CONFLICT(zoom_level, tile_column, tile_row) DO UPDATE SET tile_data = excluded.tile_data",
            (z, x, tms_y, sqlite3.Binary(data)),
        )
        conn.commit()
    finally:
        conn.close()


def _strip_ns(tag: str) -> str:
    return tag.split("}", 1)[-1] if "}" in tag else tag


def extract_points_from_gpx(path: Path) -> List[Tuple[float, float]]:
    pts: List[Tuple[float, float]] = []
    root = ET.fromstring(path.read_text(encoding="utf-8", errors="replace"))
    for elem in root.iter():
        if _strip_ns(elem.tag) in ("trkpt", "rtept", "wpt"):
            pts.append((float(elem.attrib["lat"]), float(elem.attrib["lon"])))
    return pts


def plan_bbox_tiles(
    south: float,
    west: float,
    north: float,
    east: float,
    minzoom: int,
    maxzoom: int,
) -> List[Tuple[int, int, int]]:
    tiles: List[Tuple[int, int, int]] = []
    for z in range(minzoom, maxzoom + 1):
        x0, y1 = deg2tile(south, west, z)
        x1, y0 = deg2tile(north, east, z)
        if x0 > x1:
            x0, x1 = x1, x0
        if y0 > y1:
            y0, y1 = y1, y0
        for x in range(x0, x1 + 1):
            for y in range(y0, y1 + 1):
                tiles.append((z, x, y))
    return tiles


def plan_corridor_tiles(
    points: Sequence[Tuple[float, float]],
    minzoom: int,
    maxzoom: int,
    pad: int = 0,
) -> List[Tuple[int, int, int]]:
    """Return unique ordered list of (z, x, y) tiles covering points + optional neighbor padding."""
    out: List[Tuple[int, int, int]] = []
    for z in range(minzoom, maxzoom + 1):
        n = 1 << z
        zset: Set[Tuple[int, int]] = set()
        for lat, lon in points:
            tx, ty = deg2tile(lat, lon, z)
            if pad <= 0:
                zset.add((tx, ty))
            else:
                for dx in range(-pad, pad + 1):
                    for dy in range(-pad, pad + 1):
                        nx = max(0, min(n - 1, tx + dx))
                        ny = max(0, min(n - 1, ty + dy))
                        zset.add((nx, ny))
        for x, y in sorted(zset):
            out.append((z, x, y))
    return out


def fetch_single_opentopo_tile(
    z: int,
    x: int,
    y: int,
    client: httpx.Client,
    host_idx: int = 0,
    max_retries: int = 3,
) -> bytes:
    last_err: Optional[Exception] = None
    for attempt in range(max_retries):
        base = OPENTOPO_HOSTS[(host_idx + attempt) % len(OPENTOPO_HOSTS)]
        url = f"{base}/{z}/{x}/{y}.png"
        try:
            resp = client.get(url)
            if resp.status_code == 200:
                data = resp.content
                if not data.startswith(PNG_MAGIC):
                    raise ValueError(f"Non-PNG response ({len(data)} bytes) for {z}/{x}/{y}")
                return data
            if resp.status_code in (429, 502, 503, 504):
                retry_after = resp.headers.get("Retry-After")
                wait_s = float(retry_after) if (retry_after and retry_after.isdigit()) else (1.5 * (2 ** attempt))
                time.sleep(min(wait_s, 15.0))
                last_err = RuntimeError(f"HTTP {resp.status_code} for {url}")
                continue
            raise RuntimeError(f"HTTP {resp.status_code} for {url}")
        except Exception as exc:
            last_err = exc
            if attempt < max_retries - 1:
                time.sleep(1.0 * (attempt + 1))
    raise RuntimeError(f"Failed fetching tile {z}/{x}/{y}: {last_err}")


def fetch_and_cache_opentopo(
    z: int,
    x: int,
    y: int,
    mbtiles_path: Path,
    timeout: float = 10.0,
) -> Optional[bytes]:
    """Read tile from local MBTiles; if absent, fetch from OpenTopoMap, cache it, and return bytes."""
    if mbtiles_path.exists():
        tms_y = xyz_to_tms_y(z, y)
        try:
            conn = sqlite3.connect(f"file:{mbtiles_path}?mode=ro", uri=True)
            row = conn.execute(
                "SELECT tile_data FROM tiles WHERE zoom_level=? AND tile_column=? AND tile_row=?",
                (z, x, tms_y),
            ).fetchone()
            conn.close()
            if row and row[0]:
                return bytes(row[0])
        except sqlite3.Error:
            pass

    if z < 0 or z > 17:
        return None
    try:
        with httpx.Client(timeout=timeout, headers={"User-Agent": USER_AGENT}) as client:
            data = fetch_single_opentopo_tile(z, x, y, client, host_idx=(x + y), max_retries=2)
        write_tile_bytes(mbtiles_path, z, x, y, data)
        return data
    except Exception:
        return None


def download_tiles_to_mbtiles(
    mbtiles_path: Path,
    tiles: Iterable[Tuple[int, int, int]],
    delay_secs: float = 0.22,
    timeout_secs: float = 15.0,
    progress_cb: Optional[Callable[[Dict[str, Any]], None]] = None,
    cancel_evt: Optional[threading.Event] = None,
    commit_every: int = 12,
) -> Dict[str, Any]:
    """Resumable polite downloader writing OpenTopoMap PNGs straight into MBTiles."""
    tile_list = list(dict.fromkeys(tiles))
    init_mbtiles(mbtiles_path)
    existing = load_existing_tile_set(mbtiles_path)
    total = len(tile_list)
    done = 0
    skipped = 0
    failed = 0
    pending_rows: List[Tuple[int, int, int, Any]] = []
    conn = sqlite3.connect(str(mbtiles_path), timeout=30.0)

    def flush() -> None:
        if not pending_rows:
            return
        conn.executemany(
            "INSERT INTO tiles(zoom_level, tile_column, tile_row, tile_data) VALUES(?, ?, ?, ?) "
            "ON CONFLICT(zoom_level, tile_column, tile_row) DO UPDATE SET tile_data = excluded.tile_data",
            pending_rows,
        )
        conn.commit()
        pending_rows.clear()

    try:
        with httpx.Client(timeout=timeout_secs, headers={"User-Agent": USER_AGENT}) as client:
            for idx, (z, x, y) in enumerate(tile_list):
                if cancel_evt and cancel_evt.is_set():
                    break
                if (z, x, y) in existing:
                    skipped += 1
                    if progress_cb and (idx % 10 == 0 or idx == total - 1):
                        progress_cb({"total": total, "done": done, "skipped": skipped, "failed": failed, "current_zoom": z})
                    continue
                try:
                    data = fetch_single_opentopo_tile(z, x, y, client, host_idx=idx)
                    pending_rows.append((z, x, xyz_to_tms_y(z, y), sqlite3.Binary(data)))
                    existing.add((z, x, y))
                    done += 1
                    if len(pending_rows) >= commit_every:
                        flush()
                except Exception:
                    failed += 1

                if progress_cb:
                    progress_cb({"total": total, "done": done, "skipped": skipped, "failed": failed, "current_zoom": z})
                if delay_secs > 0:
                    time.sleep(delay_secs)
        flush()
    finally:
        conn.close()
        update_mbtiles_zoom_metadata(mbtiles_path)

    stats = mbtiles_stats(mbtiles_path)
    return {
        "total": total,
        "done": done,
        "skipped": skipped,
        "failed": failed,
        "cancelled": bool(cancel_evt and cancel_evt.is_set()),
        "stats": stats,
    }


def estimate_tile_plan(
    tiles: Sequence[Tuple[int, int, int]],
    mbtiles_path: Optional[Path] = None,
) -> Dict[str, Any]:
    unique = list(dict.fromkeys(tiles))
    existing = load_existing_tile_set(mbtiles_path) if (mbtiles_path and mbtiles_path.exists()) else set()
    missing = sum(1 for t in unique if t not in existing)
    zoom_counts: Dict[str, int] = {}
    for z, _, _ in unique:
        zoom_counts[str(z)] = zoom_counts.get(str(z), 0) + 1
    return {
        "total_tiles": len(unique),
        "already_cached": len(unique) - missing,
        "to_download": missing,
        "estimated_mb": round((missing * AVG_TILE_BYTES) / (1024 * 1024), 1),
        "estimated_total_mb": round((len(unique) * AVG_TILE_BYTES) / (1024 * 1024), 1),
        "estimated_minutes": round((missing * 0.35) / 60.0, 1),
        "zooms": zoom_counts,
    }


class TileDownloadManager:
    """Single active background OpenTopoMap download job manager for FastAPI."""

    def __init__(self, mbtiles_path: Path) -> None:
        self.mbtiles_path = Path(mbtiles_path)
        self._lock = threading.RLock()
        self._thread: Optional[threading.Thread] = None
        self._cancel_evt = threading.Event()
        self._state: Dict[str, Any] = {
            "running": False,
            "total": 0,
            "done": 0,
            "skipped": 0,
            "failed": 0,
            "current_zoom": None,
            "cancelled": False,
            "last_error": "",
            "finished_at": None,
        }

    def status(self) -> Dict[str, Any]:
        with self._lock:
            out = dict(self._state)
        out["pack"] = mbtiles_stats(self.mbtiles_path)
        return out

    def start(self, tiles: List[Tuple[int, int, int]], delay_secs: float = 0.22) -> Dict[str, Any]:
        with self._lock:
            if self._thread and self._thread.is_alive():
                return {"ok": False, "message": "A tile download is already running.", "status": self.status()}
            self._cancel_evt = threading.Event()
            self._state = {
                "running": True,
                "total": len(set(tiles)),
                "done": 0,
                "skipped": 0,
                "failed": 0,
                "current_zoom": None,
                "cancelled": False,
                "last_error": "",
                "finished_at": None,
            }

            def _cb(prog: Dict[str, Any]) -> None:
                with self._lock:
                    self._state.update(prog)

            def _worker() -> None:
                try:
                    res = download_tiles_to_mbtiles(
                        self.mbtiles_path,
                        tiles,
                        delay_secs=delay_secs,
                        progress_cb=_cb,
                        cancel_evt=self._cancel_evt,
                    )
                    with self._lock:
                        self._state.update({
                            "running": False,
                            "done": res["done"],
                            "skipped": res["skipped"],
                            "failed": res["failed"],
                            "cancelled": res["cancelled"],
                            "finished_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                        })
                except Exception as exc:
                    with self._lock:
                        self._state.update({
                            "running": False,
                            "last_error": str(exc),
                            "finished_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                        })

            self._thread = threading.Thread(target=_worker, daemon=True, name="opentopo-dl")
            self._thread.start()
            return {"ok": True, "message": f"Started OpenTopoMap download ({len(set(tiles))} tiles).", "status": self.status()}

    def cancel(self) -> Dict[str, Any]:
        with self._lock:
            self._cancel_evt.set()
            return {"ok": True, "message": "Cancellation requested.", "status": self.status()}
