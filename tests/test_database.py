"""Tests for SQLite WAL store, Haversine math, daily JSONL mirror, and exporters."""
import json
import shutil
import sqlite3
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from app.database import MeshDatabase, bearing_deg, haversine_m


def test_haversine_and_bearing():
    # Merzouga to Taouz (~19.8 km roughly South)
    d = haversine_m(31.0994, -4.0127, 30.9225, -3.9908)
    assert 18000 < d < 21500
    b = bearing_deg(31.0994, -4.0127, 30.9225, -3.9908)
    assert 165 < b < 185


def test_clear_demo_data_refuses_real_database(tmp_path: Path):
    db = MeshDatabase(db_path=tmp_path / "real.db", logs_dir=tmp_path / "logs")
    try:
        db.log_packet({"summary": "keep"})
        with pytest.raises(RuntimeError):
            db.clear_demo_data()
        assert db.get_stats()["packets"] == 1
    finally:
        db.close()


def test_legacy_demo_rows_are_moved(tmp_path: Path):
    db = MeshDatabase(db_path=tmp_path / "real.db", logs_dir=tmp_path / "logs")
    demo_path = tmp_path / "real_demo.db"
    firmware = {"!a8f104c2": "sim-fw", "!b4c219e8": "sim-fw"}
    try:
        db.upsert_node({"node_id": "!b4c219e8", "long_name": "Real node with a demo ID"})
        assert db.move_demo_rows(demo_path, firmware) == 0 and not demo_path.exists()

        db.upsert_node({"node_id": "!a8f104c2", "firmware": "sim-fw"})
        db.log_packet({"from_id": "!a8f104c2", "summary": "demo"})
        db.log_packet({"from_id": "!b4c219e8", "summary": "real"})
        db.log_position({"node_id": "!a8f104c2", "lat": 31.0, "lon": -4.0})
        assert db.move_demo_rows(demo_path, firmware) == 1
        assert [n["node_id"] for n in db.get_nodes()] == ["!b4c219e8"]
        assert [p["summary"] for p in db.get_packets()] == ["real"]
        assert db.get_stats()["positions"] == 0
        assert db.move_demo_rows(demo_path, firmware) == 0

        demo = MeshDatabase(db_path=demo_path, logs_dir=tmp_path / "logs" / "demo", is_demo=True)
        try:
            assert [p["summary"] for p in demo.get_packets()] == ["demo"]
            assert demo.get_stats()["positions"] == 1
        finally:
            demo.close()
    finally:
        db.close()


def test_admin_packets_are_redacted(tmp_path: Path):
    db = MeshDatabase(db_path=tmp_path / "a.db", logs_dir=tmp_path / "logs")
    try:
        payload = {"portnum": "ADMIN_APP", "requestId": 7, "admin": {"getChannelResponse": {"psk": "TOPSECRET"}}}
        row = db.log_packet({"portnum": "ADMIN_APP", "payload": payload, "summary": "TOPSECRET"})
        assert "TOPSECRET" not in str(row)
        assert "getChannelResponse" in row["payload_json"]
        assert payload["admin"]["getChannelResponse"]["psk"] == "TOPSECRET"
    finally:
        db.close()


def test_legacy_admin_rows_are_cleaned_once(tmp_path: Path, monkeypatch):
    db_path, logs = tmp_path / "old.db", tmp_path / "logs"
    db = MeshDatabase(db_path=db_path, logs_dir=logs)
    db.log_packet({"portnum": "TEXT_MESSAGE_APP", "summary": "hello", "payload": {"text": "hello"}})
    db.log_packet({"portnum": "ROUTING_APP", "payload": {"requestId": 5, "routing": {"errorReason": "NONE"}}})
    secret_payload = '{"portnum": "ADMIN_APP", "admin": {"getChannelResponse": {"psk": "TOPSECRETKEY"}}}'
    for _ in range(50):
        db._conn.execute(
            "INSERT INTO packets (ts, portnum, summary, payload_json) VALUES ('t', 'ADMIN_APP', 'x', ?)",
            (secret_payload,),
        )
    db._conn.execute("PRAGMA user_version = 0")
    db._conn.commit()
    others = [dict(r) for r in db.get_packets() if r["portnum"] != "ADMIN_APP"]
    db.close()

    jsonl = next(logs.glob("packets_*.jsonl"))
    kept = jsonl.read_bytes()
    admin_line = json.dumps({"portnum": "ADMIN_APP", "payload_json": secret_payload}) + "\n"
    jsonl.write_bytes(kept + admin_line.encode() + b'{"portnum": "ADMIN_APP", "TOPSECRETKEY\n')

    db = MeshDatabase(db_path=db_path, logs_dir=logs)
    try:
        assert "TOPSECRETKEY" not in db.export_packets_csv() + db.export_packets_jsonl()
        assert [r for r in db.get_packets() if r["portnum"] != "ADMIN_APP"] == others
        assert jsonl.read_bytes().startswith(kept)
        assert b"TOPSECRETKEY" not in jsonl.read_bytes()
        for path in (db_path, tmp_path / "old.db-wal"):
            if path.exists():
                assert b"TOPSECRETKEY" not in path.read_bytes()
        assert not list(logs.glob("*.tmp"))
    finally:
        db.close()

    monkeypatch.setattr(MeshDatabase, "_redact_jsonl", lambda *_a: pytest.fail("cleanup must run only once"))
    MeshDatabase(db_path=db_path, logs_dir=logs).close()


def test_positions_keep_newest_and_tracks_are_uncapped(tmp_path: Path):
    db = MeshDatabase(db_path=tmp_path / "p.db", logs_dir=tmp_path / "logs")
    try:
        total = 10_050
        base = datetime(2026, 3, 1, tzinfo=timezone.utc)
        rows = [
            (
                (base + timedelta(seconds=i)).isoformat(),
                "!bbbb" if 5000 <= i < 5005 else "!aaaa",
                30.0 + i * 0.0001,
                -4.0,
            )
            for i in range(total)
        ]
        db._conn.executemany("INSERT INTO positions (ts, node_id, lat, lon) VALUES (?, ?, ?, ?)", rows)
        db._conn.commit()

        assert [p["id"] for p in db.get_positions(limit=3)] == [total - 2, total - 1, total]
        assert [p["id"] for p in db.get_positions(node_id="!bbbb", limit=3)] == [5003, 5004, 5005]
        assert len(db.get_positions(limit=None)) == total

        gpx = db.export_gpx()
        assert rows[0][0] in gpx and rows[-1][0] in gpx
        assert len(ET.fromstring(gpx.encode()).findall(".//{http://www.topografix.com/GPX/1/1}trkpt")) == total

        kml = ET.fromstring(db.export_kml().encode())
        ns = "{http://www.opengis.net/kml/2.2}"
        coords = " ".join(e.text for e in kml.findall(f".//{ns}LineString/{ns}coordinates")).split()
        for row in (rows[0], rows[-1]):
            assert f"{row[3]:.6f},{row[2]:.6f},0.0" in coords
    finally:
        db.close()


def test_export_sqlite_snapshot_is_standalone(tmp_path: Path):
    db = MeshDatabase(db_path=tmp_path / "src.db", logs_dir=tmp_path / "logs")
    try:
        db.log_packet({"portnum": "TEXT_MESSAGE_APP", "summary": "in the wal"})
        db.log_position({"node_id": "!aaaa", "lat": 31.0, "lon": -4.0})
        snap = tmp_path / "snap.db"
        db.export_sqlite(snap)
        assert not (tmp_path / "snap.db-wal").exists()
        assert not (tmp_path / "snap.db-shm").exists()

        copy_dir = tmp_path / "copy"
        copy_dir.mkdir()
        shutil.copy(snap, copy_dir / "snap.db")
        conn = sqlite3.connect(str(copy_dir / "snap.db"))
        try:
            assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            assert conn.execute("SELECT summary FROM packets").fetchall() == [("in the wal",)]
            assert conn.execute("SELECT COUNT(*) FROM positions").fetchone()[0] == 1
            assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "delete"
        finally:
            conn.close()

        db.log_packet({"portnum": "TEXT_MESSAGE_APP", "summary": "after"})
        assert db.get_stats()["packets"] == 2
    finally:
        db.close()


def test_db_logging_and_exports(tmp_path: Path):
    db = MeshDatabase(db_path=tmp_path / "test.db", logs_dir=tmp_path / "logs")
    try:
        db.upsert_node({
            "node_id": "!a8f104c2",
            "node_num": 1,
            "long_name": "LEAD-V4",
            "short_name": "LEAD",
            "hw_model": "HELTEC_V4",
            "role": "CLIENT_BASE",
            "is_favorite": True,
            "battery_level": 99.0,
            "voltage": 13.8,
            "lat": 31.0994,
            "lon": -4.0127,
            "alt": 710.0,
        })
        db.log_position({
            "node_id": "!a8f104c2",
            "lat": 31.0994,
            "lon": -4.0127,
            "alt": 710.0,
            "snr": 8.5,
            "rssi": -72,
        })
        db.log_position({
            "node_id": "!a8f104c2",
            "lat": 30.9225,
            "lon": -3.9908,
            "alt": 690.0,
            "snr": 4.2,
            "rssi": -88,
        })
        db.log_packet({
            "packet_id": "abc1",
            "from_id": "!a8f104c2",
            "to_id": "^all",
            "channel": 0,
            "portnum": "TEXT_MESSAGE_APP",
            "snr": 8.5,
            "rssi": -72,
            "summary": "Check in OK",
            "payload": {"text": "Check in OK"},
        })
        db.log_telemetry({
            "node_id": "!a8f104c2",
            "metric_type": "device_metrics",
            "battery_level": 99.0,
            "voltage": 13.8,
            "ch_util": 5.5,
            "air_util_tx": 1.8,
        })
        db.log_neighbors("!a8f104c2", [{"neighbor_id": "!b4c219e8", "snr": 7.5}])
        db.log_traceroute({
            "from_id": "!a8f104c2",
            "to_id": "!c9d3421b",
            "route": ["!b4c219e8"],
            "snr_towards": [7.5, 5.2],
            "route_back": ["!b4c219e8"],
            "snr_back": [5.0, 7.2],
        })
        db.log_range_point({
            "sender_id": "!a8f104c2",
            "receiver_id": "!b4c219e8",
            "rx_lat": 30.9225,
            "rx_lon": -3.9908,
            "tx_lat": 31.0994,
            "tx_lon": -4.0127,
            "snr": 4.5,
            "rssi": -85,
            "distance_m": 19700.0,
            "payload": "seq 1",
        })

        assert db.get_stats()["packets"] == 1
        assert len(db.get_packets(portnum="TEXT_MESSAGE_APP")) == 1
        assert len(db.get_packets(search="Check in")) == 1
        assert len(db.get_latest_neighbors()) == 1
        assert len(db.get_traceroutes()) == 1
        assert list((tmp_path / "logs").glob("packets_*.jsonl"))

        assert "Check in OK" in db.export_packets_csv()
        assert "Check in OK" in db.export_packets_jsonl()
        assert "13.8" in db.export_telemetry_csv()
        assert "rx snr" in db.export_rangetest_csv()
        assert "<gpx" in db.export_gpx() and "<trkpt" in db.export_gpx()
        assert "<kml" in db.export_kml() and "<LineString>" in db.export_kml()
    finally:
        db.close()
