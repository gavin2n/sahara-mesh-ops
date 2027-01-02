"""End-to-end API tests running against Convoy 5-radio Demo Simulator."""
import asyncio
import json
import sqlite3
import tempfile
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.main import _TempDirFileResponse, create_app


def _isolated_tempdir(tmp_path: Path, monkeypatch) -> Path:
    temp_root = tmp_path / "tmp"
    temp_root.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(temp_root))
    return temp_root


def test_sqlite_export_snapshot_and_newest_positions(tmp_path: Path, monkeypatch):
    temp_root = _isolated_tempdir(tmp_path, monkeypatch)
    app = create_app(start_demo=False, data_dir=tmp_path / "data")
    with TestClient(app) as client:
        db = app.state.db
        db.log_packet({"portnum": "TEXT_MESSAGE_APP", "summary": "export me"})
        for i in range(5):
            db.log_position({"node_id": "!aaaa", "lat": 31.0 + i, "lon": -4.0})

        res = client.get("/api/exports/sqlite")
        assert res.status_code == 200
        assert 'filename="sahara_mesh_ops.db"' in res.headers["content-disposition"]
        out = tmp_path / "download.db"
        out.write_bytes(res.content)
        stats = db.get_stats()
        conn = sqlite3.connect(str(out))
        try:
            for table, count in stats.items():
                assert conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == count
        finally:
            conn.close()
        assert not list(temp_root.glob("sahara_export_*"))

        positions = client.get("/api/positions?limit=2").json()["positions"]
        assert [p["lat"] for p in positions] == [34.0, 35.0]


def test_sqlite_export_cleans_up_on_failure_and_disconnect(tmp_path: Path, monkeypatch):
    temp_root = _isolated_tempdir(tmp_path, monkeypatch)
    app = create_app(start_demo=False, data_dir=tmp_path / "data")

    def failing_export(dest: Path) -> None:
        dest.write_bytes(b"partial")
        raise sqlite3.OperationalError("disk full")

    with TestClient(app) as client:
        monkeypatch.setattr(app.state.db, "export_sqlite", failing_export)
        res = client.get("/api/exports/sqlite")
        assert res.status_code == 500
        assert not list(temp_root.glob("sahara_export_*"))

    temp_dir = Path(tempfile.mkdtemp(prefix="sahara_export_"))
    snapshot = temp_dir / "sahara_mesh_ops.db"
    snapshot.write_bytes(b"data")
    response = _TempDirFileResponse(temp_dir, path=str(snapshot))
    scope = {"type": "http", "method": "GET", "headers": [], "asgi": {"spec_version": "2.4"}}

    async def receive():
        return {"type": "http.disconnect"}

    async def send(_message):
        raise OSError("client went away")

    with pytest.raises(OSError):
        asyncio.run(response(scope, receive, send))
    assert not temp_dir.exists()


def test_invalid_region_or_psk_is_not_saved(tmp_path: Path):
    app = create_app(data_dir=tmp_path)
    target = tmp_path / "fleet_blueprint.json"
    with TestClient(app) as client:
        good = client.get("/api/blueprint").json()["blueprint"]
        before = target.read_bytes()
        for change in ({"region": "MARS_1"}, {"convoy_psk": "%%%"}, {"public_psk": "AAAAAAA="}):
            bad = {**good, **change}
            assert client.put("/api/blueprint", json=bad).status_code == 422
            assert client.post("/api/secrets/import", json=bad).status_code == 400
            assert target.read_bytes() == before
            assert client.get("/api/blueprint").status_code == 200

    target.write_text(json.dumps({**good, "region": "MARS_1"}), encoding="utf-8")
    with TestClient(create_app(data_dir=tmp_path)) as client:
        assert client.get("/api/blueprint").status_code == 200
        assert list(tmp_path.glob("fleet_blueprint.corrupt-*.json"))


def test_damaged_blueprint_blocks_writes_until_copy_is_removed(tmp_path: Path, monkeypatch):
    target = tmp_path / "fleet_blueprint.json"
    target.write_text('{"convoy_psk": "trunc', encoding="utf-8")
    app = create_app(data_dir=tmp_path)
    radio = app.state.radio
    written = []
    monkeypatch.setattr(radio, "provision", lambda **_k: written.append("provision") or {"ok": True, "audit": {}})
    monkeypatch.setattr(radio, "mode_switch", lambda **_k: written.append("mode") or {"ok": False, "results": []})
    provision = ("/api/provision", {"profile_key": "lead_base", "tx_power": 5})
    switch = ("/api/mode-switch", {"target": "local", "mode": "offgrid_secure"})
    with TestClient(app) as client:
        radio.transport = "serial"
        before = target.read_bytes()
        for url, body in (provision, switch):
            res = client.post(url, json=body)
            assert res.status_code == 409 and "corrupt-" in res.json()["detail"]
        assert written == [] and target.read_bytes() == before

        radio.transport = "demo"  # the simulator stays usable
        assert client.post(provision[0], json=provision[1]).status_code == 200

        radio.transport = "serial"
        for copy in tmp_path.glob("fleet_blueprint.corrupt-*.json"):
            copy.unlink()
        for url, body in (provision, switch):
            assert client.post(url, json=body).status_code == 200
        assert written == ["provision", "provision", "mode"]
        radio.transport = "disconnected"


def test_demo_and_real_data_stay_apart(tmp_path: Path):
    app = create_app(start_demo=True, data_dir=tmp_path)
    with TestClient(app) as client:
        app.state.db.log_packet({"portnum": "TEXT_MESSAGE_APP", "summary": "REAL-ONLY"})
        demo = client.get("/api/exports/packets-csv")
        assert 'filename="demo_sahara_packets.csv"' in demo.headers["content-disposition"]
        assert "VEH2 clear" in demo.text and "REAL-ONLY" not in demo.text

        client.post("/api/disconnect")
        real = client.get("/api/exports/packets-csv")
        assert 'filename="sahara_packets.csv"' in real.headers["content-disposition"]
        assert "REAL-ONLY" in real.text and "VEH2 clear" not in real.text
        assert client.get("/api/nodes").json()["nodes"] == []


def _ble_radio():
    from unittest.mock import MagicMock

    from meshtastic.protobuf import channel_pb2, localonly_pb2

    iface = MagicMock()
    node = iface.localNode
    node.iface = iface
    node.localConfig = localonly_pb2.LocalConfig()
    node.moduleConfig = localonly_pb2.LocalModuleConfig()
    node.channels = [channel_pb2.Channel(index=i) for i in range(8)]
    iface.myInfo.my_node_num = 0xAAAA0001
    iface.nodesByNum = {0xAAAA0001: {"user": {"id": "!aaaa0001", "publicKey": "cHVi"}}}
    iface.metadata = None
    iface.isConnected.is_set.return_value = True
    return iface


def test_bluetooth_provision_is_reported_unverified(tmp_path: Path, monkeypatch):
    monkeypatch.setattr("app.mesh_service.time.sleep", lambda _s: None)
    app = create_app(data_dir=tmp_path)
    with TestClient(app) as client:
        radio = app.state.radio
        radio.iface = _ble_radio()
        radio.transport = "ble"
        body = {"profile_key": "mobile_gps", "auto_backup": False}

        res = client.post("/api/provision", json=body)
        assert res.status_code == 200
        data = res.json()
        assert data["verified"] is False
        assert data["audit"]["ready"] is False and data["audit"]["passed"] == 0
        profile = data["blueprint"]["profiles"]["mobile_gps"]
        assert profile["bound_node_id"] == "!aaaa0001" and profile["last_verified_at"] == ""

        again = client.post("/api/audit", json={"profile_key": "mobile_gps"}).json()
        assert again["verified"] is False and again["passed"] == 0

        node = radio.iface.localNode
        node.writeConfig.side_effect = RuntimeError("link lost")
        assert client.post("/api/provision", json=body).status_code == 400

        node.writeConfig.side_effect = lambda *_a: radio._nak_events.append(
            {"ts": time.time() + 1, "error": "NOT_AUTHORIZED"}
        )
        refused = client.post("/api/provision", json=body)
        assert refused.status_code == 400 and "NOT_AUTHORIZED" in refused.json()["detail"]


def test_api_end_to_end_demo(tmp_path: Path):
    app = create_app(start_demo=True, data_dir=tmp_path)
    with TestClient(app) as client:
        st = client.get("/api/status")
        assert st.status_code == 200
        assert st.json()["connected"] is True
        assert st.json()["transport"] == "demo"

        nodes = client.get("/api/nodes").json()["nodes"]
        assert len(nodes) == 5

        # Provision & audit lead_base (generic default fleet)
        prov = client.post("/api/provision", json={"profile_key": "lead_base", "auto_backup": False})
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

        # Messaging & Traceroute & rangetest pull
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

        # Static index served cleanly with generic Convoy Mesh Ops branding
        idx = client.get("/")
        assert idx.status_code == 200
        assert "Convoy Mesh Ops" in idx.text


def test_v4_wifi_provision_and_tcp_lockout_guard(tmp_path: Path):
    from app.database import MeshDatabase
    from app.device_catalog import compose_node_profile
    from app.mesh_service import RadioManager
    from app.profiles import create_default_blueprint

    # 1. API round-trip on lead_base: save SSID/PSK, re-provision blank creds -> preserved
    app = create_app(start_demo=True, data_dir=tmp_path)
    with TestClient(app) as client:
        p1 = client.post(
            "/api/provision",
            json={
                "profile_key": "lead_base",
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
        assert body1["blueprint"]["profiles"]["lead_base"]["wifi_ssid"] == "SaharaCamp"

        p2 = client.post(
            "/api/provision",
            json={
                "profile_key": "lead_base",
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

    # 2. TCP lockout guard works on BOTH lead_base AND any Wi-Fi-capable board (e.g. lilygo_tbeam)
    db = MeshDatabase(db_path=tmp_path / "guard.db", logs_dir=tmp_path / "logs")
    try:
        bp = create_default_blueprint()
        bp.profiles["tb_wifi"] = compose_node_profile(
            key="tb_wifi",
            device_id="lilygo_tbeam",
            use_case="car_powered",
        )
        rm = RadioManager(db=db, blueprint_getter=lambda: bp)
        rm.transport = "tcp"
        with pytest.raises(ValueError, match="refusing to disable Wi-Fi"):
            rm.provision("lead_base", auto_backup=False, v4_wifi_enabled=False)
        with pytest.raises(ValueError, match="refusing to disable Wi-Fi"):
            rm.provision("tb_wifi", auto_backup=False, v4_wifi_enabled=False)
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
                "profile_key": "lead_base",
                "auto_backup": False,
                "v4_wifi_enabled": True,
                "v4_wifi_ssid": "ConvoyDebugNet",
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
        desired = build_desired_config(bp, "mobile_gps", mode="public_convoy")
        partial = build_desired_config(bp, "mobile_gps", mode="public_convoy")
        partial["device"]["role"] = "TAK"
        partial["bluetooth"]["mode"] = "RANDOM_PIN"
        clean = build_desired_config(bp, "mobile_gps", mode="public_convoy")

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
    from app.profiles import create_default_blueprint

    # 1. _summarize_atak_packet extracts byte length + callsign hint
    payload_bytes = b"\x00\x00H\r\x04DIR5 Group SCTK - test"
    s = _summarize_atak_packet("ATAK_PLUGIN_V2", {"payload": payload_bytes})
    assert "TAK V2" in s and f"({len(payload_bytes)} B)" in s and "SCTK" in s
    s_hex = _summarize_atak_packet("ATAK_PLUGIN_V2", {"payload": payload_bytes.hex()})
    assert s_hex == s

    # 2. API tests: bind-node, request-nodeinfo, convoy-exercise (demo mode)
    app = create_app(start_demo=True, data_dir=tmp_path)
    with TestClient(app) as client:
        b = client.post("/api/blueprint/bind-node", json={"profile_key": "mobile_gps", "node_id": "!11223344"})
        assert b.status_code == 200
        assert b.json()["blueprint"]["profiles"]["mobile_gps"]["bound_node_id"] == "!11223344"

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
        bp = create_default_blueprint()
        bp.profiles["lead_base"].bound_node_id = "!aaaa0001"
        bp.profiles["mobile_gps"].bound_node_id = "!bbbb0002"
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
                "user": {"longName": "Mobile GPS One", "shortName": "MOB1", "hwModel": "SEEED_WIO_TRACKER_L1"},
            },
        })
        updated = db.get_node("!bbbb0002")
        assert updated["long_name"] == "Mobile GPS One"
        assert updated["short_name"] == "MOB1"
        assert updated["role"] == "CLIENT"

        # Add a stranger public node to verify OTA mode_switch skips it
        db.upsert_node({"node_id": "!deadbeef", "long_name": "Stranger", "short_name": "PUB"})
        order = []
        mock_iface = MagicMock()
        mock_iface.myInfo.my_node_num = int("aaaa0001", 16)
        mock_iface.nodesByNum = {int("aaaa0001", 16): {"user": {"id": "!aaaa0001"}}}
        rm.iface = mock_iface
        rm.transport = "serial"
        confirmed = {"ok": True, "verified": True}
        monkeypatch.setattr(rm, "_switch_remote_mode", lambda _iface, dest, _bp, _mode: order.append(dest) or dict(confirmed))
        monkeypatch.setattr(rm, "_switch_local_mode", lambda _bp, _mode: order.append("^local") or dict(confirmed))
        res = rm.mode_switch(target="ota_fleet", mode="offgrid_secure", preset="MEDIUM_FAST")
        assert res["ok"] is True
        assert [r["node_id"] for r in res["results"]] == ["!bbbb0002", "^local"]
        assert "!deadbeef" not in [r["node_id"] for r in res["results"]]
        assert order == ["!bbbb0002", "^local"]
    finally:
        db.close()


def test_secrets_bundle_export_and_import(tmp_path: Path):
    from app.backups import save_backup

    src_dir = tmp_path / "src"
    dst_dir = tmp_path / "dst"

    app1 = create_app(start_demo=True, data_dir=src_dir)
    with TestClient(app1) as c1:
        bp1 = c1.post(
            "/api/blueprint/bind-node",
            json={"profile_key": "mobile_gps", "node_id": "!11223344", "public_key_sha256": "deadbeef12345678"},
        ).json()["blueprint"]
        save_backup(
            {"owner": "Convoy Test", "security": {"private_key": "TEST_PRIV==", "public_key": "TEST_PUB=="}},
            {"node_id": "!11223344", "short_name": "MOB1", "public_key": "TEST_PUB=="},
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
        assert "convoy_secrets_bundle.json" in dl.headers.get("content-disposition", "")

    app2 = create_app(start_demo=True, data_dir=dst_dir)
    with TestClient(app2) as c2:
        imp = c2.post("/api/secrets/import", json=bundle)
        assert imp.status_code == 200
        body = imp.json()
        assert body["ok"] is True
        assert body["backups_imported"] == 1
        assert body["blueprint"]["convoy_psk"] == bp1["convoy_psk"]
        assert body["blueprint"]["fixed_ble_pin"] == bp1["fixed_ble_pin"]
        assert body["blueprint"]["profiles"]["mobile_gps"]["bound_node_id"] == "!11223344"
        assert len(c2.get("/api/backups").json()["backups"]) == 1

        bad = c2.post(
            "/api/secrets/import",
            json={"blueprint": bp1, "backups": {"../evil.yaml": "x: 1"}},
        )
        assert bad.status_code == 400

        raw_imp = c2.post("/api/secrets/import", json=bp1)
        assert raw_imp.status_code == 200
        assert raw_imp.json()["backups_imported"] == 0
        assert raw_imp.json()["blueprint"]["convoy_psk"] == bp1["convoy_psk"]


def test_import_keeps_previous_blueprint_and_yaml(tmp_path: Path, monkeypatch):
    app = create_app(data_dir=tmp_path)
    live = tmp_path / "fleet_blueprint.json"

    def copies():
        return list(tmp_path.glob("fleet_blueprint.before-*.json"))

    with TestClient(app) as client:
        old = client.get("/api/blueprint").json()["blueprint"]
        same = client.post("/api/secrets/import", json=old)
        assert same.status_code == 200 and same.json()["previous_blueprint_file"] == "" and not copies()

        yaml_dir = tmp_path / "backups"
        yaml_dir.mkdir(exist_ok=True)
        (yaml_dir / "mine.yaml").write_text("x: 1\n", encoding="utf-8")
        new_psk = client.post("/api/blueprint/generate-psk").json()["convoy_psk"]
        for path in copies():
            path.unlink()

        res = client.post("/api/secrets/import", json={"blueprint": old, "backups": {"mine.yaml": "x: 2\n"}})
        assert res.status_code == 200
        kept = tmp_path / res.json()["previous_blueprint_file"]
        assert copies() == [kept]
        assert json.loads(kept.read_text(encoding="utf-8"))["convoy_psk"] == new_psk
        assert (yaml_dir / "mine.yaml").read_text(encoding="utf-8") == "x: 1\n"
        assert len(list(yaml_dir.glob("mine_import-*.yaml"))) == 1
        assert client.get("/api/status").json()["blueprint_warning"] == ""

        again = client.post("/api/secrets/import", json=json.loads(kept.read_text(encoding="utf-8")))
        assert again.json()["blueprint"]["convoy_psk"] == new_psk

        def failing_backup(*_a, **_k):
            raise OSError("disk full")

        monkeypatch.setattr("app.main.backup_blueprint", failing_backup)
        before = live.read_bytes()
        failed = client.post("/api/secrets/import", json={"blueprint": old, "backups": {"new.yaml": "y: 1\n"}})
        assert failed.status_code == 500
        assert live.read_bytes() == before
        assert client.get("/api/blueprint").json()["blueprint"]["convoy_psk"] == new_psk
        assert not (yaml_dir / "new.yaml").exists() and (yaml_dir / "mine.yaml").exists()


@pytest.mark.parametrize("admin_key", ["", "AgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgI="])
def test_guest_invite_note_matches_its_content(tmp_path: Path, admin_key):
    app = create_app(data_dir=tmp_path)
    with TestClient(app) as client:
        app.state.blueprint_holder["bp"].admin_public_key = admin_key
        guest = client.get("/api/secrets/export-guest").json()
        assert guest["admin_key_included"] is bool(admin_key)
        assert ("remote-admin PUBLIC key" in guest["note"]) is bool(admin_key)
        assert ("No admin key is included" in guest["note"]) is not bool(admin_key)


def test_guest_invite_export_strips_personal_nodes_and_imports(tmp_path: Path):
    from app.backups import save_backup

    src_dir = tmp_path / "src"
    dst_dir = tmp_path / "dst"

    app1 = create_app(start_demo=True, data_dir=src_dir)
    with TestClient(app1) as c1:
        bp1 = c1.get("/api/blueprint").json()["blueprint"]
        bp1["v4_wifi_enabled"] = True
        bp1["v4_wifi_ssid"] = "OwnerHotspot"
        bp1["v4_wifi_psk"] = "OwnerWifiSecret!"
        bp1["profiles"]["lead_base"]["wifi_ssid"] = "LeadProfileNet"
        bp1["profiles"]["lead_base"]["wifi_psk"] = "LeadProfileSecret!"
        bp1["profiles"]["mobile_gps"]["bound_node_id"] = "!11223344"
        bp1["profiles"]["mobile_gps"]["bound_public_key_sha256"] = "deadbeef12345678"
        saved = c1.put("/api/blueprint", json=bp1)
        assert saved.status_code == 200

        save_backup(
            {"owner": "Convoy Lead", "security": {"private_key": "OWNER_PRIV==", "public_key": "OWNER_PUB=="}},
            {"node_id": "!11223344", "short_name": "MOB1", "public_key": "OWNER_PUB=="},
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

        assert set(gbp["profiles"].keys()) == {"my_device"}
        serialized = exp.text
        for forbidden in (
            "lead_base",
            "mobile_gps",
            "battery_handheld",
            "standalone_beacon",
            "camp_solar",
            "BASE",
            "MOB1",
            "BAT1",
            "TRK1",
            "SOLR",
            "LeadProfileNet",
            "LeadProfileSecret!",
            "!11223344",
            "OwnerHotspot",
            "OwnerWifiSecret!",
            "OWNER_PRIV==",
        ):
            assert forbidden not in serialized

        dl = c1.get("/api/secrets/export-guest?download=true")
        assert dl.status_code == 200
        assert "convoy_guest_invite.json" in dl.headers.get("content-disposition", "")

        custom = c1.get("/api/secrets/export-guest?long_name=Desert+Fox&short_name=DFOX")
        assert custom.status_code == 200
        assert custom.json()["blueprint"]["profiles"]["my_device"]["long_name"] == "Desert Fox"
        assert custom.json()["blueprint"]["profiles"]["my_device"]["short_name"] == "DFOX"

    app2 = create_app(start_demo=True, data_dir=dst_dir)
    with TestClient(app2) as c2:
        imp = c2.post("/api/secrets/import", json=guest)
        assert imp.status_code == 200
        body = imp.json()
        assert body["ok"] is True
        assert body["backups_imported"] == 0
        assert set(body["blueprint"]["profiles"].keys()) == {"my_device"}
        assert body["blueprint"]["convoy_psk"] == bp1["convoy_psk"]
        assert body["blueprint"]["fixed_ble_pin"] == bp1["fixed_ble_pin"]

        # Guest can configure ANY device × use case on the single neutral my_device slot
        for dev_id, uc in (("lilygo_tbeam", "car_powered"), ("lilygo_t3s3", "phone_client")):
            prov = c2.post(
                "/api/provision",
                json={
                    "profile_key": "my_device",
                    "device_id": dev_id,
                    "use_case": uc,
                    "auto_backup": False,
                },
            )
            assert prov.status_code == 200
            assert prov.json()["audit"]["failed"] == 0


def test_generic_device_catalog_crud_tuning_starter_packs_and_tailored_guest(tmp_path: Path):
    src_dir = tmp_path / "src"
    dst_dir = tmp_path / "dst"

    app1 = create_app(start_demo=True, data_dir=src_dir)
    with TestClient(app1) as c1:
        cat = c1.get("/api/device-catalog")
        assert cat.status_code == 200
        cdata = cat.json()
        assert len(cdata["devices"]) == 22
        assert len(cdata["use_cases"]) == 5
        assert len(cdata["regions"]) == 13
        assert len(cdata["hardware_presets"]) == 5
        assert len(cdata["role_presets"]) == 5
        assert len(cdata["cadence_presets"]) == 3

        # Legacy hardware_class/role_preset create
        r_tb = c1.post(
            "/api/blueprint/profiles",
            json={
                "hardware_class": "gps_handheld",
                "role_preset": "client",
                "long_name": "TBeam Test",
                "short_name": "TBT1",
            },
        )
        assert r_tb.status_code == 200
        tb_key = r_tb.json()["profile_key"]
        assert c1.post("/api/provision", json={"profile_key": tb_key, "auto_backup": False}).json()["audit"]["failed"] == 0

        # 3-axis create: wio_tracker_l1_pro x battery_saving
        r_wio = c1.post(
            "/api/blueprint/profiles",
            json={
                "device_id": "wio_tracker_l1_pro",
                "use_case": "battery_saving",
                "long_name": "Wio Saver",
                "short_name": "WSVR",
            },
        )
        assert r_wio.status_code == 200
        wio_key = r_wio.json()["profile_key"]
        wio_prof = r_wio.json()["profile"]
        assert wio_prof["device_id"] == "wio_tracker_l1_pro"
        assert wio_prof["use_case"] == "battery_saving"
        assert wio_prof["role"] == "CLIENT_MUTE"
        assert wio_prof["rebroadcast_mode"] == "NONE"
        assert wio_prof["rx_boosted_gain"] is False
        assert wio_prof["led_heartbeat_disabled"] is True
        assert wio_prof["is_power_saving"] is False

        # PUT update with role + fixed_position + led_heartbeat_disabled
        upd = c1.put(
            f"/api/blueprint/profiles/{wio_key}",
            json={
                "role": "ROUTER_LATE",
                "fixed_position": True,
                "led_heartbeat_disabled": True,
                "tx_power": 0,
                "cadence": "solar_stationary",
            },
        )
        assert upd.status_code == 200
        uprof = upd.json()["profile"]
        assert uprof["role"] == "ROUTER_LATE"
        assert uprof["fixed_position"] is True
        assert uprof["led_heartbeat_disabled"] is True
        assert uprof["cadence"] == "solar_stationary"

        # Inline overrides on POST /api/provision persist callsign + power overrides in blueprint
        prov_ovr = c1.post(
            "/api/provision",
            json={
                "profile_key": tb_key,
                "auto_backup": False,
                "device_id": "lilygo_tbeam",
                "use_case": "solar",
                "override_long_name": "Ridge TBeam",
                "override_short_name": "RTBM",
                "is_power_saving": True,
                "led_heartbeat_disabled": True,
            },
        )
        assert prov_ovr.status_code == 200
        assert prov_ovr.json()["audit"]["failed"] == 0
        saved_tb = prov_ovr.json()["blueprint"]["profiles"][tb_key]
        assert saved_tb["long_name"] == "Ridge TBeam"
        assert saved_tb["short_name"] == "RTBM"
        assert saved_tb["is_power_saving"] is True
        assert saved_tb["led_heartbeat_disabled"] is True
        assert saved_tb["fixed_position"] is True

        # DELETE custom profiles and refuse deleting the last one
        assert c1.delete(f"/api/blueprint/profiles/{tb_key}").status_code == 200
        d_last = c1.delete(f"/api/blueprint/profiles/{wio_key}")
        assert d_last.status_code == 200
        remaining = list(d_last.json()["blueprint"]["profiles"].keys())
        for rk in remaining[:-1]:
            assert c1.delete(f"/api/blueprint/profiles/{rk}").status_code == 200
        assert c1.delete(f"/api/blueprint/profiles/{remaining[-1]}").status_code == 400

        # Starter pack switching preserves secrets & region
        c1.post("/api/blueprint/reset-default")
        orig = c1.get("/api/blueprint").json()["blueprint"]

        load_sahara = c1.post("/api/blueprint/load-starter/sahara?keep_secrets=true")
        assert load_sahara.status_code == 200
        sbp = load_sahara.json()["blueprint"]
        assert set(sbp["profiles"].keys()) == {"lead_v4", "veh2_t114", "veh3_t114", "nav_pocket", "scout_tag"}
        assert sbp["convoy_psk"] == orig["convoy_psk"]
        assert sbp["fixed_ble_pin"] == orig["fixed_ble_pin"]
        assert sbp["region"] == orig["region"]

        load_generic = c1.post("/api/blueprint/load-starter/generic?keep_secrets=true")
        assert load_generic.status_code == 200
        gbp = load_generic.json()["blueprint"]
        assert set(gbp["profiles"].keys()) == {"lead_base", "mobile_gps", "battery_handheld", "standalone_beacon", "camp_solar"}
        assert gbp["convoy_psk"] == orig["convoy_psk"]
        assert gbp["fixed_ble_pin"] == orig["fixed_ble_pin"]

        # Tailored guest export using 3-axis device_id + use_case
        tailored = c1.get(
            "/api/secrets/export-guest?device_id=wio_tracker_l1_pro&use_case=solar&long_name=Ridge+Wio&short_name=RWIO"
        )
        assert tailored.status_code == 200
        tjson = tailored.json()
        assert tjson["bundle_type"] == "guest_invite"
        assert tjson["backups"] == {}
        assert list(tjson["blueprint"]["profiles"].keys()) == ["guest_device"]
        gdev = tjson["blueprint"]["profiles"]["guest_device"]
        assert gdev["device_id"] == "wio_tracker_l1_pro"
        assert gdev["use_case"] == "solar"
        assert gdev["role"] == "ROUTER_LATE"
        assert gdev["fixed_position"] is True
        assert gdev["led_heartbeat_disabled"] is True
        assert gdev["long_name"] == "Ridge Wio"
        assert gdev["short_name"] == "RWIO"
        for forbidden in ("lead_base", "mobile_gps", "battery_handheld", "standalone_beacon", "camp_solar", "BASE", "MOB1", "BAT1", "TRK1", "SOLR"):
            assert forbidden not in tailored.text
        assert tjson["blueprint"]["convoy_psk"] == orig["convoy_psk"]

    # Import tailored guest JSON into fresh app and provision cleanly
    app2 = create_app(start_demo=True, data_dir=dst_dir)
    with TestClient(app2) as c2:
        imp = c2.post("/api/secrets/import", json=tjson)
        assert imp.status_code == 200
        assert list(imp.json()["blueprint"]["profiles"].keys()) == ["guest_device"]
        prov = c2.post("/api/provision", json={"profile_key": "guest_device", "auto_backup": False})
        assert prov.status_code == 200
        assert prov.json()["audit"]["failed"] == 0
