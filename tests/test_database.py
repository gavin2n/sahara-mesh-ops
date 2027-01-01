"""Tests for SQLite WAL store, Haversine math, daily JSONL mirror, and exporters."""
from pathlib import Path

from app.database import MeshDatabase, bearing_deg, haversine_m


def test_haversine_and_bearing():
    # Merzouga to Taouz (~19.8 km roughly South)
    d = haversine_m(31.0994, -4.0127, 30.9225, -3.9908)
    assert 18000 < d < 21500
    b = bearing_deg(31.0994, -4.0127, 30.9225, -3.9908)
    assert 165 < b < 185


def test_positions_newest_n_returned_ascending(tmp_path: Path):
    import re

    db = MeshDatabase(db_path=tmp_path / "pos.db", logs_dir=tmp_path / "logs")
    try:
        db.upsert_node({"node_id": "!n1", "node_num": 1, "long_name": "N1", "lat": 31.0, "lon": -4.0})
        for i in range(5):
            db.log_position({
                "node_id": "!n1",
                "lat": 31.0 + i * 0.01,
                "lon": -4.0,
                "ts": f"2026-01-0{i + 1}T12:00:00+00:00",
            })
        expected_ts = [f"2026-01-0{i + 1}T12:00:00+00:00" for i in (2, 3, 4)]
        expected_lats = [31.0 + i * 0.01 for i in (2, 3, 4)]

        # Map data source
        rows = db.get_positions(limit=3)
        assert [r["ts"] for r in rows] == expected_ts

        # GPX track points
        gpx_lats = [float(x) for x in re.findall(r'<trkpt lat="([-\d.]+)"', db.export_gpx(limit=3))]
        gpx_times = re.findall(r"<trkpt[^>]*>.*?<time>([^<]+)</time>", db.export_gpx(limit=3), re.S)
        assert gpx_lats == [round(x, 6) for x in expected_lats]
        assert gpx_times == expected_ts

        # KML track line
        kml = db.export_kml(limit=3)
        coords = re.search(r"<LineString>.*?<coordinates>([^<]+)</coordinates>", kml, re.S).group(1)
        kml_lats = [float(c.split(",")[1]) for c in coords.split()]
        assert kml_lats == [round(x, 6) for x in expected_lats]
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
