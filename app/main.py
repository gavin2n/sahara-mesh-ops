"""FastAPI backend + WebSocket hub + static UI server for Sahara Mesh Ops."""
from __future__ import annotations

import argparse
import asyncio
import json
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

import uvicorn
from fastapi import FastAPI, File, HTTPException, Query, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse, Response
from fastapi.staticfiles import StaticFiles

from .backups import diff_backups, list_backups, read_backup
from .database import MeshDatabase
from .mesh_service import RadioManager, list_serial_ports
from .models import (
    AuditRequest,
    BackupCreateRequest,
    BackupDiffRequest,
    ChannelUrlRequest,
    ConnectionRequest,
    FleetBlueprint,
    MessageSendRequest,
    ModeSwitchRequest,
    ProvisionRequest,
    RangeTestControlRequest,
    ResetRequest,
    RestoreRequest,
    StoreForwardRequest,
    TelemetryPollRequest,
    TracerouteRequest,
    V4PullRequest,
)
from .profiles import (
    create_default_blueprint,
    encode_channel_url,
    generate_ble_pin,
    generate_psk_b64,
    load_blueprint,
    save_blueprint,
)
from .tiles import get_tile, list_saved_tracks, list_tile_sources, save_and_parse_track

STATIC_DIR = Path(__file__).resolve().parent / "static"


class WebSocketHub:
    def __init__(self) -> None:
        self._clients: Set[WebSocket] = set()
        self._loop: Optional[asyncio.AbstractEventLoop] = None

    def bind_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    async def register(self, ws: WebSocket) -> None:
        await ws.accept()
        self._clients.add(ws)

    def unregister(self, ws: WebSocket) -> None:
        self._clients.discard(ws)

    def broadcast_threadsafe(self, payload: Dict[str, Any]) -> None:
        if not self._loop or not self._clients:
            return
        msg = json.dumps(payload, default=str)
        asyncio.run_coroutine_threadsafe(self._broadcast(msg), self._loop)

    async def _broadcast(self, msg: str) -> None:
        dead: List[WebSocket] = []
        for ws in list(self._clients):
            try:
                await ws.send_text(msg)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self._clients.discard(ws)


def create_app(start_demo: bool = False, data_dir: Optional[Path] = None) -> FastAPI:
    db_path = (data_dir / "sahara_mesh_ops.db") if data_dir else None
    logs_dir = (data_dir / "logs") if data_dir else None
    bp_path = (data_dir / "fleet_blueprint.json") if data_dir else None

    db = MeshDatabase(db_path=db_path, logs_dir=logs_dir)
    blueprint_holder: Dict[str, FleetBlueprint] = {"bp": load_blueprint(bp_path)}
    ws_hub = WebSocketHub()
    radio = RadioManager(
        db=db,
        blueprint_getter=lambda: blueprint_holder["bp"],
        event_cb=ws_hub.broadcast_threadsafe,
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        ws_hub.bind_loop(asyncio.get_running_loop())
        if start_demo:
            radio.connect("demo")
        yield
        radio.disconnect()
        db.close()

    app = FastAPI(title="Sahara Mesh Ops", version="1.0.0", lifespan=lifespan)
    app.state.db = db
    app.state.radio = radio
    app.state.blueprint_holder = blueprint_holder
    app.state.bp_path = bp_path

    # ---------------- Core Status & Connections ----------------

    @app.get("/api/status")
    def api_status() -> Dict[str, Any]:
        st = radio.status()
        st["blueprint_mode"] = blueprint_holder["bp"].mode
        st["region"] = blueprint_holder["bp"].region
        st["convoy_channel"] = blueprint_holder["bp"].convoy_channel_name
        return st

    @app.get("/api/ports")
    def api_ports() -> Dict[str, Any]:
        return {"ports": list_serial_ports()}

    @app.post("/api/connect")
    def api_connect(req: ConnectionRequest) -> Dict[str, Any]:
        try:
            return radio.connect(
                transport=req.transport,
                port=req.port,
                host=req.host,
                tcp_port=req.tcp_port,
                ble_address=req.ble_address,
            )
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.post("/api/disconnect")
    def api_disconnect() -> Dict[str, Any]:
        radio.disconnect()
        return radio.status()

    # ---------------- Fleet Telemetry / Data ----------------

    @app.get("/api/nodes")
    def api_nodes() -> Dict[str, Any]:
        return {"nodes": db.get_nodes()}

    @app.get("/api/packets")
    def api_packets(
        limit: int = Query(200, ge=1, le=2000),
        portnum: Optional[str] = None,
        channel: Optional[int] = None,
        node_id: Optional[str] = None,
        search: Optional[str] = None,
    ) -> Dict[str, Any]:
        return {"packets": db.get_packets(limit=limit, portnum=portnum, channel=channel, node_id=node_id, search=search)}

    @app.get("/api/positions")
    def api_positions(node_id: Optional[str] = None, limit: int = Query(2000, ge=1, le=10000)) -> Dict[str, Any]:
        return {"positions": db.get_positions(node_id=node_id, limit=limit)}

    @app.get("/api/telemetry")
    def api_telemetry(node_id: Optional[str] = None, limit: int = Query(300, ge=1, le=2000)) -> Dict[str, Any]:
        return {"telemetry": db.get_telemetry(node_id=node_id, limit=limit)}

    @app.get("/api/neighbors")
    def api_neighbors() -> Dict[str, Any]:
        return {"neighbors": db.get_latest_neighbors()}

    @app.get("/api/traceroutes")
    def api_traceroutes(limit: int = Query(50, ge=1, le=200)) -> Dict[str, Any]:
        return {"traceroutes": db.get_traceroutes(limit=limit)}

    @app.get("/api/range-points")
    def api_range_points(limit: int = Query(2000, ge=1, le=10000)) -> Dict[str, Any]:
        return {"range_points": db.get_range_points(limit=limit)}

    # ---------------- Blueprint & QR ----------------

    @app.get("/api/blueprint")
    def api_get_blueprint() -> Dict[str, Any]:
        bp = blueprint_holder["bp"]
        return {
            "blueprint": bp.model_dump(),
            "channel_url_public": encode_channel_url(bp, mode="public_convoy", include_public=True),
            "channel_url_secure": encode_channel_url(bp, mode="offgrid_secure", include_public=False),
        }

    @app.put("/api/blueprint")
    def api_save_blueprint(bp: FleetBlueprint) -> Dict[str, Any]:
        saved = save_blueprint(bp, bp_path)
        blueprint_holder["bp"] = saved
        return {
            "blueprint": saved.model_dump(),
            "channel_url_public": encode_channel_url(saved, mode="public_convoy", include_public=True),
            "channel_url_secure": encode_channel_url(saved, mode="offgrid_secure", include_public=False),
        }

    @app.post("/api/blueprint/generate-psk")
    def api_generate_psk() -> Dict[str, Any]:
        bp = blueprint_holder["bp"].model_copy(deep=True)
        bp.convoy_psk = generate_psk_b64()
        saved = save_blueprint(bp, bp_path)
        blueprint_holder["bp"] = saved
        return {
            "convoy_psk": saved.convoy_psk,
            "channel_url_public": encode_channel_url(saved, mode="public_convoy", include_public=True),
            "channel_url_secure": encode_channel_url(saved, mode="offgrid_secure", include_public=False),
        }

    @app.post("/api/blueprint/generate-pin")
    def api_generate_pin() -> Dict[str, Any]:
        bp = blueprint_holder["bp"].model_copy(deep=True)
        bp.fixed_ble_pin = generate_ble_pin()
        saved = save_blueprint(bp, bp_path)
        blueprint_holder["bp"] = saved
        return {"fixed_ble_pin": saved.fixed_ble_pin}

    @app.post("/api/blueprint/reset-default")
    def api_reset_blueprint() -> Dict[str, Any]:
        bp = create_default_blueprint()
        saved = save_blueprint(bp, bp_path)
        blueprint_holder["bp"] = saved
        return {"blueprint": saved.model_dump()}

    @app.post("/api/blueprint/grab-admin-key")
    def api_grab_admin_key() -> Dict[str, Any]:
        st = radio.status()
        pk = (st.get("local_node") or {}).get("public_key") or ""
        if not pk:
            raise HTTPException(status_code=400, detail="No connected radio public key available.")
        bp = blueprint_holder["bp"].model_copy(deep=True)
        bp.admin_public_key = pk
        saved = save_blueprint(bp, bp_path)
        blueprint_holder["bp"] = saved
        return {"admin_public_key": pk}

    @app.post("/api/channel-url")
    def api_channel_url(req: ChannelUrlRequest) -> Dict[str, Any]:
        url = encode_channel_url(blueprint_holder["bp"], mode=req.mode, include_public=req.include_public)
        return {"url": url}

    # ---------------- Provision / Audit / Reset / Mode Switch ----------------

    @app.post("/api/provision")
    def api_provision(req: ProvisionRequest) -> Dict[str, Any]:
        try:
            return radio.provision(
                profile_key=req.profile_key,
                mode=req.mode,
                override_long_name=req.override_long_name,
                override_short_name=req.override_short_name,
                auto_backup=req.auto_backup,
                favorite_node_ids=req.favorite_node_ids,
                set_admin_key=req.set_admin_key,
                apply_v4_gps_pins=req.apply_v4_gps_pins,
            )
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.post("/api/audit")
    def api_audit(req: AuditRequest) -> Dict[str, Any]:
        try:
            return radio.audit(profile_key=req.profile_key, mode=req.mode)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.get("/api/config/live")
    def api_live_config() -> Dict[str, Any]:
        try:
            return {"config": radio.export_current_config()}
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.post("/api/mode-switch")
    def api_mode_switch(req: ModeSwitchRequest) -> Dict[str, Any]:
        try:
            res = radio.mode_switch(
                target=req.target,
                mode=req.mode,
                preset=req.preset,
                use_aead=req.use_aead,
                node_ids=req.node_ids,
            )
            bp = blueprint_holder["bp"].model_copy(deep=True)
            bp.mode = req.mode
            if req.preset:
                if req.mode == "offgrid_secure":
                    bp.secure_preset = req.preset
                else:
                    bp.public_preset = req.preset
            if req.use_aead is not None:
                bp.use_aead = req.use_aead
            blueprint_holder["bp"] = save_blueprint(bp, bp_path)
            return res
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.post("/api/reset")
    def api_reset(req: ResetRequest) -> Dict[str, Any]:
        if req.confirm_phrase.strip().upper() != "RESET":
            raise HTTPException(status_code=400, detail="Confirmation phrase must be 'RESET'.")
        try:
            return radio.factory_reset(wipe_keys=req.wipe_keys)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    # ---------------- Backups Vault ----------------

    @app.get("/api/backups")
    def api_list_backups() -> Dict[str, Any]:
        return {"backups": list_backups()}

    @app.get("/api/backups/file/{filename}")
    def api_read_backup(filename: str) -> Dict[str, Any]:
        try:
            return read_backup(filename)
        except (ValueError, FileNotFoundError) as exc:
            raise HTTPException(status_code=404, detail=str(exc))

    @app.post("/api/backups/create")
    def api_create_backup(req: BackupCreateRequest) -> Dict[str, Any]:
        try:
            meta = radio.create_backup(label=req.label or "manual")
            return {"ok": True, "backup": meta}
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.post("/api/backups/diff")
    def api_diff_backups(req: BackupDiffRequest) -> Dict[str, Any]:
        try:
            return diff_backups(req.file_a, req.file_b)
        except (ValueError, FileNotFoundError) as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.post("/api/backups/restore")
    def api_restore_backup(req: RestoreRequest) -> Dict[str, Any]:
        try:
            return radio.restore_backup(
                filename=req.filename,
                mode=req.mode,
                confirm_key_overwrite=req.confirm_key_overwrite,
            )
        except (ValueError, FileNotFoundError) as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    # ---------------- Messaging & Active Field Tools ----------------

    @app.post("/api/messages/send")
    def api_send_message(req: MessageSendRequest) -> Dict[str, Any]:
        try:
            pkt = radio.send_text(req.text, channel=req.channel, destination=req.destination, want_ack=req.want_ack)
            return {"ok": True, "packet": pkt}
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.post("/api/tools/traceroute")
    def api_traceroute(req: TracerouteRequest) -> Dict[str, Any]:
        try:
            return {"ok": True, "traceroute": radio.send_traceroute(req.destination, hop_limit=req.hop_limit)}
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.post("/api/tools/telemetry-poll")
    def api_telemetry_poll(req: TelemetryPollRequest) -> Dict[str, Any]:
        try:
            return radio.request_telemetry(destination=req.destination, telemetry_type=req.telemetry_type)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.post("/api/tools/range-test")
    def api_range_test(req: RangeTestControlRequest) -> Dict[str, Any]:
        try:
            return radio.control_range_test(
                enabled=req.enabled,
                save=req.save,
                sender_interval=req.sender_interval,
                clear_on_reboot=req.clear_on_reboot,
            )
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.post("/api/tools/store-forward")
    def api_store_forward(req: StoreForwardRequest) -> Dict[str, Any]:
        try:
            return radio.request_store_forward(server_node_id=req.server_node_id, window_mins=req.window_mins)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.post("/api/tools/pull-v4-csv")
    def api_pull_v4_csv(req: V4PullRequest) -> Dict[str, Any]:
        try:
            return radio.pull_v4_rangetest_csv(host=req.host, scheme=req.scheme, timeout_secs=req.timeout_secs)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"Failed to pull V4 rangetest.csv: {exc}")

    # ---------------- Exports ----------------

    @app.get("/api/exports/{kind}")
    def api_export(kind: str) -> Response:
        if kind == "packets-csv":
            return PlainTextResponse(
                db.export_packets_csv(),
                media_type="text/csv",
                headers={"Content-Disposition": 'attachment; filename="sahara_packets.csv"'},
            )
        if kind == "packets-jsonl":
            return PlainTextResponse(
                db.export_packets_jsonl(),
                media_type="application/x-ndjson",
                headers={"Content-Disposition": 'attachment; filename="sahara_packets.jsonl"'},
            )
        if kind == "telemetry-csv":
            return PlainTextResponse(
                db.export_telemetry_csv(),
                media_type="text/csv",
                headers={"Content-Disposition": 'attachment; filename="sahara_telemetry.csv"'},
            )
        if kind == "rangetest-csv":
            return PlainTextResponse(
                db.export_rangetest_csv(),
                media_type="text/csv",
                headers={"Content-Disposition": 'attachment; filename="rangetest.csv"'},
            )
        if kind == "gpx":
            return Response(
                content=db.export_gpx(),
                media_type="application/gpx+xml",
                headers={"Content-Disposition": 'attachment; filename="sahara_convoy.gpx"'},
            )
        if kind == "kml":
            return Response(
                content=db.export_kml(),
                media_type="application/vnd.google-earth.kml+xml",
                headers={"Content-Disposition": 'attachment; filename="sahara_convoy.kml"'},
            )
        if kind == "sqlite":
            return FileResponse(
                path=str(db.db_path),
                filename="sahara_mesh_ops.db",
                media_type="application/octet-stream",
            )
        raise HTTPException(status_code=404, detail=f"Unknown export kind: {kind}")

    # ---------------- Offline Tiles & GPX/KML Tracks ----------------

    @app.get("/api/tiles/sources")
    def api_tile_sources() -> Dict[str, Any]:
        return {"sources": list_tile_sources()}

    @app.get("/api/tiles/{source}/{z}/{x}/{y}")
    def api_tile(source: str, z: int, x: int, y: int) -> Response:
        res = get_tile(source, z, x, y)
        if not res:
            raise HTTPException(status_code=404, detail="Tile not found")
        data, mime = res
        return Response(content=data, media_type=mime)

    @app.get("/api/tracks")
    def api_list_tracks() -> Dict[str, Any]:
        return {"tracks": list_saved_tracks()}

    @app.post("/api/tracks/upload")
    async def api_upload_track(file: UploadFile = File(...)) -> Dict[str, Any]:
        raw = await file.read()
        if not raw:
            raise HTTPException(status_code=400, detail="Empty track file.")
        try:
            parsed = save_and_parse_track(file.filename or "route.gpx", raw)
            return {"ok": True, **parsed}
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"Failed to parse track: {exc}")

    # ---------------- WebSocket Live Stream ----------------

    @app.websocket("/ws")
    async def ws_endpoint(ws: WebSocket) -> None:
        await ws_hub.register(ws)
        try:
            await ws.send_text(json.dumps({"type": "hello", "status": radio.status()}, default=str))
            while True:
                await ws.receive_text()
        except WebSocketDisconnect:
            ws_hub.unregister(ws)
        except Exception:
            ws_hub.unregister(ws)

    # ---------------- Static Frontend ----------------

    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.get("/favicon.ico")
    def favicon() -> Response:
        return Response(status_code=204)

    @app.get("/", response_class=HTMLResponse)
    def root_index() -> Response:
        index_path = STATIC_DIR / "index.html"
        return FileResponse(str(index_path), media_type="text/html")

    return app


app = create_app(start_demo=False)


def main() -> None:
    parser = argparse.ArgumentParser(description="Sahara Mesh Ops — Offline Meshtastic 2.8 Fleet Manager")
    parser.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8765, help="Bind port (default: 8765)")
    parser.add_argument("--demo", action="store_true", help="Auto-start 5-radio Moroccan Sahara simulator")
    args = parser.parse_args()

    application = create_app(start_demo=args.demo)
    uvicorn.run(application, host=args.host, port=args.port, log_level="info")


if __name__ == "__main__":
    main()
