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


def test_v4_wifi_provision_and_tcp_lockout_guard(tmp_path: Path):
    import pytest

    from app.database import MeshDatabase
    from app.mesh_service import RadioManager
    from app.profiles import create_default_blueprint

    # 1. API round-trip: save SSID/PSK, then re-provision with blank creds and confirm preservation
    app = create_app(start_demo=True, data_dir=tmp_path)
    with TestClient(app) as client:
        p1 = client.post(
            "/api/provision",
            json={
                "profile_key": "lead_v4",
                "auto_backup": False,
                "v4_wifi_enabled": True,
                "v4_wifi_ssid": "SaharaCamp",
                "v4_wifi_psk": "pass1234",
            },
        )
        assert p1.status_code == 200
        body1 = p1.json()
        assert body1["audit"]["failed"] == 0
        wifi_chk1 = next(c for c in body1["audit"]["checks"] if c["key"] == "v4_wifi")
        assert wifi_chk1["status"] == "pass"
        assert body1["blueprint"]["v4_wifi_enabled"] is True
        assert body1["blueprint"]["v4_wifi_ssid"] == "SaharaCamp"

        # Re-provision with blank SSID/PSK -> MUST preserve saved credentials on radio & blueprint
        p2 = client.post(
            "/api/provision",
            json={
                "profile_key": "lead_v4",
                "auto_backup": False,
                "v4_wifi_enabled": True,
                "v4_wifi_ssid": "",
                "v4_wifi_psk": "",
            },
        )
        assert p2.status_code == 200
        body2 = p2.json()
        assert body2["audit"]["failed"] == 0
        assert body2["blueprint"]["v4_wifi_ssid"] == "SaharaCamp"

        live_cfg = client.get("/api/config/live").json()["config"]
        assert live_cfg["network"]["wifi_enabled"] is True
        assert live_cfg["network"]["wifi_ssid"] == "SaharaCamp"
        assert live_cfg["network"]["wifi_psk"] == "pass1234"

    # 2. TCP lockout guard unit check
    db = MeshDatabase(db_path=tmp_path / "guard.db", logs_dir=tmp_path / "logs")
    try:
        bp = create_default_blueprint()
        rm = RadioManager(db=db, blueprint_getter=lambda: bp)
        rm.transport = "tcp"
        with pytest.raises(ValueError, match="refusing to disable V4 Wi-Fi"):
            rm.provision("lead_v4", auto_backup=False, v4_wifi_enabled=False)
    finally:
        db.close()


def test_ops_progress_debug_logs_redaction_and_tak_write(tmp_path: Path):
    from unittest.mock import MagicMock

    from meshtastic.protobuf import module_config_pb2

    from app.mesh_service import _write_module_config

    app = create_app(start_demo=True, data_dir=tmp_path)
    with TestClient(app) as client:
        bp = client.get("/api/blueprint").json()["blueprint"]
        convoy_psk = bp["convoy_psk"]
        wifi_secret = "SuperSecretWifi99!"

        prov = client.post(
            "/api/provision",
            json={
                "profile_key": "lead_v4",
                "auto_backup": False,
                "v4_wifi_enabled": True,
                "v4_wifi_ssid": "SaharaDebugNet",
                "v4_wifi_psk": wifi_secret,
            },
        )
        assert prov.status_code == 200
        assert prov.json()["audit"]["failed"] == 0

        ops = client.get("/api/ops/status")
        assert ops.status_code == 200
        data = ops.json()
        prog = data["progress"]
        assert prog["status"] == "success"
        assert prog["percent"] == 100
        step_keys = {s["key"] for s in prog["steps"]}
        assert {
            "preflight",
            "tx_open",
            "owner",
            "cfg_lora",
            "cfg_modules",
            "channels",
            "tx_commit",
            "verify",
        }.issubset(step_keys)
        assert len(data["logs"]) > 0

        log_txt = client.get("/api/ops/log.txt")
        assert log_txt.status_code == 200
        assert wifi_secret not in log_txt.text
        assert convoy_psk not in log_txt.text
        assert "***" in log_txt.text

        clr = client.post("/api/ops/clear")
        assert clr.status_code == 200
        assert client.get("/api/ops/status").json()["logs"] == []

    # Verify _write_module_config('tak') uses _sendAdmin instead of node.writeConfig('tak')
    mock_node = MagicMock()
    mock_node.moduleConfig = module_config_pb2.ModuleConfig()
    mock_iface = MagicMock()
    mock_iface.localNode = mock_node
    mock_node.iface = mock_iface

    _write_module_config(mock_node, "tak")
    mock_node.writeConfig.assert_not_called()
    mock_node._sendAdmin.assert_called_once()
    sent_admin = mock_node._sendAdmin.call_args.args[0]
    assert sent_admin.WhichOneof("payload_variant") == "set_module_config"
    assert sent_admin.set_module_config.WhichOneof("payload_variant") == "tak"


