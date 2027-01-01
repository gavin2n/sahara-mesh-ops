"""Thread-safe SQLite WAL database, JSONL packet mirror, and GPX/KML/CSV exporters."""
from __future__ import annotations

import csv
import io
import json
import logging
import math
import os
import re
import sqlite3
import tempfile
import threading
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


from .paths import DATA_DIR

DEFAULT_DATA_DIR = DATA_DIR


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Return great-circle distance in meters between two WGS84 coordinates."""
    r = 6371000.0
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlam = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2.0) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlam / 2.0) ** 2
    return r * 2.0 * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))


def bearing_deg(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    dlam = math.radians(lon2 - lon1)
    y = math.sin(dlam) * math.cos(phi2)
    x = math.cos(phi1) * math.sin(phi2) - math.sin(phi1) * math.cos(phi2) * math.cos(dlam)
    return (math.degrees(math.atan2(y, x)) + 360.0) % 360.0


def _json_default(obj: Any) -> str:
    if isinstance(obj, (bytes, bytearray)):
        return obj.hex()
    return str(obj)


def _redact_admin_payload(payload: Any) -> Dict[str, Any]:
    """Admin messages carry channel PSKs and private keys, so only their type is ever stored."""
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except ValueError:
            payload = {}
    if not isinstance(payload, dict):
        payload = {}
    admin = payload.get("admin")
    kind = ""
    if isinstance(admin, dict):
        raw = admin.get("raw")
        if hasattr(raw, "WhichOneof"):
            kind = raw.WhichOneof("payload_variant") or ""
        if not kind and admin.get("redacted"):
            kind = str(admin.get("type") or "")
        if not kind:
            skip = ("raw", "sessionPasskey", "session_passkey", "redacted", "type")
            kind = next((str(k) for k in admin if k not in skip), "")
    if not re.fullmatch(r"[A-Za-z0-9_]{1,64}", kind):
        kind = "unknown"
    out: Dict[str, Any] = {"portnum": "ADMIN_APP", "admin": {"type": kind, "redacted": True}}
    if isinstance(payload.get("requestId"), int):
        out["requestId"] = payload["requestId"]
    return out


def _admin_summary(redacted: Dict[str, Any]) -> str:
    return f"Admin {redacted['admin']['type']} (redacted)"


class MeshDatabase:
    """WAL-backed SQLite store with append-only daily JSONL logging."""

    def __init__(self, db_path: Optional[Path] = None, logs_dir: Optional[Path] = None, is_demo: bool = False) -> None:
        self.is_demo = is_demo
        self.db_path = Path(db_path) if db_path else DEFAULT_DATA_DIR / "sahara_mesh_ops.db"
        self.logs_dir = Path(logs_dir) if logs_dir else DEFAULT_DATA_DIR / "logs"
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.logs_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self.jsonl_errors = 0
        self._conn =sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.execute("PRAGMA synchronous=NORMAL;")
            self._conn.execute("PRAGMA busy_timeout=5000;")
            self._init_schema()
            self._redact_legacy_admin()

    def _redact_legacy_admin(self) -> None:
        """One-time removal of admin secrets logged by earlier versions (rows and JSONL mirror)."""
        try:
            if self._conn.execute("PRAGMA user_version").fetchone()[0] >= 1:
                return
            self._conn.execute("PRAGMA secure_delete=ON")
            rows = self._conn.execute("SELECT id, payload_json FROM packets WHERE portnum = 'ADMIN_APP'").fetchall()
            for row in rows:
                redacted = _redact_admin_payload(row["payload_json"])
                self._conn.execute(
                    "UPDATE packets SET payload_json = ?, summary = ? WHERE id = ?",
                    (json.dumps(redacted), _admin_summary(redacted), row["id"]),
                )
            self._conn.commit()
            # Rewrite the file and empty the WAL so old key bytes do not survive in a raw SQLite export
            self._conn.execute("VACUUM")
            checkpoint = self._conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
            if checkpoint and checkpoint[0]:
                raise sqlite3.OperationalError("WAL checkpoint busy")
            for path in sorted(self.logs_dir.glob("packets_*.jsonl")):
                self._redact_jsonl(path)
            self._conn.execute("PRAGMA user_version = 1")
            self._conn.commit()
        except (sqlite3.Error, OSError) as exc:
            self._conn.rollback()
            logging.getLogger(__name__).warning(
                "Could not redact old admin packets (%s); will retry at next start.", type(exc).__name__
            )

    def _redact_jsonl(self, path: Path) -> None:
        fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".", suffix=".tmp")
        changed = False
        try:
            with os.fdopen(fd, "wb") as out, path.open("rb") as src:
                for line in src:
                    if b"ADMIN_APP" in line:
                        try:
                            record = json.loads(line)
                        except ValueError:
                            changed = True
                            continue
                        if isinstance(record, dict) and record.get("portnum") == "ADMIN_APP":
                            redacted = _redact_admin_payload(record.get("payload_json"))
                            record["payload_json"] = json.dumps(redacted)
                            record["summary"] = _admin_summary(redacted)
                            line = (json.dumps(record, ensure_ascii=False) + "\n").encode("utf-8")
                            changed = True
                    out.write(line)
                out.flush()
                os.fsync(out.fileno())
            if changed:
                os.replace(tmp_name, path)
        finally:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)

    def _init_schema(self) -> None:
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS nodes (
                node_id TEXT PRIMARY KEY,
                node_num INTEGER,
                long_name TEXT,
                short_name TEXT,
                hw_model TEXT,
                firmware TEXT,
                role TEXT,
                is_favorite INTEGER DEFAULT 0,
                public_key TEXT,
                last_heard REAL,
                snr REAL,
                rssi REAL,
                hops_away INTEGER,
                battery_level REAL,
                voltage REAL,
                ch_util REAL,
                air_util_tx REAL,
                uptime_secs INTEGER,
                lat REAL,
                lon REAL,
                alt REAL,
                speed REAL,
                heading REAL,
                sats INTEGER,
                raw_json TEXT
            );

            CREATE TABLE IF NOT EXISTS packets (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts TEXT NOT NULL,
                rx_time REAL,
                packet_id TEXT,
                from_id TEXT,
                to_id TEXT,
                channel INTEGER,
                portnum TEXT,
                snr REAL,
                rssi REAL,
                hop_start INTEGER,
                hop_limit INTEGER,
                hops_away INTEGER,
                distance_m REAL,
                summary TEXT,
                payload_json TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_packets_ts ON packets(ts DESC);
            CREATE INDEX IF NOT EXISTS idx_packets_from ON packets(from_id);
            CREATE INDEX IF NOT EXISTS idx_packets_port ON packets(portnum);

            CREATE TABLE IF NOT EXISTS positions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts TEXT NOT NULL,
                node_id TEXT NOT NULL,
                lat REAL NOT NULL,
                lon REAL NOT NULL,
                alt REAL,
                speed REAL,
                heading REAL,
                sats INTEGER,
                snr REAL,
                rssi REAL,
                distance_m REAL,
                source TEXT DEFAULT 'mesh'
            );
            CREATE INDEX IF NOT EXISTS idx_positions_node_ts ON positions(node_id, ts);

            CREATE TABLE IF NOT EXISTS telemetry (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts TEXT NOT NULL,
                node_id TEXT NOT NULL,
                metric_type TEXT NOT NULL,
                battery_level REAL,
                voltage REAL,
                ch_util REAL,
                air_util_tx REAL,
                uptime_secs INTEGER,
                temperature REAL,
                humidity REAL,
                pressure REAL,
                ch1_voltage REAL,
                ch1_current REAL,
                raw_json TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_telemetry_node_ts ON telemetry(node_id, ts);

            CREATE TABLE IF NOT EXISTS neighbors (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts TEXT NOT NULL,
                node_id TEXT NOT NULL,
                neighbor_id TEXT NOT NULL,
                snr REAL
            );
            CREATE INDEX IF NOT EXISTS idx_neighbors_pair ON neighbors(node_id, neighbor_id, ts DESC);

            CREATE TABLE IF NOT EXISTS traceroutes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts TEXT NOT NULL,
                from_id TEXT,
                to_id TEXT,
                route_json TEXT,
                snr_towards_json TEXT,
                route_back_json TEXT,
                snr_back_json TEXT
            );

            CREATE TABLE IF NOT EXISTS range_points (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts TEXT NOT NULL,
                sender_id TEXT,
                receiver_id TEXT,
                rx_lat REAL,
                rx_lon REAL,
                tx_lat REAL,
                tx_lon REAL,
                snr REAL,
                rssi REAL,
                distance_m REAL,
                payload TEXT,
                source TEXT DEFAULT 'mesh'
            );
            """
        )
        self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def move_demo_rows(self, demo_path: Path, demo_firmware: Dict[str, str]) -> int:
        """Move simulator rows that earlier versions stored here into the demo database.

        A node counts as demo only if its ID is a simulator ID AND its row carries the simulator's
        firmware string (real ingestion never writes that column). Returns the number of nodes moved.
        """
        with self._lock:
            try:
                ids = [
                    nid
                    for nid, firmware in demo_firmware.items()
                    if self._conn.execute(
                        "SELECT 1 FROM nodes WHERE node_id = ? AND firmware = ?", (nid, firmware)
                    ).fetchone()
                ]
                if not ids:
                    return 0
                # Make sure the destination exists with its schema
                MeshDatabase(db_path=demo_path, logs_dir=self.logs_dir / "demo", is_demo=True).close()
                self._conn.commit()  # ATTACH fails inside an open transaction
                self._conn.execute("ATTACH DATABASE ? AS demo", (str(demo_path),))
                try:
                    marks = ", ".join("?" for _ in ids)
                    for table, match_columns in (
                        ("packets", ("from_id", "to_id")),
                        ("positions", ("node_id",)),
                        ("telemetry", ("node_id",)),
                        ("neighbors", ("node_id",)),
                        ("traceroutes", ("from_id", "to_id")),
                        ("range_points", ("sender_id",)),
                        ("nodes", ("node_id",)),
                    ):
                        columns = ", ".join(
                            r[1] for r in self._conn.execute(f"PRAGMA main.table_info({table})") if r[1] != "id"
                        )
                        where = " OR ".join(f"{c} IN ({marks})" for c in match_columns)
                        params = tuple(ids) * len(match_columns)
                        verb, order = ("INSERT OR IGNORE", "") if table == "nodes" else ("INSERT", " ORDER BY id")
                        self._conn.execute(
                            f"{verb} INTO demo.{table} ({columns}) "
                            f"SELECT {columns} FROM main.{table} WHERE {where}{order}",
                            params,
                        )
                        self._conn.execute(f"DELETE FROM main.{table} WHERE {where}", params)
                    self._conn.commit()
                except sqlite3.Error:
                    self._conn.rollback()
                    raise
                finally:
                    self._conn.execute("DETACH DATABASE demo")
                return len(ids)
            except (sqlite3.Error, OSError) as exc:
                self._conn.rollback()
                logging.getLogger(__name__).warning(
                    "Could not move old demo rows (%s); will retry at next start.", type(exc).__name__
                )
                return 0

    def clear_demo_data(self) -> None:
        if not self.is_demo:
            raise RuntimeError("Refusing to clear a database that is not the demo database.")
        with self._lock:
            for tbl in (
                "nodes",
                "packets",
                "positions",
                "telemetry",
                "neighbors",
                "traceroutes",
                "range_points",
            ):
                self._conn.execute(f"DELETE FROM {tbl}")
            self._conn.commit()

    def _append_jsonl(self, record: Dict[str, Any]) -> None:
        day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        path = self.logs_dir / f"packets_{day}.jsonl"
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, default=_json_default, ensure_ascii=False) + "\n")

    def upsert_node(self, node: Dict[str, Any]) -> None:
        node_id = node.get("node_id")
        if not node_id:
            return
        fields = [
            "node_id", "node_num", "long_name", "short_name", "hw_model", "firmware",
            "role", "is_favorite", "public_key", "last_heard", "snr", "rssi",
            "hops_away", "battery_level", "voltage", "ch_util", "air_util_tx",
            "uptime_secs", "lat", "lon", "alt", "speed", "heading", "sats", "raw_json",
        ]
        with self._lock:
            existing = self._conn.execute(
                "SELECT * FROM nodes WHERE node_id = ?", (node_id,)
            ).fetchone()
            merged: Dict[str, Any] = dict(existing) if existing else {f: None for f in fields}
            merged["node_id"] = node_id
            for k, v in node.items():
                if k in merged and v is not None:
                    merged[k] = int(v) if k == "is_favorite" else v
            if merged.get("is_favorite") is None:
                merged["is_favorite"] = 0
            if "raw_json" in node and node["raw_json"] is not None:
                merged["raw_json"] = (
                    node["raw_json"]
                    if isinstance(node["raw_json"], str)
                    else json.dumps(node["raw_json"], default=_json_default)
                )
            placeholders = ", ".join("?" for _ in fields)
            cols = ", ".join(fields)
            updates = ", ".join(f"{f}=excluded.{f}" for f in fields if f != "node_id")
            self._conn.execute(
                f"INSERT INTO nodes ({cols}) VALUES ({placeholders}) "
                f"ON CONFLICT(node_id) DO UPDATE SET {updates}",
                tuple(merged[f] for f in fields),
            )
            self._conn.commit()

    def get_nodes(self) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM nodes ORDER BY COALESCE(last_heard, 0) DESC, node_id ASC"
            ).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                d["is_favorite"] = bool(d.get("is_favorite"))
                out.append(d)
            return out

    def get_node(self, node_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._conn.execute("SELECT * FROM nodes WHERE node_id = ?", (node_id,)).fetchone()
            if not row:
                return None
            d = dict(row)
            d["is_favorite"] = bool(d.get("is_favorite"))
            return d

    def get_node_coords(self, node_id: str) -> Optional[Tuple[float, float]]:
        with self._lock:
            row = self._conn.execute(
                "SELECT lat, lon FROM nodes WHERE node_id = ? AND lat IS NOT NULL AND lon IS NOT NULL",
                (node_id,),
            ).fetchone()
            if row and (row["lat"] != 0 or row["lon"] != 0):
                return (float(row["lat"]), float(row["lon"]))
            return None

    def log_packet(self, pkt: Dict[str, Any]) -> Dict[str, Any]:
        ts = pkt.get("ts") or utc_now_iso()
        payload = pkt.get("payload") or pkt.get("payload_json") or {}
        summary = str(pkt.get("summary") or "")
        if str(pkt.get("portnum")) == "ADMIN_APP":
            # Builds a new dict; the SDK packet is left untouched
            payload = _redact_admin_payload(payload)
            summary = _admin_summary(payload)
        payload_str = (
            payload if isinstance(payload, str) else json.dumps(payload, default=_json_default)
        )
        record = {
            "ts": ts,
            "rx_time": float(pkt.get("rx_time") or time.time()),
            "packet_id": str(pkt.get("packet_id") or ""),
            "from_id": pkt.get("from_id") or "",
            "to_id": pkt.get("to_id") or "",
            "channel": int(pkt.get("channel") or 0),
            "portnum": str(pkt.get("portnum") or "UNKNOWN"),
            "snr": pkt.get("snr"),
            "rssi": pkt.get("rssi"),
            "hop_start": pkt.get("hop_start"),
            "hop_limit": pkt.get("hop_limit"),
            "hops_away": pkt.get("hops_away"),
            "distance_m": pkt.get("distance_m"),
            "summary": summary,
            "payload_json": payload_str,
        }
        with self._lock:
            cur = self._conn.execute(
                """
                INSERT INTO packets (
                    ts, rx_time, packet_id, from_id, to_id, channel, portnum,
                    snr, rssi, hop_start, hop_limit, hops_away, distance_m, summary, payload_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record["ts"], record["rx_time"], record["packet_id"], record["from_id"],
                    record["to_id"], record["channel"], record["portnum"], record["snr"],
                    record["rssi"], record["hop_start"], record["hop_limit"], record["hops_away"],
                    record["distance_m"], record["summary"], record["payload_json"],
                ),
            )
            self._conn.commit()
            record["id"] = cur.lastrowid
        try:
            self._append_jsonl(record)
        except OSError as exc:
            with self._lock:
                self.jsonl_errors += 1
            logging.getLogger(__name__).warning("Could not write the JSONL packet mirror (%s).", type(exc).__name__)
        return record

    def get_packets(
        self,
        limit: int = 200,
        portnum: Optional[str] = None,
        channel: Optional[int] = None,
        node_id: Optional[str] = None,
        search: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        clauses: List[str] = []
        params: List[Any] = []
        if portnum:
            clauses.append("portnum = ?")
            params.append(portnum)
        if channel is not None:
            clauses.append("channel = ?")
            params.append(channel)
        if node_id:
            clauses.append("(from_id = ? OR to_id = ?)")
            params.extend([node_id, node_id])
        if search:
            clauses.append("(summary LIKE ? OR from_id LIKE ? OR to_id LIKE ? OR payload_json LIKE ?)")
            q = f"%{search}%"
            params.extend([q, q, q, q])
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(max(1, min(limit, 5000)))
        with self._lock:
            rows = self._conn.execute(
                f"SELECT * FROM packets {where} ORDER BY id DESC LIMIT ?", tuple(params)
            ).fetchall()
            return [dict(r) for r in rows]

    def log_position(self, pos: Dict[str, Any]) -> None:
        lat = pos.get("lat")
        lon = pos.get("lon")
        node_id = pos.get("node_id")
        if not node_id or lat is None or lon is None:
            return
        if abs(float(lat)) < 1e-6 and abs(float(lon)) < 1e-6:
            return
        ts = pos.get("ts") or utc_now_iso()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO positions (
                    ts, node_id, lat, lon, alt, speed, heading, sats, snr, rssi, distance_m, source
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    ts, node_id, float(lat), float(lon), pos.get("alt"), pos.get("speed"),
                    pos.get("heading"), pos.get("sats"), pos.get("snr"), pos.get("rssi"),
                    pos.get("distance_m"), pos.get("source") or "mesh",
                ),
            )
            self._conn.commit()

    def get_positions(self, node_id: Optional[str] = None, limit: Optional[int] = 2000) -> List[Dict[str, Any]]:
        """Return the newest ``limit`` rows in chronological order; None means all."""
        sql_limit = -1 if limit is None else limit  # SQLite treats a negative LIMIT as unlimited
        with self._lock:
            if node_id:
                rows = self._conn.execute(
                    "SELECT * FROM positions WHERE node_id = ? ORDER BY id DESC LIMIT ?",
                    (node_id, sql_limit),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM positions ORDER BY id DESC LIMIT ?", (sql_limit,)
                ).fetchall()
            return [dict(r) for r in reversed(rows)]

    def log_telemetry(self, item: Dict[str, Any]) -> None:
        node_id = item.get("node_id")
        if not node_id:
            return
        ts = item.get("ts") or utc_now_iso()
        raw = item.get("raw") or item.get("raw_json") or {}
        raw_str = raw if isinstance(raw, str) else json.dumps(raw, default=_json_default)
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO telemetry (
                    ts, node_id, metric_type, battery_level, voltage, ch_util, air_util_tx,
                    uptime_secs, temperature, humidity, pressure, ch1_voltage, ch1_current, raw_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    ts, node_id, item.get("metric_type") or "device_metrics",
                    item.get("battery_level"), item.get("voltage"),
                    item.get("ch_util"), item.get("air_util_tx"), item.get("uptime_secs"),
                    item.get("temperature"), item.get("humidity"), item.get("pressure"),
                    item.get("ch1_voltage"), item.get("ch1_current"), raw_str,
                ),
            )
            self._conn.commit()

    def get_telemetry(self, node_id: Optional[str] = None, limit: int = 500) -> List[Dict[str, Any]]:
        with self._lock:
            if node_id:
                rows = self._conn.execute(
                    "SELECT * FROM telemetry WHERE node_id = ? ORDER BY id DESC LIMIT ?",
                    (node_id, limit),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM telemetry ORDER BY id DESC LIMIT ?", (limit,)
                ).fetchall()
            return [dict(r) for r in rows]

    def log_neighbors(self, node_id: str, neighbors: List[Dict[str, Any]], ts: Optional[str] = None) -> None:
        if not node_id or not neighbors:
            return
        stamp = ts or utc_now_iso()
        with self._lock:
            for nb in neighbors:
                nid = nb.get("neighbor_id") or nb.get("node_id")
                if not nid:
                    continue
                self._conn.execute(
                    "INSERT INTO neighbors (ts, node_id, neighbor_id, snr) VALUES (?, ?, ?, ?)",
                    (stamp, node_id, nid, nb.get("snr")),
                )
            self._conn.commit()

    def get_latest_neighbors(self) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT n.* FROM neighbors n
                INNER JOIN (
                    SELECT node_id, neighbor_id, MAX(id) AS max_id
                    FROM neighbors
                    GROUP BY node_id, neighbor_id
                ) latest ON n.id = latest.max_id
                ORDER BY n.node_id, n.neighbor_id
                """
            ).fetchall()
            return [dict(r) for r in rows]

    def log_traceroute(self, tr: Dict[str, Any]) -> Dict[str, Any]:
        ts = tr.get("ts") or utc_now_iso()
        route_json = json.dumps(tr.get("route") or [])
        snr_to_json = json.dumps(tr.get("snr_towards") or [])
        back_json = json.dumps(tr.get("route_back") or [])
        snr_back_json = json.dumps(tr.get("snr_back") or [])
        with self._lock:
            cur = self._conn.execute(
                """
                INSERT INTO traceroutes (
                    ts, from_id, to_id, route_json, snr_towards_json, route_back_json, snr_back_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (ts, tr.get("from_id"), tr.get("to_id"), route_json, snr_to_json, back_json, snr_back_json),
            )
            self._conn.commit()
            return {
                "id": cur.lastrowid,
                "ts": ts,
                "from_id": tr.get("from_id"),
                "to_id": tr.get("to_id"),
                "route": tr.get("route") or [],
                "snr_towards": tr.get("snr_towards") or [],
                "route_back": tr.get("route_back") or [],
                "snr_back": tr.get("snr_back") or [],
            }

    def get_traceroutes(self, limit: int = 50) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM traceroutes ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
            out = []
            for r in rows:
                out.append(
                    {
                        "id": r["id"],
                        "ts": r["ts"],
                        "from_id": r["from_id"],
                        "to_id": r["to_id"],
                        "route": json.loads(r["route_json"] or "[]"),
                        "snr_towards": json.loads(r["snr_towards_json"] or "[]"),
                        "route_back": json.loads(r["route_back_json"] or "[]"),
                        "snr_back": json.loads(r["snr_back_json"] or "[]"),
                    }
                )
            return out

    def log_range_point(self, pt: Dict[str, Any]) -> None:
        ts = pt.get("ts") or utc_now_iso()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO range_points (
                    ts, sender_id, receiver_id, rx_lat, rx_lon, tx_lat, tx_lon,
                    snr, rssi, distance_m, payload, source
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    ts, pt.get("sender_id"), pt.get("receiver_id"),
                    pt.get("rx_lat"), pt.get("rx_lon"), pt.get("tx_lat"), pt.get("tx_lon"),
                    pt.get("snr"), pt.get("rssi"), pt.get("distance_m"),
                    pt.get("payload") or "", pt.get("source") or "mesh",
                ),
            )
            self._conn.commit()

    def get_range_points(self, limit: int = 2000) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM range_points ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
            return [dict(r) for r in rows]

    def get_stats(self) -> Dict[str, int]:
        with self._lock:
            counts = {}
            for tbl in ("nodes", "packets", "positions", "telemetry", "neighbors", "traceroutes", "range_points"):
                counts[tbl] = int(self._conn.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0])
            return counts

    # ---------------- Exporters ----------------

    def export_sqlite(self, dest: Path) -> None:
        """Write a consistent, standalone snapshot of the database (including WAL data) to ``dest``."""
        # A separate reader connection, without self._lock, so packet logging continues during the copy
        src = sqlite3.connect(str(self.db_path), timeout=5.0)
        try:
            dst = sqlite3.connect(str(dest))
            try:
                src.backup(dst)
                # The backup inherits WAL mode; switch so the single file is self-contained
                dst.execute("PRAGMA journal_mode=DELETE").fetchone()
            finally:
                dst.close()
        finally:
            src.close()

    def export_packets_csv(self) -> str:
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow([
            "id", "ts", "rx_time", "packet_id", "from_id", "to_id", "channel", "portnum",
            "snr", "rssi", "hop_start", "hop_limit", "hops_away", "distance_m", "summary", "payload_json",
        ])
        with self._lock:
            for r in self._conn.execute("SELECT * FROM packets ORDER BY id ASC"):
                writer.writerow([r[k] for k in (
                    "id", "ts", "rx_time", "packet_id", "from_id", "to_id", "channel", "portnum",
                    "snr", "rssi", "hop_start", "hop_limit", "hops_away", "distance_m", "summary", "payload_json",
                )])
        return buf.getvalue()

    def export_packets_jsonl(self) -> str:
        lines: List[str] = []
        with self._lock:
            for r in self._conn.execute("SELECT * FROM packets ORDER BY id ASC"):
                lines.append(json.dumps(dict(r), default=_json_default))
        return "\n".join(lines) + ("\n" if lines else "")

    def export_telemetry_csv(self) -> str:
        buf = io.StringIO()
        writer = csv.writer(buf)
        cols = [
            "id", "ts", "node_id", "metric_type", "battery_level", "voltage", "ch_util",
            "air_util_tx", "uptime_secs", "temperature", "humidity", "pressure",
            "ch1_voltage", "ch1_current",
        ]
        writer.writerow(cols)
        with self._lock:
            for r in self._conn.execute("SELECT * FROM telemetry ORDER BY id ASC"):
                writer.writerow([r[k] for k in cols])
        return buf.getvalue()

    def export_rangetest_csv(self) -> str:
        """Meshtastic-compatible rangetest.csv header format."""
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow([
            "time", "from", "sender name", "sender lat", "sender long",
            "rx lat", "rx long", "rx elevation", "rx snr", "distance", "rx rssi", "payload",
        ])
        node_names = {n["node_id"]: n.get("long_name") or n["node_id"] for n in self.get_nodes()}
        with self._lock:
            for r in self._conn.execute("SELECT * FROM range_points ORDER BY id ASC"):
                sname = node_names.get(r["sender_id"] or "", r["sender_id"] or "")
                writer.writerow([
                    r["ts"], r["sender_id"], sname, r["tx_lat"], r["tx_lon"],
                    r["rx_lat"], r["rx_lon"], "", r["snr"],
                    round(r["distance_m"], 1) if r["distance_m"] is not None else "",
                    r["rssi"], r["payload"],
                ])
        return buf.getvalue()

    def export_gpx(self) -> str:
        gpx = ET.Element(
            "gpx",
            {
                "version": "1.1",
                "creator": "Sahara Mesh Ops",
                "xmlns": "http://www.topografix.com/GPX/1/1",
            },
        )
        meta = ET.SubElement(gpx, "metadata")
        ET.SubElement(meta, "name").text = "Sahara Convoy Meshtastic Tracks"
        ET.SubElement(meta, "time").text = utc_now_iso()

        nodes = {n["node_id"]: n for n in self.get_nodes()}
        for nid, n in nodes.items():
            if n.get("lat") is not None and n.get("lon") is not None:
                wpt = ET.SubElement(gpx, "wpt", {"lat": f"{n['lat']:.6f}", "lon": f"{n['lon']:.6f}"})
                if n.get("alt") is not None:
                    ET.SubElement(wpt, "ele").text = f"{n['alt']:.1f}"
                ET.SubElement(wpt, "name").text = n.get("long_name") or nid
                ET.SubElement(wpt, "desc").text = (
                    f"Role={n.get('role')} Bat={n.get('battery_level')}% "
                    f"SNR={n.get('snr')}dB HW={n.get('hw_model')}"
                )

        positions = self.get_positions(limit=None)
        grouped: Dict[str, List[Dict[str, Any]]] = {}
        for p in positions:
            grouped.setdefault(p["node_id"], []).append(p)

        for nid, pts in grouped.items():
            trk = ET.SubElement(gpx, "trk")
            label = nodes.get(nid, {}).get("long_name") or nid
            ET.SubElement(trk, "name").text = f"{label} ({nid})"
            seg = ET.SubElement(trk, "trkseg")
            for p in pts:
                tp = ET.SubElement(seg, "trkpt", {"lat": f"{p['lat']:.6f}", "lon": f"{p['lon']:.6f}"})
                if p.get("alt") is not None:
                    ET.SubElement(tp, "ele").text = f"{p['alt']:.1f}"
                ET.SubElement(tp, "time").text = p["ts"]

        return '<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(gpx, encoding="unicode")

    def export_kml(self) -> str:
        """ATAK and Google Earth ready KML with color-coded convoy tracks."""
        colors = [
            "ff20a8e0",  # amber-blue AABBGGRR
            "fff09030",  # blue
            "ff50c878",  # emerald
            "ff30b0ff",  # sand-gold
            "ff5060e0",  # coral
        ]
        kml = ET.Element("kml", {"xmlns": "http://www.opengis.net/kml/2.2"})
        doc = ET.SubElement(kml, "Document")
        ET.SubElement(doc, "name").text = "Sahara Convoy Mesh Tracks"

        nodes = self.get_nodes()
        node_map = {n["node_id"]: n for n in nodes}
        for idx, n in enumerate(nodes):
            st = ET.SubElement(doc, "Style", {"id": f"trkStyle{idx}"})
            ls = ET.SubElement(st, "LineStyle")
            ET.SubElement(ls, "color").text = colors[idx % len(colors)]
            ET.SubElement(ls, "width").text = "3"

        positions = self.get_positions(limit=None)
        grouped: Dict[str, List[Dict[str, Any]]] = {}
        for p in positions:
            grouped.setdefault(p["node_id"], []).append(p)

        for idx, n in enumerate(nodes):
            nid = n["node_id"]
            label = n.get("long_name") or nid
            if n.get("lat") is not None and n.get("lon") is not None:
                pm = ET.SubElement(doc, "Placemark")
                ET.SubElement(pm, "name").text = label
                ET.SubElement(pm, "description").text = (
                    f"Node: {nid}\nRole: {n.get('role')}\nHW: {n.get('hw_model')}\n"
                    f"Battery: {n.get('battery_level')}% ({n.get('voltage')}V)\n"
                    f"SNR: {n.get('snr')} dB | RSSI: {n.get('rssi')} dBm\n"
                    f"AirUtilTX: {n.get('air_util_tx')}%"
                )
                pt = ET.SubElement(pm, "Point")
                alt = n.get("alt") or 0
                ET.SubElement(pt, "coordinates").text = f"{n['lon']:.6f},{n['lat']:.6f},{alt:.1f}"

            pts = grouped.get(nid) or []
            if len(pts) >= 2:
                pm = ET.SubElement(doc, "Placemark")
                ET.SubElement(pm, "name").text = f"{label} Track"
                ET.SubElement(pm, "styleUrl").text = f"#trkStyle{idx}"
                line = ET.SubElement(pm, "LineString")
                ET.SubElement(line, "tessellate").text = "1"
                coords = " ".join(
                    f"{p['lon']:.6f},{p['lat']:.6f},{(p.get('alt') or 0):.1f}" for p in pts
                )
                ET.SubElement(line, "coordinates").text = coords

        for nid, pts in grouped.items():
            if nid in node_map or len(pts) < 2:
                continue
            pm = ET.SubElement(doc, "Placemark")
            ET.SubElement(pm, "name").text = f"{nid} Track"
            line = ET.SubElement(pm, "LineString")
            ET.SubElement(line, "coordinates").text = " ".join(
                f"{p['lon']:.6f},{p['lat']:.6f},{(p.get('alt') or 0):.1f}" for p in pts
            )

        return '<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(kml, encoding="unicode")
