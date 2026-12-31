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




def test_stale_link_guard_and_reread_and_heal(tmp_path: Path, monkeypatch):
    from unittest.mock import MagicMock

    import pytest

    from app.database import MeshDatabase
    from app.mesh_service import RadioManager
    from app.profiles import build_desired_config, create_default_blueprint

    db = MeshDatabase(db_path=tmp_path / "heal.db", logs_dir=tmp_path / "logs")
    try:
        bp = create_default_blueprint()
        rm = RadioManager(db=db, blueprint_getter=lambda: bp)

        # 1. Dead link raises instead of returning stale SDK cache
        dead_iface = MagicMock()
        dead_iface.isConnected.is_set.return_value = False
        rm.iface = dead_iface
        rm.transport = "serial"
        with pytest.raises(RuntimeError, match="link is down"):
            rm.export_current_config()

        # 2. _reread_and_heal rewrites only dropped sections and verifies pass 2
        desired = build_desired_config(bp, "veh2_t114", mode="public_convoy")
        partial = build_desired_config(bp, "veh2_t114", mode="public_convoy")
        partial["device"]["role"] = "TAK"
        partial["bluetooth"]["mode"] = "RANDOM_PIN"
        clean = build_desired_config(bp, "veh2_t114", mode="public_convoy")

        live_iface = MagicMock()
        live_iface.isConnected.is_set.return_value = True
        live_iface.localNode = object()
        rm.iface = live_iface

        reads = [partial, clean]
        rewritten = []
        monkeypatch.setattr(rm, "_reopen_iface", lambda *a, **k: True)
        monkeypatch.setattr(rm, "export_current_config", lambda: reads.pop(0))
        monkeypatch.setattr(
            rm,
            "_apply_config_to_node",
            lambda _node, patch, _notes, **_kw: rewritten.append(patch),
        )
        monkeypatch.setattr("app.mesh_service.time.sleep", lambda _s: None)

        notes = []
        healed = rm._reread_and_heal(desired, notes)
        assert set(healed) == {"device", "bluetooth"}
        assert len(rewritten) == 1
        assert set(rewritten[0].keys()) == {"device", "bluetooth"}
        assert notes == []
    finally:
        db.close()


def test_convoy_roster_nodeinfo_atak_summary_and_exercise(tmp_path: Path, monkeypatch):
    from unittest.mock import MagicMock

    from app.database import MeshDatabase
    from app.mesh_service import RadioManager, _summarize_atak_packet

    # 1. _summarize_atak_packet extracts byte length + callsign hint
    payload_bytes = b"\x00\x00H\r\x04DIR5 Group SCTK - test"
    s = _summarize_atak_packet("ATAK_PLUGIN_V2", {"payload": payload_bytes})
    assert "TAK V2" in s and f"({len(payload_bytes)} B)" in s and "SCTK" in s
    s_hex = _summarize_atak_packet("ATAK_PLUGIN_V2", {"payload": payload_bytes.hex()})
    assert s_hex == s

    # 2. API tests: bind-node, request-nodeinfo, convoy-exercise (demo mode)
    app = create_app(start_demo=True, data_dir=tmp_path)
    with TestClient(app) as client:
        b = client.post("/api/blueprint/bind-node", json={"profile_key": "veh2_t114", "node_id": "!11223344"})
        assert b.status_code == 200
        assert b.json()["blueprint"]["profiles"]["veh2_t114"]["bound_node_id"] == "!11223344"

        ni = client.post("/api/tools/request-nodeinfo", json={"destination": "!11223344"})
        assert ni.status_code == 200 and ni.json()["ok"] is True

        ex = client.post("/api/tools/convoy-exercise", json={})
        assert ex.status_code == 200 and ex.json()["ok"] is True
        assert len(ex.json()["targets"]) == 4
        assert all(t["ack_ok"] for t in ex.json()["targets"])

    # 3. Live NODEINFO_APP clears stale TAK -> CLIENT when role is omitted,
    #    and OTA mode_switch targets only bound nodes with remote before ^local.
    db = MeshDatabase(db_path=tmp_path / "ni.db", logs_dir=tmp_path / "logs")
    try:
        from app.profiles import create_default_blueprint

        bp = create_default_blueprint()
        bp.profiles["lead_v4"].bound_node_id = "!aaaa0001"
        bp.profiles["veh2_t114"].bound_node_id = "!bbbb0002"
        rm = RadioManager(db=db, blueprint_getter=lambda: bp)

        db.upsert_node({"node_id": "!bbbb0002", "long_name": "Meshtastic 0002", "short_name": "0002", "role": "TAK"})
        rm._on_receive({
            "fromId": "!bbbb0002",
            "toId": "^all",
            "channel": 0,
            "rxSnr": 6.0,
            "rxRssi": -30,
            "decoded": {
                "portnum": "NODEINFO_APP",
                "user": {"longName": "SC Minimal Current Draw", "shortName": "SCT1", "hwModel": "HELTEC_MESH_NODE_T114"},
            },
        })
        updated = db.get_node("!bbbb0002")
        assert updated["long_name"] == "SC Minimal Current Draw"
        assert updated["short_name"] == "SCT1"
        assert updated["role"] == "CLIENT"

        # Add a stranger public node to verify OTA mode_switch skips it
        db.upsert_node({"node_id": "!deadbeef", "long_name": "Stranger", "short_name": "PUB"})
        order = []
        mock_iface = MagicMock()
        mock_iface.myInfo.my_node_num = int("aaaa0001", 16)
        mock_iface.nodesByNum = {int("aaaa0001", 16): {"user": {"id": "!aaaa0001"}}}
        mock_iface.localNode = object()
        mock_iface.getNode.side_effect = lambda d: (order.append(d) or object())
        rm.iface = mock_iface
        rm.transport = "serial"
        monkeypatch.setattr(rm, "_apply_config_to_node", lambda node, _patch, _notes: order.append("^local") if node is mock_iface.localNode else None)
        res = rm.mode_switch(target="ota_fleet", mode="offgrid_secure", preset="MEDIUM_FAST")
        assert res["ok"] is True
        assert [r["node_id"] for r in res["results"]] == ["!bbbb0002", "^local"]
        assert "!deadbeef" not in [r["node_id"] for r in res["results"]]
    finally:
        db.close()


def test_secrets_bundle_export_and_import(tmp_path: Path):
    from app.backups import save_backup

    src_dir = tmp_path / "src"
    dst_dir = tmp_path / "dst"

    # Seed source app with bound node + 1 YAML backup
    app1 = create_app(start_demo=True, data_dir=src_dir)
    with TestClient(app1) as c1:
        bp1 = c1.post(
            "/api/blueprint/bind-node",
            json={"profile_key": "veh2_t114", "node_id": "!11223344", "public_key_sha256": "deadbeef12345678"},
        ).json()["blueprint"]
        save_backup(
            {"owner": "SC Test", "security": {"private_key": "TEST_PRIV==", "public_key": "TEST_PUB=="}},
            {"node_id": "!11223344", "short_name": "SCT1", "public_key": "TEST_PUB=="},
            label="golden",
            backups_dir=src_dir / "backups",
        )
        exp = c1.get("/api/secrets/export")
        assert exp.status_code == 200
        bundle = exp.json()
        assert bundle["schema_version"] == 1
        assert len(bundle["backups"]) == 1

        dl = c1.get("/api/secrets/export?download=true")
        assert dl.status_code == 200
        assert "sahara_secrets_bundle.json" in dl.headers.get("content-disposition", "")

    # Import into fresh destination app and verify full round-trip
    app2 = create_app(start_demo=True, data_dir=dst_dir)
    with TestClient(app2) as c2:
        imp = c2.post("/api/secrets/import", json=bundle)
        assert imp.status_code == 200
        body = imp.json()
        assert body["ok"] is True
        assert body["backups_imported"] == 1
        assert body["blueprint"]["convoy_psk"] == bp1["convoy_psk"]
        assert body["blueprint"]["fixed_ble_pin"] == bp1["fixed_ble_pin"]
        assert body["blueprint"]["profiles"]["veh2_t114"]["bound_node_id"] == "!11223344"
        assert len(c2.get("/api/backups").json()["backups"]) == 1

        # Reject path traversal backup filename
        bad = c2.post(
            "/api/secrets/import",
            json={"blueprint": bp1, "backups": {"../evil.yaml": "x: 1"}},
        )
        assert bad.status_code == 400

        # Also accept raw fleet_blueprint.json directly
        raw_imp = c2.post("/api/secrets/import", json=bp1)
        assert raw_imp.status_code == 200
        assert raw_imp.json()["backups_imported"] == 0
        assert raw_imp.json()["blueprint"]["convoy_psk"] == bp1["convoy_psk"]


def test_guest_invite_export_strips_personal_nodes_and_imports(tmp_path: Path):
    from app.backups import save_backup

    src_dir = tmp_path / "src"
    dst_dir = tmp_path / "dst"

    app1 = create_app(start_demo=True, data_dir=src_dir)
    with TestClient(app1) as c1:
        # Seed personal node binding, Wi-Fi creds, and a private-key YAML backup
        bp1 = c1.get("/api/blueprint").json()["blueprint"]
        bp1["v4_wifi_enabled"] = True
        bp1["v4_wifi_ssid"] = "OwnerHotspot"
        bp1["v4_wifi_psk"] = "OwnerWifiSecret!"
        bp1["profiles"]["veh2_t114"]["bound_node_id"] = "!11223344"
        bp1["profiles"]["veh2_t114"]["bound_public_key_sha256"] = "deadbeef12345678"
        saved = c1.put("/api/blueprint", json=bp1)
        assert saved.status_code == 200

        save_backup(
            {"owner": "SC Lead", "security": {"private_key": "OWNER_PRIV==", "public_key": "OWNER_PUB=="}},
            {"node_id": "!11223344", "short_name": "SCT1", "public_key": "OWNER_PUB=="},
            label="golden",
            backups_dir=src_dir / "backups",
        )

        exp = c1.get("/api/secrets/export-guest")
        assert exp.status_code == 200
        guest = exp.json()
        assert guest["schema_version"] == 1
        assert guest["bundle_type"] == "guest_invite"
        assert guest["backups"] == {}

        gbp = guest["blueprint"]
        assert gbp["convoy_psk"] == bp1["convoy_psk"]
        assert gbp["fixed_ble_pin"] == bp1["fixed_ble_pin"]
        assert gbp["v4_wifi_enabled"] is False
        assert gbp["v4_wifi_ssid"] == ""
        assert gbp["v4_wifi_psk"] == ""

        # Strictly guest_gps + guest_nogps, with zero owner node names, IDs, or secrets
        assert set(gbp["profiles"].keys()) == {"guest_gps", "guest_nogps"}
        serialized = exp.text
        for forbidden in ("lead_v4", "veh2_t114", "veh3_t114", "nav_pocket", "scout_tag", "SCV4", "SCT1", "SCT2", "SCPK", "SCTK", "!11223344", "OwnerHotspot", "OwnerWifiSecret!", "OWNER_PRIV=="):
            assert forbidden not in serialized

        dl = c1.get("/api/secrets/export-guest?download=true")
        assert dl.status_code == 200
        assert "sahara_guest_invite.json" in dl.headers.get("content-disposition", "")

        # Optional custom callsign prefill
        custom = c1.get("/api/secrets/export-guest?long_name=SC+Desert+Fox&short_name=SCFX")
        assert custom.status_code == 200
        assert custom.json()["blueprint"]["profiles"]["guest_gps"]["long_name"] == "SC Desert Fox"
        assert custom.json()["blueprint"]["profiles"]["guest_gps"]["short_name"] == "SCFX"

    # Import into a fresh app and confirm both guest profiles provision & pass audit
    app2 = create_app(start_demo=True, data_dir=dst_dir)
    with TestClient(app2) as c2:
        imp = c2.post("/api/secrets/import", json=guest)
        assert imp.status_code == 200
        body = imp.json()
        assert body["ok"] is True
        assert body["backups_imported"] == 0
        assert set(body["blueprint"]["profiles"].keys()) == {"guest_gps", "guest_nogps"}
        assert body["blueprint"]["convoy_psk"] == bp1["convoy_psk"]
        assert body["blueprint"]["fixed_ble_pin"] == bp1["fixed_ble_pin"]

        for gkey in ("guest_gps", "guest_nogps"):
            prov = c2.post("/api/provision", json={"profile_key": gkey, "auto_backup": False})
            assert prov.status_code == 200
            assert prov.json()["audit"]["failed"] == 0


def test_generic_device_catalog_crud_tuning_and_tailored_guest_invite(tmp_path: Path):
    src_dir = tmp_path / "src"
    dst_dir = tmp_path / "dst"

    app1 = create_app(start_demo=True, data_dir=src_dir)
    with TestClient(app1) as c1:
        cat = c1.get("/api/device-catalog")
        assert cat.status_code == 200
        cdata = cat.json()
        assert len(cdata["hardware_presets"]) == 5
        assert len(cdata["role_presets"]) == 5

        # Create LilyGO T-Beam (gps_handheld + client)
        r_tb = c1.post(
            "/api/blueprint/profiles",
            json={
                "hardware_class": "gps_handheld",
                "role_preset": "client",
                "long_name": "SC TBeam Test",
                "short_name": "SCTB",
            },
        )
        assert r_tb.status_code == 200
        tb_key = r_tb.json()["profile_key"]
        assert c1.post("/api/provision", json={"profile_key": tb_key, "auto_backup": False}).json()["audit"]["failed"] == 0

        # Create Seeed T1000-E (compact_tracker + tracker_beacon)
        r_t1k = c1.post(
            "/api/blueprint/profiles",
            json={
                "hardware_class": "compact_tracker",
                "role_preset": "tracker_beacon",
                "long_name": "SC T1000 Card",
                "short_name": "SCTK",
            },
        )
        assert r_t1k.status_code == 200
        t1k_key = r_t1k.json()["profile_key"]
        prov_t1k = c1.post("/api/provision", json={"profile_key": t1k_key, "auto_backup": False})
        assert prov_t1k.status_code == 200
        assert prov_t1k.json()["audit"]["failed"] == 0

        # PUT update tuning
        upd = c1.put(
            f"/api/blueprint/profiles/{tb_key}",
            json={
                "role_preset": "client_mute",
                "tx_power": 20,
                "rx_boosted_gain": False,
                "cadence": "battery_saver",
            },
        )
        assert upd.status_code == 200
        uprof = upd.json()["profile"]
        assert uprof["role"] == "CLIENT_MUTE"
        assert uprof["tx_power"] == 20
        assert uprof["rx_boosted_gain"] is False
        assert uprof["cadence"] == "battery_saver"

        # Inline tuning overrides on POST /api/provision persist and pass audit
        prov_ovr = c1.post(
            "/api/provision",
            json={
                "profile_key": tb_key,
                "auto_backup": False,
                "role_preset": "router_late",
                "role": "ROUTER_LATE",
                "tx_power": 0,
                "rx_boosted_gain": True,
                "has_gps": True,
                "cadence": "battery_saver",
            },
        )
        assert prov_ovr.status_code == 200
        assert prov_ovr.json()["audit"]["failed"] == 0
        assert prov_ovr.json()["blueprint"]["profiles"][tb_key]["role"] == "ROUTER_LATE"

        # DELETE custom profiles
        d1 = c1.delete(f"/api/blueprint/profiles/{tb_key}")
        assert d1.status_code == 200 and tb_key not in d1.json()["blueprint"]["profiles"]
        d2 = c1.delete(f"/api/blueprint/profiles/{t1k_key}")
        assert d2.status_code == 200 and t1k_key not in d2.json()["blueprint"]["profiles"]

        # Refuse deleting last remaining profile
        remaining = list(d2.json()["blueprint"]["profiles"].keys())
        for rk in remaining[:-1]:
            assert c1.delete(f"/api/blueprint/profiles/{rk}").status_code == 200
        last_key = remaining[-1]
        assert c1.delete(f"/api/blueprint/profiles/{last_key}").status_code == 400

        # Restore default blueprint for tailored guest export check
        c1.post("/api/blueprint/reset-default")
        bp_owner = c1.get("/api/blueprint").json()["blueprint"]

        tailored = c1.get(
            "/api/secrets/export-guest?hardware_class=gps_handheld&role_preset=client&long_name=SC+TBeam&short_name=SCTB"
        )
        assert tailored.status_code == 200
        tjson = tailored.json()
        assert tjson["bundle_type"] == "guest_invite"
        assert tjson["backups"] == {}
        assert list(tjson["blueprint"]["profiles"].keys()) == ["guest_device"]
        assert tjson["blueprint"]["profiles"]["guest_device"]["long_name"] == "SC TBeam"
        assert tjson["blueprint"]["profiles"]["guest_device"]["short_name"] == "SCTB"
        for forbidden in ("lead_v4", "veh2_t114", "SCV4", "SCT1", "SCT2", "SCPK", "SCTK"):
            assert forbidden not in tailored.text
        assert tjson["blueprint"]["convoy_psk"] == bp_owner["convoy_psk"]

    # Import tailored guest JSON into fresh app and provision cleanly
    app2 = create_app(start_demo=True, data_dir=dst_dir)
    with TestClient(app2) as c2:
        imp = c2.post("/api/secrets/import", json=tjson)
        assert imp.status_code == 200
        assert list(imp.json()["blueprint"]["profiles"].keys()) == ["guest_device"]
        prov = c2.post("/api/provision", json={"profile_key": "guest_device", "auto_backup": False})
        assert prov.status_code == 200
        assert prov.json()["audit"]["failed"] == 0
