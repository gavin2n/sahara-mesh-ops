"""FastAPI backend + WebSocket hub + static UI server for Sahara Mesh Ops."""
from __future__ import annotations

import argparse
import asyncio
import functools
import hashlib
import json
import shutil
import sqlite3
import tempfile
import xml.etree.ElementTree as ET
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

import uvicorn
from fastapi import FastAPI, File, HTTPException, Query, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse, Response
from fastapi.staticfiles import StaticFiles

import re

from .backups import DEFAULT_BACKUPS_DIR, diff_backups, list_backups, read_backup, sha256_short
from .database import MeshDatabase, utc_now_iso
from .mesh_service import ConnectCancelled, OperationCancelled, RadioBusy, RadioManager, list_serial_ports
from .simulator import DEMO_NODES_META
from .models import (
    AuditRequest,
    BackupCreateRequest,
    BackupDiffRequest,
    BindNodeRequest,
    ChannelUrlRequest,
    ConnectionRequest,
    ConvoyExerciseRequest,
    FleetBlueprint,
    MessageSendRequest,
    ModeSwitchRequest,
    NodeInfoRequest,
    NodeProfile,
    ProfileCreateRequest,
    ProfileUpdateRequest,
    ProvisionRequest,
    RangeTestControlRequest,
    ResetRequest,
    RestoreRequest,
    StoreForwardRequest,
    TelemetryPollRequest,
    TracerouteRequest,
    V4PullRequest,
)
from .device_catalog import (
    CADENCE_PRESETS,
    DEVICE_CATALOG,
    HARDWARE_PRESETS,
    REGION_DEFAULTS,
    ROLE_PRESETS,
    USE_CASE_PRESETS,
    compose_node_profile,
    detect_hardware_class,
    device_supports_wifi,
    slugify_profile_key,
)
from .profiles import (
    apply_profile_tuning,
    backup_blueprint,
    blueprint_recovery_notice,
    create_default_blueprint,
    default_profiles,
    encode_channel_url,
    generate_ble_pin,
    generate_psk_b64,
    load_blueprint,
    sahara_starter_profiles,
    save_blueprint,
)
from .tiles import (
    DEFAULT_ROUTES_DIR,
    DEFAULT_TILES_DIR,
    DEFAULT_TRACKS_DIR,
    MAX_TRACK_BYTES,
    ensure_starter_mbtiles,
    get_tile,
    get_track_geojson,
    list_tile_sources,
    list_track_catalog,
    resolve_track_path,
    save_and_parse_track,
)
from .tile_downloader import (
    TileDownloadManager,
    estimate_tile_plan,
    extract_points_from_gpx,
    fetch_and_cache_opentopo,
    plan_corridor_tiles,
)
from pydantic import BaseModel, Field

import threading
import webbrowser

from .paths import BUNDLE_ROOT, atomic_write_text, is_frozen
from .security import LocalAccessMiddleware, is_ip_literal

REPO_ROOT = BUNDLE_ROOT
STATIC_DIR = BUNDLE_ROOT / "app" / "static"
DOCS_DIR = BUNDLE_ROOT / "docs"

DOC_META = [
    ("README", "Field Manual Index", "Generic off-grid convoy cheat sheet, starter fleet & top Meshtastic 2.8 gotchas"),
    ("USE_CASE_PRESETS", "Use-Case Presets & Justifications", "Optimised settings & engineering rationale for Car, Solar, Battery Saving, Phone Client & Standalone Tracker"),
    ("DEVICE_SETTINGS", "Hardware Catalog & Settings Matrix", "Specs, capabilities, pin quirks & advisories for all supported boards + Sahara starter pack"),
    ("JOINING_THE_CONVOY", "Joining the Convoy (Setup Guide)", "Step-by-step firmware 2.8.4 flashing, Group Invite JSON import, Auto-Configure & ATAK pairing"),
    ("ANDROID_ATAK_SETUP", "Android + ATAK + Offline Topo", "Full Android walkthrough: Meshtastic 2.8, Local TAK Server, OpenTopoMap MBTiles & GPX routes"),
    ("RADIO_ARCHITECTURE", "Radio Architecture & Regions", "Regional frequency slots, ERP & duty-cycle caps, Private Ch 0, Mode A/B & security"),
    ("ATAK_AND_OFFLINE_MAPS", "ATAK 2.8, Routes & Topo Maps", "Local TAK Server, bundled Morocco 2027 GPXs & Offline OpenTopoMap"),
]


class TilePlanRequest(BaseModel):
    route_ids: List[str] = Field(default_factory=lambda: ["Morocco_2027_OSM_Hybrid_v3.gpx"])
    minzoom: int = Field(default=10, ge=5, le=13)
    maxzoom: int = Field(default=11, ge=5, le=13)
    pad: int = Field(default=0, ge=0, le=1)


def _radio_error(exc: Exception) -> HTTPException:
    conflict = isinstance(exc, (RadioBusy, ConnectCancelled, OperationCancelled))
    return HTTPException(status_code=409 if conflict else 400, detail=str(exc))


class _TempDirFileResponse(FileResponse):
    """FileResponse that removes its temp directory even if the download is aborted."""

    def __init__(self, temp_dir: Path, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.temp_dir = temp_dir

    async def __call__(self, scope, receive, send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            shutil.rmtree(self.temp_dir, ignore_errors=True)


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


def create_app(
    start_demo: bool = False,
    data_dir: Optional[Path] = None,
    allowed_hosts: Sequence[str] = (),
) -> FastAPI:
    data_dir = Path(data_dir) if data_dir else None
    tracks_dir = (data_dir / "tracks") if data_dir else DEFAULT_TRACKS_DIR
    synced_routes_dir = (data_dir / "routes") if data_dir else None
    db_path =(data_dir / "sahara_mesh_ops.db") if data_dir else None
    logs_dir = (data_dir / "logs") if data_dir else None
    bp_path = (data_dir / "fleet_blueprint.json") if data_dir else None
    backups_dir = (data_dir / "backups") if data_dir else None

    db = MeshDatabase(db_path=db_path, logs_dir=logs_dir)
    blueprint_holder: Dict[str, FleetBlueprint] = {"bp": load_blueprint(bp_path)}
    ws_hub = WebSocketHub()
    radio = RadioManager(
        db=db,
        blueprint_getter=lambda: blueprint_holder["bp"],
        event_cb=ws_hub.broadcast_threadsafe,
        backups_dir=backups_dir,
    )
    # Earlier versions stored demo data in the real database
    db.move_demo_rows(radio.demo_db_path, {m["node_id"]: m["firmware"] for m in DEMO_NODES_META})

    tiles_dir = (data_dir / "tiles") if data_dir else DEFAULT_TILES_DIR
    active_opentopo_path = ensure_starter_mbtiles(tiles_dir=tiles_dir) or (tiles_dir / "morocco_opentopo.mbtiles")
    tile_dl = TileDownloadManager(active_opentopo_path)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        ws_hub.bind_loop(asyncio.get_running_loop())
        ensure_starter_mbtiles(tiles_dir=tiles_dir)
        if start_demo:
            await run_in_threadpool(radio.connect, "demo")
        yield
        tile_dl.cancel()
        await run_in_threadpool(radio.close)
        db.close()

    app = FastAPI(title="Convoy Mesh Ops", version="1.2.0", lifespan=lifespan)

    @app.middleware("http")
    async def _no_cache_static(request, call_next):
        response = await call_next(request)
        path = request.url.path
        if path == "/" or path.startswith("/static/"):
            response.headers["Cache-Control"] = "no-cache"
        return response

    # Added last so that it is the outermost middleware and runs first
    app.add_middleware(LocalAccessMiddleware, allowed_hosts=tuple(allowed_hosts))

    app.state.db = db
    app.state.radio = radio
    app.state.blueprint_holder = blueprint_holder
    app.state.bp_path = bp_path
    app.state.tile_dl = tile_dl
    app.state.tiles_dir = tiles_dir

    def _holding(name: str):
        """Hold the radio for a whole request, including any blueprint writes it makes."""

        def decorate(func):
            @functools.wraps(func)
            def wrapper(*args: Any, **kwargs: Any) -> Any:
                try:
                    with radio.operation(name):
                        return func(*args, **kwargs)
                except (RadioBusy, OperationCancelled) as exc:
                    raise _radio_error(exc)

            return wrapper

        return decorate

    # ---------------- Core Status & Connections ----------------

    @app.get("/api/status")
    def api_status() -> Dict[str, Any]:
        st = radio.status()
        st["blueprint_mode"] = blueprint_holder["bp"].mode
        st["region"] = blueprint_holder["bp"].region
        st["convoy_channel"] = blueprint_holder["bp"].convoy_channel_name
        st["blueprint_warning"] = blueprint_recovery_notice(bp_path)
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
            raise _radio_error(exc)

    @app.post("/api/disconnect")
    def api_disconnect() -> Dict[str, Any]:
        radio.disconnect()
        return radio.status()

    # ---------------- Fleet Telemetry / Data ----------------

    @app.get("/api/nodes")
    def api_nodes() -> Dict[str, Any]:
        return {"nodes": radio.active_db.get_nodes()}

    @app.get("/api/packets")
    def api_packets(
        limit: int = Query(200, ge=1, le=2000),
        portnum: Optional[str] = None,
        channel: Optional[int] = None,
        node_id: Optional[str] = None,
        search: Optional[str] = None,
    ) -> Dict[str, Any]:
        return {"packets": radio.active_db.get_packets(limit=limit, portnum=portnum, channel=channel, node_id=node_id, search=search)}

    @app.get("/api/positions")
    def api_positions(node_id: Optional[str] = None, limit: int = Query(2000, ge=1, le=10000)) -> Dict[str, Any]:
        return {"positions": radio.active_db.get_positions(node_id=node_id, limit=limit)}

    @app.get("/api/telemetry")
    def api_telemetry(node_id: Optional[str] = None, limit: int = Query(300, ge=1, le=2000)) -> Dict[str, Any]:
        return {"telemetry": radio.active_db.get_telemetry(node_id=node_id, limit=limit)}

    @app.get("/api/neighbors")
    def api_neighbors() -> Dict[str, Any]:
        return {"neighbors": radio.active_db.get_latest_neighbors()}

    @app.get("/api/traceroutes")
    def api_traceroutes(limit: int = Query(50, ge=1, le=200)) -> Dict[str, Any]:
        return {"traceroutes": radio.active_db.get_traceroutes(limit=limit)}

    @app.get("/api/range-points")
    def api_range_points(limit: int = Query(2000, ge=1, le=10000)) -> Dict[str, Any]:
        return {"range_points": radio.active_db.get_range_points(limit=limit)}

    # ---------------- Blueprint & QR ----------------

    @app.get("/api/blueprint")
    def api_get_blueprint() -> Dict[str, Any]:
        bp = blueprint_holder["bp"]
        return {
            "blueprint": bp.model_dump(),
            "channel_url_public": encode_channel_url(bp, mode="public_convoy", include_public=True),
            "channel_url_secure": encode_channel_url(bp, mode="offgrid_secure", include_public=False),
        }

    blueprint_commit_lock = threading.Lock()

    def _commit_blueprint(
        bp: FleetBlueprint, force_backup: bool = False
    ) -> Tuple[FleetBlueprint, Dict[str, str], str]:
        """Encode the channel URLs first, so that nothing unencodable is ever saved.

        The current blueprint is copied aside first when the fleet key changes (or, with ``force_backup``,
        on any change). Returns (saved, urls, backup filename or '').
        """
        if not bp.convoy_psk:
            bp.convoy_psk = generate_psk_b64()
        try:
            urls = {
                "channel_url_public": encode_channel_url(bp, mode="public_convoy", include_public=True),
                "channel_url_secure": encode_channel_url(bp, mode="offgrid_secure", include_public=False),
            }
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=f"Invalid channel settings, nothing was saved: {exc}")
        with blueprint_commit_lock:
            current = blueprint_holder["bp"]
            previous = ""
            if bp.convoy_psk != current.convoy_psk or (force_backup and bp.model_dump() != current.model_dump()):
                try:
                    previous = backup_blueprint(current, bp_path).name
                except OSError as exc:
                    raise HTTPException(
                        status_code=500, detail=f"Could not back up the current blueprint, nothing was saved: {exc}"
                    )
            saved = save_blueprint(bp, bp_path)
            blueprint_holder["bp"] = saved
        return saved, urls, previous

    @app.put("/api/blueprint")
    def api_save_blueprint(bp: FleetBlueprint) -> Dict[str, Any]:
        saved, urls, _ = _commit_blueprint(bp)
        return {"blueprint": saved.model_dump(), **urls}

    @app.post("/api/blueprint/generate-psk")
    def api_generate_psk() -> Dict[str, Any]:
        bp = blueprint_holder["bp"].model_copy(deep=True)
        bp.convoy_psk = generate_psk_b64()
        saved, urls, _ = _commit_blueprint(bp)
        return {"convoy_psk": saved.convoy_psk, **urls}

    @app.post("/api/blueprint/generate-pin")
    def api_generate_pin() -> Dict[str, Any]:
        bp = blueprint_holder["bp"].model_copy(deep=True)
        bp.fixed_ble_pin = generate_ble_pin()
        saved = save_blueprint(bp, bp_path)
        blueprint_holder["bp"] = saved
        return {"fixed_ble_pin": saved.fixed_ble_pin}

    @app.post("/api/blueprint/reset-default")
    def api_reset_blueprint() -> Dict[str, Any]:
        bp = create_default_blueprint(pack="generic", region=blueprint_holder["bp"].region)
        saved, urls, _ = _commit_blueprint(bp)
        return {"blueprint": saved.model_dump(), **urls}

    @app.post("/api/blueprint/load-starter/{pack}")
    def api_load_starter(pack: str, keep_secrets: bool = Query(True)) -> Dict[str, Any]:
        clean = pack.strip().lower()
        if clean not in ("generic", "sahara"):
            raise HTTPException(status_code=400, detail=f"Unknown starter pack: {pack!r} (expected 'generic' or 'sahara').")
        cur = blueprint_holder["bp"]
        if keep_secrets:
            bp = cur.model_copy(deep=True)
            bp.profiles = sahara_starter_profiles(bp.region) if clean == "sahara" else default_profiles(bp.region)
        else:
            bp = create_default_blueprint(pack=clean, region=cur.region)
        saved, urls, _ = _commit_blueprint(bp)
        return {"ok": True, "pack": clean, "blueprint": saved.model_dump(), **urls}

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

    def _clear_status(prof: NodeProfile) -> None:
        prof.last_verified_at = ""
        prof.last_audit_ready = None

    def _bind_profile(bp: FleetBlueprint, profile_key: str, node_id: str, key_hash: str) -> None:
        """Bind one node to exactly one profile."""
        prof = bp.profiles[profile_key]
        if prof.bound_node_id.lower() != node_id.lower():
            _clear_status(prof)
        prof.bound_node_id = node_id
        prof.bound_public_key_sha256 = key_hash
        if not node_id:
            return
        for key, other in bp.profiles.items():
            if key != profile_key and other.bound_node_id.lower() == node_id.lower():
                other.bound_node_id = ""
                other.bound_public_key_sha256 = ""
                _clear_status(other)

    def _connected_node() -> Tuple[str, str]:
        local = (radio.status().get("local_node") or {})
        return local.get("node_id") or "", sha256_short(local.get("public_key") or "")

    def _record_status(prof: NodeProfile, audit: Dict[str, Any]) -> None:
        if audit.get("verified", True):
            prof.last_verified_at = utc_now_iso()
        prof.last_audit_ready = bool(audit.get("ready"))

    def _record_audit(profile_key: str, audit: Dict[str, Any]) -> None:
        """Record the result, but never create or move a binding."""
        if radio.transport == "demo" or profile_key not in blueprint_holder["bp"].profiles:
            return
        nid, _ = _connected_node()
        bp = blueprint_holder["bp"].model_copy(deep=True)
        prof = bp.profiles[profile_key]
        if not nid or prof.bound_node_id.lower() != nid.lower():
            return
        _record_status(prof, audit)
        blueprint_holder["bp"] = save_blueprint(bp, bp_path)

    @app.post("/api/blueprint/bind-node")
    def api_bind_node(req: BindNodeRequest) -> Dict[str, Any]:
        bp = blueprint_holder["bp"].model_copy(deep=True)
        if req.profile_key not in bp.profiles:
            raise HTTPException(status_code=404, detail=f"Unknown profile: {req.profile_key}")
        prof = bp.profiles[req.profile_key]
        node_id = req.node_id.strip()
        key_hash = req.public_key_sha256.strip()
        if node_id and not key_hash:
            local_id, local_hash = _connected_node()
            if local_id.lower() == node_id.lower():
                key_hash = local_hash
            elif prof.bound_node_id.lower() == node_id.lower():
                key_hash = prof.bound_public_key_sha256
        _bind_profile(bp, req.profile_key, node_id, key_hash if node_id else "")
        saved = save_blueprint(bp, bp_path)
        blueprint_holder["bp"] = saved
        return {"ok": True, "blueprint": saved.model_dump()}

    @app.post("/api/channel-url")
    def api_channel_url(req: ChannelUrlRequest) -> Dict[str, Any]:
        url = encode_channel_url(blueprint_holder["bp"], mode=req.mode, include_public=req.include_public)
        return {"url": url}

    # ---------------- Device Catalog & Generic Profile CRUD ----------------

    _SAFE_PROFILE_KEY_RE = re.compile(r"^[a-z0-9_-]{2,32}$")

    @app.get("/api/device-catalog")
    def api_device_catalog() -> Dict[str, Any]:
        local = (radio.status().get("local_node") or {})
        return {
            "devices": DEVICE_CATALOG,
            "use_cases": USE_CASE_PRESETS,
            "regions": REGION_DEFAULTS,
            "hardware_presets": HARDWARE_PRESETS,
            "role_presets": ROLE_PRESETS,
            "cadence_presets": CADENCE_PRESETS,
            "detected": detect_hardware_class(local.get("hw_model") or ""),
        }

    @app.post("/api/blueprint/profiles")
    def api_create_profile(req: ProfileCreateRequest) -> Dict[str, Any]:
        if req.device_id is not None and req.device_id not in DEVICE_CATALOG:
            raise HTTPException(status_code=400, detail=f"Unknown device_id: {req.device_id}")
        if req.use_case is not None and req.use_case not in USE_CASE_PRESETS:
            raise HTTPException(status_code=400, detail=f"Unknown use_case: {req.use_case}")
        if req.hardware_class not in HARDWARE_PRESETS:
            raise HTTPException(status_code=400, detail=f"Unknown hardware_class: {req.hardware_class}")
        if req.role_preset is not None and req.role_preset not in ROLE_PRESETS:
            raise HTTPException(status_code=400, detail=f"Unknown role_preset: {req.role_preset}")
        bp = blueprint_holder["bp"].model_copy(deep=True)
        if req.key and req.key.strip():
            key = req.key.strip().lower()
            if not _SAFE_PROFILE_KEY_RE.match(key):
                raise HTTPException(status_code=400, detail="Profile key must match ^[a-z0-9_-]{2,32}$.")
            if key in bp.profiles:
                raise HTTPException(status_code=400, detail=f"Profile key already exists: {key}")
        else:
            seed = req.short_name or req.long_name or req.device_id or req.hardware_class
            key = slugify_profile_key(seed, bp.profiles.keys())

        prof = compose_node_profile(
            key=key,
            hardware_class=req.hardware_class,
            role_preset=req.role_preset,
            role=req.role,
            device_id=req.device_id,
            use_case=req.use_case,
            region=bp.region,
            long_name=req.long_name or "",
            short_name=req.short_name or "",
            label=req.label or "",
            tx_power=req.tx_power,
            rx_boosted_gain=req.rx_boosted_gain,
            has_gps=req.has_gps,
            fixed_position=req.fixed_position,
            gps_attempt_time=req.gps_attempt_time,
            cadence=req.cadence,
            rebroadcast_mode=req.rebroadcast_mode,
            store_forward_server=req.store_forward_server,
            is_power_saving=req.is_power_saving,
            on_battery_shutdown_after_secs=req.on_battery_shutdown_after_secs,
            screen_on_secs=req.screen_on_secs,
            led_heartbeat_disabled=req.led_heartbeat_disabled,
            node_info_broadcast_secs=req.node_info_broadcast_secs,
        )
        coords = req.coordinate_update()
        if coords is not None:
            prof.fixed_latitude, prof.fixed_longitude, prof.fixed_altitude = coords
        bp.profiles[key] = prof
        saved = save_blueprint(bp, bp_path)
        blueprint_holder["bp"] = saved
        return {"ok": True, "profile_key": key, "profile": prof.model_dump(), "blueprint": saved.model_dump()}

    @app.put("/api/blueprint/profiles/{profile_key}")
    def api_update_profile(profile_key: str, req: ProfileUpdateRequest) -> Dict[str, Any]:
        bp = blueprint_holder["bp"].model_copy(deep=True)
        if profile_key not in bp.profiles:
            raise HTTPException(status_code=404, detail=f"Unknown profile: {profile_key}")
        if req.device_id is not None and req.device_id not in DEVICE_CATALOG:
            raise HTTPException(status_code=400, detail=f"Unknown device_id: {req.device_id}")
        if req.use_case is not None and req.use_case not in USE_CASE_PRESETS:
            raise HTTPException(status_code=400, detail=f"Unknown use_case: {req.use_case}")
        if req.hardware_class is not None and req.hardware_class not in HARDWARE_PRESETS:
            raise HTTPException(status_code=400, detail=f"Unknown hardware_class: {req.hardware_class}")
        if req.role_preset is not None and req.role_preset not in ROLE_PRESETS:
            raise HTTPException(status_code=400, detail=f"Unknown role_preset: {req.role_preset}")
        updated = apply_profile_tuning(
            bp.profiles[profile_key],
            label=req.label,
            device_id=req.device_id,
            use_case=req.use_case,
            hardware_class=req.hardware_class,
            role_preset=req.role_preset,
            role=req.role,
            region=bp.region,
            long_name=req.long_name,
            short_name=req.short_name,
            rebroadcast_mode=req.rebroadcast_mode,
            tx_power=req.tx_power,
            rx_boosted_gain=req.rx_boosted_gain,
            has_gps=req.has_gps,
            fixed_position=req.fixed_position,
            gps_attempt_time=req.gps_attempt_time,
            cadence=req.cadence,
            store_forward_server=req.store_forward_server,
            is_power_saving=req.is_power_saving,
            on_battery_shutdown_after_secs=req.on_battery_shutdown_after_secs,
            screen_on_secs=req.screen_on_secs,
            led_heartbeat_disabled=req.led_heartbeat_disabled,
            node_info_broadcast_secs=req.node_info_broadcast_secs,
            fixed_coordinates=req.coordinate_update(),
        )
        bp.profiles[profile_key] = updated
        saved = save_blueprint(bp, bp_path)
        blueprint_holder["bp"] = saved
        return {"ok": True, "profile_key": profile_key, "profile": updated.model_dump(), "blueprint": saved.model_dump()}

    @app.delete("/api/blueprint/profiles/{profile_key}")
    def api_delete_profile(profile_key: str) -> Dict[str, Any]:
        bp = blueprint_holder["bp"].model_copy(deep=True)
        if profile_key not in bp.profiles:
            raise HTTPException(status_code=404, detail=f"Unknown profile: {profile_key}")
        if len(bp.profiles) <= 1:
            raise HTTPException(status_code=400, detail="Cannot delete the last remaining device profile.")
        del bp.profiles[profile_key]
        saved = save_blueprint(bp, bp_path)
        blueprint_holder["bp"] = saved
        return {"ok": True, "deleted": profile_key, "blueprint": saved.model_dump()}

    # ---------------- Provision / Audit / Reset / Mode Switch ----------------

    def _refuse_if_recovered() -> None:
        """A salvaged blueprint may hold a new fleet key or default RF settings; keep it off real radios."""
        notice = blueprint_recovery_notice(bp_path)
        if notice and radio.transport != "demo":
            raise HTTPException(status_code=409, detail=f"Nothing was written to any radio. {notice}")

    @app.post("/api/provision")
    @_holding("Provision")
    def api_provision(req: ProvisionRequest) -> Dict[str, Any]:
        _refuse_if_recovered()
        try:
            bp_cur = blueprint_holder["bp"]
            if req.profile_key in bp_cur.profiles:
                has_tuning = any(
                    v is not None
                    for v in (
                        req.device_id,
                        req.use_case,
                        req.hardware_class,
                        req.role_preset,
                        req.role,
                        req.rebroadcast_mode,
                        req.tx_power,
                        req.rx_boosted_gain,
                        req.has_gps,
                        req.fixed_position,
                        req.gps_attempt_time,
                        req.cadence,
                        req.store_forward_server,
                        req.is_power_saving,
                        req.on_battery_shutdown_after_secs,
                        req.screen_on_secs,
                        req.led_heartbeat_disabled,
                        req.node_info_broadcast_secs,
                        req.override_long_name,
                        req.override_short_name,
                        req.coordinate_update(),
                    )
                )
                if has_tuning:
                    if req.device_id is not None and req.device_id not in DEVICE_CATALOG:
                        raise ValueError(f"Unknown device_id: {req.device_id}")
                    if req.use_case is not None and req.use_case not in USE_CASE_PRESETS:
                        raise ValueError(f"Unknown use_case: {req.use_case}")
                    if req.hardware_class is not None and req.hardware_class not in HARDWARE_PRESETS:
                        raise ValueError(f"Unknown hardware_class: {req.hardware_class}")
                    if req.role_preset is not None and req.role_preset not in ROLE_PRESETS:
                        raise ValueError(f"Unknown role_preset: {req.role_preset}")
                    bp_mod = bp_cur.model_copy(deep=True)
                    bp_mod.profiles[req.profile_key] = apply_profile_tuning(
                        bp_mod.profiles[req.profile_key],
                        device_id=req.device_id,
                        use_case=req.use_case,
                        hardware_class=req.hardware_class,
                        role_preset=req.role_preset,
                        region=bp_mod.region,
                        long_name=req.override_long_name,
                        short_name=req.override_short_name,
                        role=req.role,
                        rebroadcast_mode=req.rebroadcast_mode,
                        tx_power=req.tx_power,
                        rx_boosted_gain=req.rx_boosted_gain,
                        has_gps=req.has_gps,
                        fixed_position=req.fixed_position,
                        gps_attempt_time=req.gps_attempt_time,
                        cadence=req.cadence,
                        store_forward_server=req.store_forward_server,
                        is_power_saving=req.is_power_saving,
                        on_battery_shutdown_after_secs=req.on_battery_shutdown_after_secs,
                        screen_on_secs=req.screen_on_secs,
                        led_heartbeat_disabled=req.led_heartbeat_disabled,
                        node_info_broadcast_secs=req.node_info_broadcast_secs,
                        fixed_coordinates=req.coordinate_update(),
                    )
                    blueprint_holder["bp"] = save_blueprint(bp_mod, bp_path)

            bp_now = blueprint_holder["bp"]
            prof_now = bp_now.profiles.get(req.profile_key)
            favs = list(req.favorite_node_ids or [])
            if prof_now and prof_now.role == "CLIENT_BASE" and not favs:
                favs = [
                    p.bound_node_id
                    for k, p in bp_now.profiles.items()
                    if k != req.profile_key and p.bound_node_id
                ]
            res = radio.provision(
                profile_key=req.profile_key,
                mode=req.mode,
                override_long_name=req.override_long_name,
                override_short_name=req.override_short_name,
                auto_backup=req.auto_backup,
                favorite_node_ids=favs,
                set_admin_key=req.set_admin_key,
                apply_v4_gps_pins=req.apply_v4_gps_pins,
                v4_wifi_enabled=req.v4_wifi_enabled,
                v4_wifi_ssid=req.v4_wifi_ssid,
                v4_wifi_psk=req.v4_wifi_psk,
            )
            supports_wifi = prof_now is not None and device_supports_wifi(prof_now)
            is_legacy_pa = req.profile_key == "lead_v4" or (prof_now is not None and prof_now.hardware_class == "pa_base")
            if supports_wifi and req.v4_wifi_enabled is not None:
                bp = blueprint_holder["bp"].model_copy(deep=True)
                p_save = bp.profiles.get(req.profile_key)
                if p_save is not None:
                    p_save.wifi_enabled_default = bool(req.v4_wifi_enabled)
                    if req.v4_wifi_ssid and req.v4_wifi_ssid.strip():
                        p_save.wifi_ssid = req.v4_wifi_ssid.strip()
                    if req.v4_wifi_psk:
                        p_save.wifi_psk = req.v4_wifi_psk
                if is_legacy_pa:
                    bp.v4_wifi_enabled = bool(req.v4_wifi_enabled)
                    if req.v4_wifi_ssid and req.v4_wifi_ssid.strip():
                        bp.v4_wifi_ssid = req.v4_wifi_ssid.strip()
                    if req.v4_wifi_psk:
                        bp.v4_wifi_psk = req.v4_wifi_psk
                blueprint_holder["bp"] = save_blueprint(bp, bp_path)
            nid, key_hash = _connected_node()
            if radio.transport != "demo" and nid and req.profile_key in blueprint_holder["bp"].profiles:
                bp = blueprint_holder["bp"].model_copy(deep=True)
                _bind_profile(bp, req.profile_key, nid, key_hash)
                _record_status(bp.profiles[req.profile_key], res.get("audit") or {})
                blueprint_holder["bp"] = save_blueprint(bp, bp_path)
            res["blueprint"] = blueprint_holder["bp"].model_dump()
            return res
        except Exception as exc:
            raise _radio_error(exc)

    @app.post("/api/audit")
    @_holding("Audit")
    def api_audit(req: AuditRequest) -> Dict[str, Any]:
        try:
            audit = radio.audit(profile_key=req.profile_key, mode=req.mode)
            _record_audit(req.profile_key, audit)
            nid = _connected_node()[0].lower()
            bound_key = next(
                (k for k, p in blueprint_holder["bp"].profiles.items() if nid and p.bound_node_id.lower() == nid),
                "",
            )
            binding = "unbound" if not bound_key else ("match" if bound_key == req.profile_key else "mismatch")
            prof = blueprint_holder["bp"].profiles.get(req.profile_key)
            # The selected profile may itself belong to a different radio
            if binding == "unbound" and nid and radio.transport != "demo" and prof is not None and prof.bound_node_id:
                binding = "mismatch"
            return {**audit, "binding": binding, "bound_profile_key": bound_key}
        except Exception as exc:
            raise _radio_error(exc)

    @app.get("/api/config/live")
    def api_live_config() -> Dict[str, Any]:
        try:
            return {"config": radio.export_current_config()}
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.post("/api/mode-switch")
    @_holding("Mode switch")
    def api_mode_switch(req: ModeSwitchRequest) -> Dict[str, Any]:
        _refuse_if_recovered()
        try:
            res = radio.mode_switch(
                target=req.target,
                mode=req.mode,
                preset=req.preset,
                use_aead=req.use_aead,
                node_ids=req.node_ids,
            )
            # Only record the new fleet mode once every target has confirmed it
            if res["ok"]:
                bp = blueprint_holder["bp"].model_copy(deep=True)
                bp.mode = req.mode
                if req.preset:
                    if req.mode == "offgrid_secure":
                        bp.secure_preset = req.preset
                    else:
                        bp.public_preset = req.preset
                if req.use_aead is not None and (req.use_aead is False or res.get("aead_applied") is not False):
                    bp.use_aead = req.use_aead
                blueprint_holder["bp"] = save_blueprint(bp, bp_path)
            res["blueprint_saved"] = bool(res["ok"])
            res["blueprint_mode"] = blueprint_holder["bp"].mode
            return res
        except Exception as exc:
            raise _radio_error(exc)

    @app.post("/api/reset")
    def api_reset(req: ResetRequest) -> Dict[str, Any]:
        if req.confirm_phrase.strip().upper() != "RESET":
            raise HTTPException(status_code=400, detail="Confirmation phrase must be 'RESET'.")
        try:
            return radio.factory_reset(wipe_keys=req.wipe_keys)
        except Exception as exc:
            raise _radio_error(exc)

    # ---------------- Backups Vault ----------------

    @app.get("/api/backups")
    def api_list_backups() -> Dict[str, Any]:
        return {"backups": list_backups(backups_dir)}

    @app.get("/api/backups/file/{filename}")
    def api_read_backup(filename: str) -> Dict[str, Any]:
        try:
            return read_backup(filename, backups_dir)
        except (ValueError, FileNotFoundError) as exc:
            raise HTTPException(status_code=404, detail=str(exc))

    @app.post("/api/backups/create")
    def api_create_backup(req: BackupCreateRequest) -> Dict[str, Any]:
        try:
            meta = radio.create_backup(label=req.label or "manual")
            return {"ok": True, "backup": meta}
        except Exception as exc:
            raise _radio_error(exc)

    @app.post("/api/backups/diff")
    def api_diff_backups(req: BackupDiffRequest) -> Dict[str, Any]:
        try:
            return diff_backups(req.file_a, req.file_b, backups_dir)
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
        except Exception as exc:
            raise _radio_error(exc)

    # ---------------- Single-File 1Password JSON Secrets Bundle ----------------

    _SAFE_BACKUP_NAME_RE = re.compile(r"^[A-Za-z0-9._-]+\.(?:yaml|yml)$")

    @app.get("/api/secrets/export")
    def api_secrets_export(download: bool = False) -> Any:
        bundle = {
            "schema_version": 1,
            "exported_at": utc_now_iso(),
            "note": (
                "CONTAINS SECRETS (Ch 0 AES-256 PSK, Fixed BLE PIN, Wi-Fi PSKs, and per-node radio YAML "
                "backups with private keys). Store ONLY in 1Password or an encrypted USB — never commit to Git."
            ),
            "blueprint": blueprint_holder["bp"].model_dump(),
            "backups": {
                item["filename"]: read_backup(item["filename"], backups_dir)["yaml_text"]
                for item in list_backups(backups_dir)
            },
        }
        if download:
            return Response(
                content=json.dumps(bundle, indent=2),
                media_type="application/json",
                headers={"Content-Disposition": 'attachment; filename="convoy_secrets_bundle.json"'},
            )
        return bundle

    @app.get("/api/secrets/export-guest")
    def api_secrets_export_guest(
        long_name: str = "",
        short_name: str = "",
        device_id: str = "",
        use_case: str = "",
        hardware_class: str = "",
        role_preset: str = "",
        download: bool = False,
    ) -> Any:
        src = blueprint_holder["bp"]
        dev_arg = device_id.strip()
        uc_arg = use_case.strip()
        hw_arg = hardware_class.strip()
        rp_arg = role_preset.strip()
        if dev_arg or uc_arg or hw_arg or rp_arg:
            if dev_arg and dev_arg not in DEVICE_CATALOG:
                raise HTTPException(status_code=400, detail=f"Unknown device_id: {dev_arg}")
            if uc_arg and uc_arg not in USE_CASE_PRESETS:
                raise HTTPException(status_code=400, detail=f"Unknown use_case: {uc_arg}")
            if hw_arg and hw_arg not in HARDWARE_PRESETS:
                raise HTTPException(status_code=400, detail=f"Unknown hardware_class: {hw_arg}")
            if rp_arg and rp_arg not in ROLE_PRESETS:
                raise HTTPException(status_code=400, detail=f"Unknown role_preset: {rp_arg}")
            eff_hw = hw_arg or "gps_handheld"
            guest_profiles = {
                "guest_device": compose_node_profile(
                    key="guest_device",
                    hardware_class=eff_hw,
                    role_preset=rp_arg or None,
                    device_id=dev_arg or None,
                    use_case=uc_arg or None,
                    region=src.region,
                    long_name=long_name.strip()[:24] or "Convoy Guest",
                    short_name=short_name.strip()[:4] or "GST1",
                )
            }
        else:
            guest_profiles = {
                "my_device": compose_node_profile(
                    key="my_device",
                    device_id="generic_gps",
                    use_case="phone_client",
                    region=src.region,
                    label="My Radio (Pick Device Model & Use Case)",
                    long_name=(long_name.strip()[:24] or "My Radio"),
                    short_name=(short_name.strip()[:4] or "RAD1"),
                ),
            }
            guest_profiles["my_device"].advisories.insert(
                0,
                "Pick your exact Device Model + Deployment Use Case in Fleet Setup (or plug in USB and click Auto-Configure / + Add Connected Radio), then set your own Long Name & Short Name before provisioning.",
            )
        # Ensure zero Wi-Fi credentials or owner bindings leak into any guest profile
        for gp in guest_profiles.values():
            gp.wifi_enabled_default = False
            gp.wifi_ssid = ""
            gp.wifi_psk = ""
            gp.bound_node_id = ""
            gp.bound_public_key_sha256 = ""
        guest_bp = FleetBlueprint(
            region=src.region,
            mode=src.mode,
            convoy_channel_name=src.convoy_channel_name,
            convoy_psk=src.convoy_psk,
            public_channel_name=src.public_channel_name,
            public_psk=src.public_psk,
            channel_num=src.channel_num,
            hop_limit=src.hop_limit,
            public_preset=src.public_preset,
            secure_preset=src.secure_preset,
            use_aead=src.use_aead,
            fixed_ble_pin=src.fixed_ble_pin,
            admin_public_key=src.admin_public_key,
            ignore_mqtt=src.ignore_mqtt,
            config_ok_to_mqtt=src.config_ok_to_mqtt,
            override_duty_cycle=src.override_duty_cycle,
            v4_wifi_enabled=False,
            v4_wifi_ssid="",
            v4_wifi_psk="",
            profiles=guest_profiles,
        )
        admin_included = bool(guest_bp.admin_public_key.strip())
        if admin_included:
            admin_note = (
                "Contains the shared Ch 0 PSK, the Fixed BLE PIN and the convoy lead's remote-admin PUBLIC key. "
                "Provisioning with 'Write Admin Key' ticked lets the holder of the matching private key change "
                "your radio remotely; untick it to refuse."
            )
        else:
            admin_note = "Contains the shared Ch 0 PSK and the Fixed BLE PIN. No admin key is included."
        bundle = {
            "schema_version": 1,
            "bundle_type": "guest_invite",
            "exported_at": utc_now_iso(),
            "admin_key_included": admin_included,
            "note": (
                f"CONVOY GUEST INVITE. {admin_note} Contains NO other vehicles' private keys, Wi-Fi creds, "
                "or callsigns. Never commit to Git."
            ),
            "blueprint": guest_bp.model_dump(),
            "backups": {},
        }
        if download:
            return Response(
                content=json.dumps(bundle, indent=2),
                media_type="application/json",
                headers={"Content-Disposition": 'attachment; filename="convoy_guest_invite.json"'},
            )
        return bundle

    def _write_imported_yaml(dest: Path, yaml_text: str) -> Optional[Path]:
        """Write without replacing a different existing file. Returns the new path, or None if already there."""
        digest = hashlib.sha256(yaml_text.encode("utf-8")).hexdigest()
        wanted = yaml_text.replace("\r\n", "\n")
        for suffix in ("", f"_import-{digest[:8]}", f"_import-{digest}"):
            path = dest.with_name(f"{dest.stem}{suffix}{dest.suffix}")
            if not path.exists():
                atomic_write_text(path, yaml_text)
                return path
            if path.read_text(encoding="utf-8", errors="replace") == wanted:
                return None
        raise HTTPException(status_code=400, detail=f"Cannot import {dest.name} without overwriting a file.")

    @app.post("/api/secrets/import")
    @_holding("Importing secrets")
    def api_secrets_import(payload: Dict[str, Any]) -> Dict[str, Any]:
        if not isinstance(payload, dict):
            raise HTTPException(status_code=400, detail="Secrets payload must be a JSON object.")

        if "blueprint" in payload:
            bp_raw = payload.get("blueprint")
            if not isinstance(bp_raw, dict):
                raise HTTPException(status_code=400, detail="'blueprint' field must be a JSON object.")
            backups_raw = payload.get("backups") or {}
            if not isinstance(backups_raw, dict):
                raise HTTPException(status_code=400, detail="'backups' field must be a filename->YAML object.")
        elif "profiles" in payload or "convoy_psk" in payload:
            bp_raw = payload
            backups_raw = {}
        else:
            raise HTTPException(
                status_code=400,
                detail="Unrecognized JSON format. Expected convoy_secrets_bundle.json, convoy_guest_invite.json, or fleet_blueprint.json.",
            )

        # Validate all backup filenames BEFORE writing anything
        target_dir = Path(backups_dir) if backups_dir else DEFAULT_BACKUPS_DIR
        validated_backups: List[tuple[Path, str]] = []
        for fname, yaml_text in backups_raw.items():
            if (
                not isinstance(fname, str)
                or "/" in fname
                or "\\" in fname
                or ".." in fname
                or not _SAFE_BACKUP_NAME_RE.match(fname)
            ):
                raise HTTPException(status_code=400, detail=f"Invalid backup filename: {fname!r}")
            if not isinstance(yaml_text, str):
                raise HTTPException(status_code=400, detail=f"Backup content for {fname!r} must be a string.")
            dest = (target_dir / fname).resolve()
            if dest.parent != target_dir.resolve():
                raise HTTPException(status_code=400, detail=f"Invalid backup path: {fname!r}")
            validated_backups.append((dest, yaml_text))

        try:
            bp = FleetBlueprint.model_validate(bp_raw)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"Invalid blueprint data: {exc}")

        created: List[Path] = []
        try:
            if validated_backups:
                target_dir.mkdir(parents=True, exist_ok=True)
                for dest, yaml_text in validated_backups:
                    path = _write_imported_yaml(dest, yaml_text)
                    if path is not None:
                        created.append(path)
            saved, urls, previous = _commit_blueprint(bp, force_backup=True)
        except BaseException as exc:
            for path in created:
                path.unlink(missing_ok=True)
            if isinstance(exc, OSError):
                raise HTTPException(status_code=500, detail=f"Import failed, the blueprint was not changed: {exc}")
            raise

        return {
            "ok": True,
            "blueprint": saved.model_dump(),
            **urls,
            "backups_imported": len(validated_backups),
            "previous_blueprint_file": previous,
        }

    # ---------------- Messaging & Active Field Tools ----------------

    @app.post("/api/messages/send")
    def api_send_message(req: MessageSendRequest) -> Dict[str, Any]:
        try:
            pkt = radio.send_text(req.text, channel=req.channel, destination=req.destination, want_ack=req.want_ack)
            return {"ok": True, "packet": pkt}
        except Exception as exc:
            raise _radio_error(exc)

    @app.post("/api/tools/traceroute")
    def api_traceroute(req: TracerouteRequest) -> Dict[str, Any]:
        try:
            return {"ok": True, "traceroute": radio.send_traceroute(req.destination, hop_limit=req.hop_limit)}
        except Exception as exc:
            raise _radio_error(exc)

    @app.post("/api/tools/request-nodeinfo")
    def api_request_nodeinfo(req: NodeInfoRequest) -> Dict[str, Any]:
        try:
            return radio.request_nodeinfo(req.destination)
        except Exception as exc:
            raise _radio_error(exc)

    @app.post("/api/tools/convoy-exercise")
    def api_convoy_exercise(req: ConvoyExerciseRequest) -> Dict[str, Any]:
        try:
            return radio.run_convoy_exercise(req.node_ids or None)
        except Exception as exc:
            raise _radio_error(exc)

    @app.post("/api/tools/telemetry-poll")
    def api_telemetry_poll(req: TelemetryPollRequest) -> Dict[str, Any]:
        try:
            return radio.request_telemetry(destination=req.destination, telemetry_type=req.telemetry_type)
        except Exception as exc:
            raise _radio_error(exc)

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
            raise _radio_error(exc)

    @app.post("/api/tools/store-forward")
    def api_store_forward(req: StoreForwardRequest) -> Dict[str, Any]:
        try:
            return radio.request_store_forward(server_node_id=req.server_node_id, window_mins=req.window_mins)
        except Exception as exc:
            raise _radio_error(exc)

    @app.post("/api/tools/pull-v4-csv")
    def api_pull_v4_csv(req: V4PullRequest) -> Dict[str, Any]:
        try:
            return radio.pull_v4_rangetest_csv(host=req.host, scheme=req.scheme, timeout_secs=req.timeout_secs)
        except Exception as exc:
            # RadioManager raises one generic message for network failures, so nothing is probed through this
            raise HTTPException(status_code=400, detail=f"Failed to pull V4 rangetest.csv: {exc}")

    # ---------------- Exports ----------------

    @app.get("/api/exports/{kind}")
    def api_export(kind: str) -> Response:
        source = radio.active_db
        prefix = "demo_" if source.is_demo else ""

        def attachment(name: str) -> Dict[str, str]:
            return {"Content-Disposition": f'attachment; filename="{prefix}{name}"'}

        if kind == "packets-csv":
            return PlainTextResponse(
                source.export_packets_csv(),
                media_type="text/csv",
                headers=attachment("sahara_packets.csv"),
            )
        if kind == "packets-jsonl":
            return PlainTextResponse(
                source.export_packets_jsonl(),
                media_type="application/x-ndjson",
                headers=attachment("sahara_packets.jsonl"),
            )
        if kind == "telemetry-csv":
            return PlainTextResponse(
                source.export_telemetry_csv(),
                media_type="text/csv",
                headers=attachment("sahara_telemetry.csv"),
            )
        if kind == "rangetest-csv":
            return PlainTextResponse(
                source.export_rangetest_csv(),
                media_type="text/csv",
                headers=attachment("rangetest.csv"),
            )
        if kind == "gpx":
            return Response(
                content=source.export_gpx(),
                media_type="application/gpx+xml",
                headers=attachment("sahara_convoy.gpx"),
            )
        if kind == "kml":
            return Response(
                content=source.export_kml(),
                media_type="application/vnd.google-earth.kml+xml",
                headers=attachment("sahara_convoy.kml"),
            )
        if kind == "sqlite":
            temp_dir: Optional[Path] = None
            try:
                temp_dir = Path(tempfile.mkdtemp(prefix="sahara_export_"))
                snapshot = temp_dir / "sahara_mesh_ops.db"
                source.export_sqlite(snapshot)
            except (sqlite3.Error, OSError) as exc:
                if temp_dir:
                    shutil.rmtree(temp_dir, ignore_errors=True)
                raise HTTPException(status_code=500, detail=f"SQLite export failed: {exc}")
            return _TempDirFileResponse(
                temp_dir,
                path=str(snapshot),
                filename=f"{prefix}sahara_mesh_ops.db",
                media_type="application/octet-stream",
            )
        raise HTTPException(status_code=404, detail=f"Unknown export kind: {kind}")

    # ---------------- Offline Tiles, OpenTopoMap & Expedition Routes ----------------

    def _plan_tiles_from_request(req: TilePlanRequest) -> List[tuple[int, int, int]]:
        minz = min(req.minzoom, req.maxzoom)
        maxz = max(req.minzoom, req.maxzoom)
        pts: List[tuple[float, float]] = []
        for rid in req.route_ids:
            p = resolve_track_path(rid, tracks_dir=tracks_dir, synced_routes_dir=synced_routes_dir)
            if p and p.suffix.lower() == ".gpx":
                pts.extend(extract_points_from_gpx(p))
        if not pts:
            raise HTTPException(status_code=400, detail="No GPX route points found for selected route(s).")
        return plan_corridor_tiles(pts, minz, maxz, pad=req.pad)

    @app.get("/api/tiles/sources")
    def api_tile_sources() -> Dict[str, Any]:
        return {"sources": list_tile_sources(tiles_dir=tiles_dir)}

    @app.get("/api/tiles/opentopo/status")
    def api_opentopo_status() -> Dict[str, Any]:
        ensure_starter_mbtiles(tiles_dir=tiles_dir)
        return tile_dl.status()

    @app.post("/api/tiles/opentopo/estimate")
    def api_opentopo_estimate(req: TilePlanRequest) -> Dict[str, Any]:
        planned = _plan_tiles_from_request(req)
        return estimate_tile_plan(planned, mbtiles_path=active_opentopo_path)

    @app.post("/api/tiles/opentopo/download")
    def api_opentopo_download(req: TilePlanRequest) -> Dict[str, Any]:
        planned = _plan_tiles_from_request(req)
        return tile_dl.start(planned)

    @app.post("/api/tiles/opentopo/cancel")
    def api_opentopo_cancel() -> Dict[str, Any]:
        return tile_dl.cancel()

    @app.get("/api/tiles/opentopo-live/{z}/{x}/{y}")
    def api_opentopo_live(z: int, x: int, y: int) -> Response:
        data = fetch_and_cache_opentopo(z, x, y, active_opentopo_path)
        if not data:
            raise HTTPException(status_code=404, detail="Tile unavailable")
        return Response(content=data, media_type="image/png")

    @app.get("/api/tiles/{source}/{z}/{x}/{y}")
    def api_tile(source: str, z: int, x: int, y: int) -> Response:
        res = get_tile(source, z, x, y, tiles_dir=tiles_dir)
        if not res:
            raise HTTPException(status_code=404, detail="Tile not found")
        data, mime = res
        return Response(content=data, media_type=mime)

    @app.get("/api/tracks")
    def api_list_tracks() -> Dict[str, Any]:
        return {"tracks": list_track_catalog(tracks_dir=tracks_dir, synced_routes_dir=synced_routes_dir)}

    @app.get("/api/tracks/{track_id}/geojson")
    def api_track_geojson(track_id: str) -> Dict[str, Any]:
        geo = get_track_geojson(track_id, tracks_dir=tracks_dir, synced_routes_dir=synced_routes_dir)
        if geo is None:
            raise HTTPException(status_code=404, detail="Track not found")
        return geo

    @app.post("/api/tracks/sync-morocco")
    def api_sync_morocco_routes() -> Dict[str, Any]:
        try:
            from scripts.import_morocco_routes import sync_morocco_routes

            manifest = sync_morocco_routes(synced_routes_dir or DEFAULT_ROUTES_DIR)
            return {"ok": True, "count": len(manifest["routes"]), "updated_at": manifest["updated_at"]}
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"Failed to sync Morocco routes: {exc}")

    # The body limit stops oversized uploads before they are spooled; it includes multipart overhead
    @app.post(
        "/api/tracks/upload",
        max_body_size=MAX_TRACK_BYTES + 64 * 1024,
        form_limits={"max_files": 1, "max_fields": 10},
    )
    async def api_upload_track(file: UploadFile = File(...)) -> Dict[str, Any]:
        raw = await file.read(MAX_TRACK_BYTES + 1)
        if len(raw) > MAX_TRACK_BYTES:
            raise HTTPException(status_code=413, detail="Track file is too large (20 MB limit).")
        if not raw:
            raise HTTPException(status_code=400, detail="Empty track file.")
        try:
            parsed = await run_in_threadpool(
                save_and_parse_track,
                file.filename or "route.gpx",
                raw,
                tracks_dir,
                synced_routes_dir=synced_routes_dir,
            )
        except (ValueError, KeyError, ET.ParseError) as exc:
            raise HTTPException(status_code=400, detail=f"Failed to parse track: {exc}")
        except OSError as exc:
            raise HTTPException(status_code=500, detail=f"Could not save the track: {exc}")
        return {"ok": True, **parsed}

    # ---------------- Offline Field Docs ----------------

    @app.get("/api/docs")
    def api_list_docs() -> Dict[str, Any]:
        items = []
        for slug, title, summary in DOC_META:
            p = DOCS_DIR / f"{slug}.md"
            if p.exists():
                items.append({"slug": slug, "title": title, "summary": summary, "filename": p.name})
        return {"docs": items}

    @app.get("/api/docs/{slug}")
    def api_get_doc(slug: str) -> Dict[str, Any]:
        if "/" in slug or "\\" in slug or ".." in slug:
            raise HTTPException(status_code=400, detail="Invalid doc slug.")
        clean = slug[:-3] if slug.lower().endswith(".md") else slug
        p = (DOCS_DIR / f"{clean}.md").resolve()
        if p.parent != DOCS_DIR.resolve() or not p.exists():
            raise HTTPException(status_code=404, detail="Doc not found.")
        meta = next((m for m in DOC_META if m[0] == clean), (clean, clean, ""))
        return {"slug": clean, "title": meta[1], "summary": meta[2], "markdown": p.read_text(encoding="utf-8")}

    # ---------------- Live Flasher Progress & Debug Logs ----------------

    @app.get("/api/ops/status")
    def api_ops_status(limit: int = Query(250, ge=1, le=500)) -> Dict[str, Any]:
        return {
            "progress": radio.get_ops_state(),
            "logs": radio.get_ops_log(limit=limit, include_verbose=True),
        }

    @app.post("/api/ops/clear")
    def api_ops_clear() -> Dict[str, Any]:
        radio.clear_ops_log()
        return {"ok": True}

    @app.get("/api/ops/log.txt")
    def api_ops_log_txt() -> PlainTextResponse:
        return PlainTextResponse(
            radio.format_ops_log_text(),
            media_type="text/plain",
            headers={"Content-Disposition": 'attachment; filename="sahara_ops_debug.log"'},
        )

    # ---------------- WebSocket Live Stream ----------------

    @app.websocket("/ws")
    async def ws_endpoint(ws: WebSocket) -> None:
        await ws_hub.register(ws)
        try:
            hello = await run_in_threadpool(
                lambda: {
                    "type": "hello",
                    "status": radio.status(),
                    "ops_progress": radio.get_ops_state(),
                    "ops_logs": radio.get_ops_log(limit=150, include_verbose=True),
                }
            )
            await ws.send_text(json.dumps(hello, default=str))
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


def __getattr__(name: str) -> Any:
    """Build ``app`` only when asked for, so that importing this module touches no data folder."""
    if name == "app":
        application = globals()["app"] = create_app(start_demo=False)
        return application
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Convoy Mesh Ops — Offline Meshtastic 2.8 Fleet Manager")
    parser.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8765, help="Bind port (default: 8765)")
    parser.add_argument("--demo", action="store_true", help="Auto-start 5-radio convoy demo simulator")
    parser.add_argument("--data-dir", default=None, help="Optional isolated data directory (for testing / multi-fleet)")
    parser.add_argument("--no-browser", action="store_true", help="Do not auto-open browser when running as a packaged executable")
    parser.add_argument("--allowed-host", action="append", default=[], help="Extra host name clients may use (repeatable)")
    args = parser.parse_args()

    allowed_hosts = list(args.allowed_host)
    if not is_ip_literal(args.host):
        allowed_hosts.append(args.host)
    application = create_app(
        start_demo=args.demo,
        data_dir=Path(args.data_dir) if args.data_dir else None,
        allowed_hosts=allowed_hosts,
    )
    if is_frozen() and not args.no_browser:
        browser_host = "127.0.0.1" if args.host in ("0.0.0.0", "::") else args.host
        url = f"http://{browser_host}:{args.port}"
        threading.Timer(1.2, lambda: webbrowser.open(url)).start()
    uvicorn.run(application, host=args.host, port=args.port, log_level="info")


if __name__ == "__main__":
    main()
