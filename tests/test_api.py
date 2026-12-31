"""End-to-end API tests running against Sahara 5-radio Demo Simulator."""
from pathlib import Path

from fastapi.testclient import TestClient

from app.main import create_app


def test_api_end_to_end_demo(tmp_path: Path):
    app = create_app(start_demo=True, data_dir=tmp_path)
    with TestClient(app) as client:
        st = client.get("/api/status")
        assert st.status_code == 200
        assert st.json()["connected"] is True
        assert st.json()["transport"] == "demo"

        nodes = client.get("/api/nodes").json()["nodes"]
        assert len(nodes) == 5

        # Provision & audit lead_v4
        prov = client.post("/api/provision", json={"profile_key": "lead_v4", "auto_backup": False})
        assert prov.status_code == 200
        assert prov.json()["audit"]["failed"] == 0

        # Mode switch OTA to offgrid_secure and back
        sw = client.post("/api/mode-switch", json={"target": "ota_fleet", "mode": "offgrid_secure", "preset": "MEDIUM_FAST"})
        assert sw.status_code == 200
        assert sw.json()["ok"] is True
        assert len(sw.json()["results"]) == 5

        sw_back = client.post("/api/mode-switch", json={"target": "ota_fleet", "mode": "public_convoy", "preset": "LONG_FAST"})
        assert sw_back.status_code == 200
        assert sw_back.json()["ok"] is True

        # Reset phrase guard
        bad_reset = client.post("/api/reset", json={"confirm_phrase": "nope", "wipe_keys": False})
        assert bad_reset.status_code == 400

        # Messaging & Traceroute & V4 rangetest pull
        msg = client.post("/api/messages/send", json={"text": "API test convoy check", "channel": 0})
        assert msg.status_code == 200
        tr = client.post("/api/tools/traceroute", json={"destination": "!c9d3421b"})
        assert tr.status_code == 200
        assert tr.json()["traceroute"]["to_id"] == "!c9d3421b"
        pull = client.post("/api/tools/pull-v4-csv", json={"host": "meshtastic.local"})
        assert pull.status_code == 200
        assert pull.json()["imported"] >= 1

        # Exports
        for kind, needle in (
            ("packets-csv", "API test convoy check"),
            ("packets-jsonl", "API test convoy check"),
            ("telemetry-csv", "battery_level"),
            ("rangetest-csv", "rx snr"),
            ("gpx", "<gpx"),
            ("kml", "<kml"),
        ):
            r = client.get(f"/api/exports/{kind}")
            assert r.status_code == 200
            assert needle in r.text

        # Static index served cleanly
        idx = client.get("/")
        assert idx.status_code == 200
        assert "Sahara Mesh Ops" in idx.text
