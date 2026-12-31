"""Unified Meshtastic RadioManager supporting USB Serial, TCP/Wi-Fi, BLE, and Demo Simulator."""
from __future__ import annotations

import base64
import csv
import io
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import httpx
from google.protobuf.json_format import MessageToDict
from pubsub import pub

from .backups import prepare_restore, save_backup
from .database import MeshDatabase, haversine_m, utc_now_iso
from .models import FleetBlueprint, OperatingMode
from .profiles import audit_node_config, build_desired_config
from .simulator import SaharaSimulator

DEFAULT_LOGS_DIR = Path(__file__).resolve().parent.parent / "data" / "logs"

# USB VID heuristics for Sahara convoy radios
_VID_HINTS = {
    0x303A: "Espressif ESP32-S3 (likely Heltec V4)",
    0x10C4: "Silicon Labs CP210x (likely ESP32 / Heltec V4)",
    0x1A86: "WCH CH340/CH9102 (likely ESP32 / Heltec)",
    0x239A: "Adafruit/nRF52840 CDC (likely T114 / MeshPocket)",
    0x1915: "Nordic nRF52840 (likely RAK Tag / T114 / MeshPocket)",
    0x2886: "Seeed / nRF52840",
}


def list_serial_ports() -> List[Dict[str, Any]]:
    try:
        from serial.tools import list_ports

        ports = []
        for p in list_ports.comports():
            vid = p.vid
            hint = _VID_HINTS.get(vid, "") if vid is not None else ""
            if not hint:
                desc = (p.description or "").lower()
                if "cp210" in desc or "ch340" in desc or "ch910" in desc or "esp" in desc:
                    hint = "ESP32-S3 (likely Heltec V4)"
                elif "nrf" in desc or "usb serial" in desc or "cdc" in desc:
                    hint = "nRF52840 (likely T114 / MeshPocket / RAK Tag)"
            ports.append(
                {
                    "device": p.device,
                    "description": p.description or p.device,
                    "manufacturer": p.manufacturer or "",
                    "vid": f"0x{vid:04x}" if vid is not None else None,
                    "pid": f"0x{p.pid:04x}" if p.pid is not None else None,
                    "hint": hint,
                }
            )
        return ports
    except Exception:
        return []


def _safe_set_proto_field(msg: Any, field_name: str, value: Any) -> bool:
    """Safely assign a protobuf field only if present in descriptor; handles enums and bytes."""
    if value is None or not hasattr(msg, "DESCRIPTOR"):
        return False
    fields = msg.DESCRIPTOR.fields_by_name
    if field_name not in fields:
        return False
    desc = fields[field_name]
    try:
        if desc.label == desc.LABEL_REPEATED:
            if isinstance(value, list):
                repeated = getattr(msg, field_name)
                del repeated[:]
                for item in value:
                    if desc.type == desc.TYPE_BYTES and isinstance(item, str):
                        repeated.append(base64.b64decode(item))
                    else:
                        repeated.append(item)
                return True
            return False
        if desc.enum_type is not None:
            if isinstance(value, str):
                if value in desc.enum_type.values_by_name:
                    setattr(msg, field_name, desc.enum_type.values_by_name[value].number)
                    return True
                return False
            setattr(msg, field_name, int(value))
            return True
        if desc.type == desc.TYPE_BYTES and isinstance(value, str):
            raw = base64.b64decode(value) if value not in ("", "none") else b""
            setattr(msg, field_name, raw)
            return True
        setattr(msg, field_name, value)
        return True
    except Exception:
        return False


def _enum_name(enum_cls: Any, number: Any) -> str:
    try:
        return enum_cls.Name(int(number))
    except Exception:
        return str(number)


def _b64_bytes(val: Any) -> str:
    if isinstance(val, (bytes, bytearray)):
        return base64.b64encode(val).decode("ascii")
    return str(val or "")


class RadioManager:
    """Manages active Meshtastic transport (Serial / TCP / BLE / Demo) and logging."""

    def __init__(
        self,
        db: MeshDatabase,
        blueprint_getter: Callable[[], FleetBlueprint],
        event_cb: Optional[Callable[[Dict[str, Any]], None]] = None,
    ) -> None:
        self.db = db
        self.get_blueprint = blueprint_getter
        self._event_cb = event_cb or (lambda _evt: None)
        self._lock = threading.RLock()
        self.transport: str = "disconnected"
        self.connection_target: str = ""
        self.connected_at: Optional[str] = None
        self.iface: Any = None
        self.simulator: Optional[SaharaSimulator] = None
        self._subscribed = False
        self._last_error: str = ""

    def set_event_callback(self, cb: Callable[[Dict[str, Any]], None]) -> None:
        self._event_cb = cb

    def _emit(self, evt: Dict[str, Any]) -> None:
        try:
            self._event_cb(evt)
        except Exception:
            pass

    def _ensure_pubsub(self) -> None:
        if self._subscribed:
            return
        pub.subscribe(self._on_receive, "meshtastic.receive")
        pub.subscribe(self._on_node_updated, "meshtastic.node.updated")
        pub.subscribe(self._on_conn_established, "meshtastic.connection.established")
        pub.subscribe(self._on_conn_lost, "meshtastic.connection.lost")
        self._subscribed = True

    def status(self) -> Dict[str, Any]:
        with self._lock:
            local_info: Dict[str, Any] = {}
            if self.transport == "demo" and self.simulator:
                local_info = self.simulator.get_local_info()
            elif self.iface is not None:
                local_info = self._read_local_info_from_iface()
            return {
                "connected": self.transport != "disconnected",
                "transport": self.transport,
                "target": self.connection_target,
                "connected_at": self.connected_at,
                "last_error": self._last_error,
                "local_node": local_info,
                "db_stats": self.db.get_stats(),
            }

    def connect(
        self,
        transport: str,
        port: Optional[str] = None,
        host: Optional[str] = None,
        tcp_port: int = 4403,
        ble_address: Optional[str] = None,
    ) -> Dict[str, Any]:
        with self._lock:
            self.disconnect()
            self._last_error = ""
            if transport == "demo":
                self.simulator = SaharaSimulator(self.db, self.get_blueprint, self._emit)
                self.simulator.start()
                self.transport = "demo"
                self.connection_target = "Sahara 5-Radio Simulator"
                self.connected_at = utc_now_iso()
                self._emit({"type": "connection", "status": self.status()})
                return self.status()

            self._ensure_pubsub()
            try:
                if transport == "serial":
                    from meshtastic.serial_interface import SerialInterface

                    self.iface = SerialInterface(devPath=port) if port else SerialInterface()
                    self.connection_target = port or "auto-serial"
                elif transport == "tcp":
                    if not host:
                        raise ValueError("Host/IP required for TCP/Wi-Fi connection.")
                    from meshtastic.tcp_interface import TCPInterface

                    self.iface = TCPInterface(hostname=host, portNumber=tcp_port)
                    self.connection_target = f"{host}:{tcp_port}"
                elif transport == "ble":
                    from meshtastic.ble_interface import BLEInterface

                    self.iface = BLEInterface(address=ble_address) if ble_address else BLEInterface(None)
                    self.connection_target = ble_address or "auto-ble"
                else:
                    raise ValueError(f"Unsupported transport: {transport}")

                self.transport = transport
                self.connected_at = utc_now_iso()
                self._sync_nodedb_from_iface()
                self._emit({"type": "connection", "status": self.status()})
                return self.status()
            except Exception as exc:
                self._last_error = str(exc)
                self.iface = None
                self.transport = "disconnected"
                raise

    def disconnect(self) -> None:
        with self._lock:
            if self.simulator:
                self.simulator.stop()
                self.simulator = None
            if self.iface:
                try:
                    self.iface.close()
                except Exception:
                    pass
                self.iface = None
            self.transport = "disconnected"
            self.connection_target = ""
            self.connected_at = None
            self._emit({"type": "connection", "status": self.status()})

    # ---------- PubSub callbacks (hardware mode) ----------

    def _on_conn_established(self, interface: Any = None, topic: Any = pub.AUTO_TOPIC) -> None:
        self._sync_nodedb_from_iface()
        self._emit({"type": "connection", "status": self.status()})

    def _on_conn_lost(self, interface: Any = None, topic: Any = pub.AUTO_TOPIC) -> None:
        self._last_error = "Radio connection lost"
        self._emit({"type": "connection", "status": self.status()})

    def _on_node_updated(self, node: Dict[str, Any], interface: Any = None) -> None:
        try:
            self._ingest_node_dict(node)
            self._emit({"type": "nodes_updated", "node_id": (node.get("user") or {}).get("id")})
        except Exception:
            pass

    def _on_receive(self, packet: Dict[str, Any], interface: Any = None) -> None:
        try:
            from_id = packet.get("fromId") or (f"!{packet['from']:08x}" if "from" in packet else "")
            to_id = packet.get("toId") or (f"!{packet['to']:08x}" if "to" in packet else "^all")
            decoded = packet.get("decoded") or {}
            portnum = str(decoded.get("portnum") or "UNKNOWN")
            channel = int(packet.get("channel") or 0)
            snr = packet.get("rxSnr")
            rssi = packet.get("rxRssi")
            hop_start = packet.get("hopStart")
            hop_limit = packet.get("hopLimit")
            hops_away = (
                max(0, int(hop_start) - int(hop_limit))
                if hop_start is not None and hop_limit is not None
                else None
            )

            # Calculate distance vs local node if both have coordinates
            distance_m = None
            local_info = self._read_local_info_from_iface() if self.iface else {}
            local_id = local_info.get("node_id")
            from_coords = self.db.get_node_coords(from_id)
            local_coords = self.db.get_node_coords(local_id) if local_id else None
            if from_coords and local_coords and from_id != local_id:
                distance_m = round(haversine_m(local_coords[0], local_coords[1], from_coords[0], from_coords[1]), 1)

            summary = ""
            payload_obj: Dict[str, Any] = dict(decoded)
            if "text" in decoded:
                summary = str(decoded["text"])
            elif "position" in decoded:
                pos = decoded["position"]
                lat = pos.get("latitude")
                lon = pos.get("longitude")
                if lat is not None and lon is not None:
                    if local_coords and from_id != local_id:
                        distance_m = round(haversine_m(local_coords[0], local_coords[1], float(lat), float(lon)), 1)
                    self.db.log_position({
                        "node_id": from_id,
                        "lat": lat,
                        "lon": lon,
                        "alt": pos.get("altitude"),
                        "speed": pos.get("groundSpeed"),
                        "heading": pos.get("groundTrack"),
                        "sats": pos.get("satsInView"),
                        "snr": snr,
                        "rssi": rssi,
                        "distance_m": distance_m,
                        "source": "mesh",
                    })
                    self.db.upsert_node({
                        "node_id": from_id,
                        "lat": lat,
                        "lon": lon,
                        "alt": pos.get("altitude"),
                        "speed": pos.get("groundSpeed"),
                        "heading": pos.get("groundTrack"),
                        "sats": pos.get("satsInView"),
                        "snr": snr,
                        "rssi": rssi,
                        "hops_away": hops_away,
                        "last_heard": time.time(),
                    })
                    summary = f"POS {float(lat):.4f}, {float(lon):.4f}"
            elif "telemetry" in decoded:
                t = decoded["telemetry"]
                dm = t.get("deviceMetrics") or {}
                em = t.get("environmentMetrics") or {}
                pm = t.get("powerMetrics") or {}
                self.db.log_telemetry({
                    "node_id": from_id,
                    "metric_type": "environment_metrics" if em else ("power_metrics" if pm else "device_metrics"),
                    "battery_level": dm.get("batteryLevel"),
                    "voltage": dm.get("voltage"),
                    "ch_util": dm.get("channelUtilization"),
                    "air_util_tx": dm.get("airUtilTx"),
                    "uptime_secs": dm.get("uptimeSeconds"),
                    "temperature": em.get("temperature"),
                    "humidity": em.get("relativeHumidity"),
                    "pressure": em.get("barometricPressure"),
                    "ch1_voltage": pm.get("ch1Voltage"),
                    "ch1_current": pm.get("ch1Current"),
                    "raw": t,
                })
                if dm:
                    self.db.upsert_node({
                        "node_id": from_id,
                        "battery_level": dm.get("batteryLevel"),
                        "voltage": dm.get("voltage"),
                        "ch_util": dm.get("channelUtilization"),
                        "air_util_tx": dm.get("airUtilTx"),
                        "uptime_secs": dm.get("uptimeSeconds"),
                        "last_heard": time.time(),
                    })
                    summary = f"Bat {dm.get('batteryLevel')}% • AirTX {dm.get('airUtilTx')}%"
                elif em:
                    summary = f"Temp {em.get('temperature')}°C • {em.get('barometricPressure')} hPa"
            elif "neighborinfo" in decoded:
                ni = decoded["neighborinfo"]
                nbs = []
                for nb in ni.get("neighbors") or []:
                    nid_num = nb.get("nodeId")
                    if nid_num is not None:
                        nbs.append({"neighbor_id": f"!{int(nid_num):08x}", "snr": nb.get("snr")})
                self.db.log_neighbors(from_id, nbs)
                summary = f"NeighborInfo ({len(nbs)} links)"
            elif "traceroute" in decoded:
                tr = decoded["traceroute"]
                route = [f"!{int(x):08x}" for x in (tr.get("route") or [])]
                route_back = [f"!{int(x):08x}" for x in (tr.get("routeBack") or [])]
                snr_to = [round(float(x) / 4.0, 2) for x in (tr.get("snrTowards") or [])]
                snr_bk = [round(float(x) / 4.0, 2) for x in (tr.get("snrBack") or [])]
                logged_tr = self.db.log_traceroute({
                    "from_id": to_id,
                    "to_id": from_id,
                    "route": route,
                    "snr_towards": snr_to,
                    "route_back": route_back,
                    "snr_back": snr_bk,
                })
                self._emit({"type": "traceroute", "traceroute": logged_tr})
                summary = f"Traceroute ({len(route)} hops)"
            elif portnum == "RANGE_TEST_APP":
                summary = str(decoded.get("payload") or "RangeTest")
                self.db.log_range_point({
                    "sender_id": from_id,
                    "receiver_id": local_id or "",
                    "tx_lat": from_coords[0] if from_coords else None,
                    "tx_lon": from_coords[1] if from_coords else None,
                    "rx_lat": local_coords[0] if local_coords else None,
                    "rx_lon": local_coords[1] if local_coords else None,
                    "snr": snr,
                    "rssi": rssi,
                    "distance_m": distance_m,
                    "payload": summary,
                    "source": "mesh",
                })
            else:
                summary = portnum

            pkt_row = self.db.log_packet({
                "rx_time": packet.get("rxTime") or time.time(),
                "packet_id": packet.get("id") or "",
                "from_id": from_id,
                "to_id": to_id,
                "channel": channel,
                "portnum": portnum,
                "snr": snr,
                "rssi": rssi,
                "hop_start": hop_start,
                "hop_limit": hop_limit,
                "hops_away": hops_away,
                "distance_m": distance_m,
                "summary": summary,
                "payload": payload_obj,
            })
            self._emit({"type": "packet", "packet": pkt_row})
        except Exception:
            pass

    def _sync_nodedb_from_iface(self) -> None:
        if not self.iface or not getattr(self.iface, "nodes", None):
            return
        for _, node in list(self.iface.nodes.items()):
            self._ingest_node_dict(node)

    def _ingest_node_dict(self, node: Dict[str, Any]) -> None:
        user = node.get("user") or {}
        pos = node.get("position") or {}
        dm = node.get("deviceMetrics") or {}
        num = node.get("num")
        nid = user.get("id") or (f"!{int(num):08x}" if num is not None else None)
        if not nid:
            return
        self.db.upsert_node({
            "node_id": nid,
            "node_num": num,
            "long_name": user.get("longName"),
            "short_name": user.get("shortName"),
            "hw_model": user.get("hwModel"),
            "role": user.get("role"),
            "is_favorite": node.get("isFavorite"),
            "public_key": user.get("publicKey"),
            "last_heard": node.get("lastHeard"),
            "snr": node.get("snr"),
            "hops_away": node.get("hopsAway"),
            "battery_level": dm.get("batteryLevel"),
            "voltage": dm.get("voltage"),
            "ch_util": dm.get("channelUtilization"),
            "air_util_tx": dm.get("airUtilTx"),
            "uptime_secs": dm.get("uptimeSeconds"),
            "lat": pos.get("latitude"),
            "lon": pos.get("longitude"),
            "alt": pos.get("altitude"),
            "raw_json": node,
        })

    def _read_local_info_from_iface(self) -> Dict[str, Any]:
        if not self.iface:
            return {}
        try:
            my_num = getattr(getattr(self.iface, "myInfo", None), "my_node_num", None)
            nodes_by_num = getattr(self.iface, "nodesByNum", None) or {}
            me = nodes_by_num.get(my_num, {}) if my_num is not None else {}
            user = me.get("user") or {}
            md = getattr(self.iface, "metadata", None)
            sec = getattr(getattr(self.iface, "localNode", None), "localConfig", None)
            pub_k = user.get("publicKey") or ""
            if not pub_k and sec and hasattr(sec, "security") and sec.security.public_key:
                pub_k = _b64_bytes(sec.security.public_key)
            return {
                "node_id": user.get("id") or (f"!{int(my_num):08x}" if my_num is not None else ""),
                "node_num": my_num,
                "long_name": user.get("longName") or "",
                "short_name": user.get("shortName") or "",
                "hw_model": user.get("hwModel") or "",
                "firmware": getattr(md, "firmware_version", "") if md else "",
                "role": user.get("role") or "",
                "public_key": pub_k,
            }
        except Exception:
            return {}

    # ---------- Non-hanging Config Export (avoids meshtastic/python#869) ----------

    def export_current_config(self) -> Dict[str, Any]:
        with self._lock:
            if self.transport == "demo" and self.simulator:
                return self.simulator.export_config()
            if not self.iface:
                raise RuntimeError("No radio connected.")
            node = self.iface.localNode
            lc = node.localConfig
            mc = node.moduleConfig
            info = self._read_local_info_from_iface()

            from meshtastic.protobuf import config_pb2, channel_pb2

            ch_out: List[Dict[str, Any]] = []
            for ch in (node.channels or []):
                s = ch.settings
                ch_out.append({
                    "index": int(ch.index),
                    "role": _enum_name(channel_pb2.Channel.Role, ch.role),
                    "settings": {
                        "name": s.name,
                        "psk": _b64_bytes(s.psk),
                        "uplink_enabled": bool(s.uplink_enabled),
                        "downlink_enabled": bool(s.downlink_enabled),
                        "module_settings": {
                            "position_precision": int(s.module_settings.position_precision),
                            "is_muted": bool(s.module_settings.is_muted),
                        },
                    },
                })

            modules: Dict[str, Any] = {}
            for m_name in ("telemetry", "neighbor_info", "store_forward", "range_test", "tak", "mqtt", "serial"):
                if hasattr(mc, m_name):
                    try:
                        modules[m_name] = MessageToDict(getattr(mc, m_name), preserving_proto_field_name=True)
                    except Exception:
                        modules[m_name] = {}

            return {
                "owner": info.get("long_name", ""),
                "owner_short": info.get("short_name", ""),
                "lora": {
                    "region": _enum_name(config_pb2.Config.LoRaConfig.RegionCode, lc.lora.region),
                    "use_preset": bool(lc.lora.use_preset),
                    "modem_preset": _enum_name(config_pb2.Config.LoRaConfig.ModemPreset, lc.lora.modem_preset),
                    "channel_num": int(lc.lora.channel_num),
                    "hop_limit": int(lc.lora.hop_limit),
                    "tx_enabled": bool(lc.lora.tx_enabled),
                    "tx_power": int(lc.lora.tx_power),
                    "sx126x_rx_boosted_gain": bool(lc.lora.sx126x_rx_boosted_gain),
                    "override_duty_cycle": bool(lc.lora.override_duty_cycle),
                    "ignore_mqtt": bool(lc.lora.ignore_mqtt),
                    "config_ok_to_mqtt": bool(lc.lora.config_ok_to_mqtt),
                },
                "device": {
                    "role": _enum_name(config_pb2.Config.DeviceConfig.Role, lc.device.role),
                    "rebroadcast_mode": _enum_name(config_pb2.Config.DeviceConfig.RebroadcastMode, lc.device.rebroadcast_mode),
                },
                "position": {
                    "gps_mode": _enum_name(config_pb2.Config.PositionConfig.GpsMode, lc.position.gps_mode),
                    "gps_update_interval": int(lc.position.gps_update_interval),
                    "fixed_position": bool(lc.position.fixed_position),
                    "position_broadcast_smart_enabled": bool(lc.position.position_broadcast_smart_enabled),
                    "broadcast_smart_minimum_distance": int(lc.position.broadcast_smart_minimum_distance),
                    "broadcast_smart_minimum_interval_secs": int(lc.position.broadcast_smart_minimum_interval_secs),
                    "position_broadcast_secs": int(lc.position.position_broadcast_secs),
                    "position_flags": int(lc.position.position_flags),
                    "rx_gpio": int(lc.position.rx_gpio),
                    "tx_gpio": int(lc.position.tx_gpio),
                    "gps_en_gpio": int(lc.position.gps_en_gpio),
                },
                "display": {
                    "screen_on_secs": int(lc.display.screen_on_secs),
                },
                "bluetooth": {
                    "enabled": bool(lc.bluetooth.enabled),
                    "mode": _enum_name(config_pb2.Config.BluetoothConfig.PairingMode, lc.bluetooth.mode),
                    "fixed_pin": int(lc.bluetooth.fixed_pin),
                },
                "network": {
                    "wifi_enabled": bool(lc.network.wifi_enabled),
                    "wifi_ssid": str(lc.network.wifi_ssid or ""),
                    "wifi_psk": str(lc.network.wifi_psk or ""),
                },
                "security": {
                    "public_key": _b64_bytes(lc.security.public_key),
                    "private_key": _b64_bytes(lc.security.private_key),
                    "admin_keys": [_b64_bytes(k) for k in lc.security.admin_key],
                    "admin_channel_enabled": bool(lc.security.admin_channel_enabled),
                },
                "channels": ch_out,
                "modules": modules,
            }

    def _apply_config_to_node(self, node: Any, cfg: Dict[str, Any], notes: List[str], favorite_ids: Optional[List[str]] = None) -> None:
        from meshtastic.protobuf import channel_pb2

        in_tx = False
        if hasattr(node, "beginSettingsTransaction"):
            try:
                node.beginSettingsTransaction()
                in_tx = True
            except Exception:
                in_tx = False

        try:
            if cfg.get("owner") or cfg.get("owner_short"):
                try:
                    node.setOwner(long_name=cfg.get("owner"), short_name=cfg.get("owner_short"))
                except Exception as exc:
                    notes.append(f"Owner write note: {exc}")

            lc = node.localConfig
            for section in ("lora", "device", "position", "display", "bluetooth", "network", "security"):
                sec_data = cfg.get(section)
                if not isinstance(sec_data, dict) or not hasattr(lc, section):
                    continue
                target_msg = getattr(lc, section)
                changed = False
                for fk, fv in sec_data.items():
                    proto_key = "admin_key" if (section == "security" and fk == "admin_keys") else fk
                    if _safe_set_proto_field(target_msg, proto_key, fv):
                        changed = True
                if changed:
                    node.writeConfig(section)

            mc = node.moduleConfig
            mods = cfg.get("modules") or {}
            for m_name, m_data in mods.items():
                if not isinstance(m_data, dict) or not hasattr(mc, m_name):
                    continue
                target_msg = getattr(mc, m_name)
                changed = False
                for fk, fv in m_data.items():
                    if _safe_set_proto_field(target_msg, fk, fv):
                        changed = True
                if changed:
                    try:
                        node.writeConfig(m_name)
                    except Exception as exc:
                        notes.append(f"Module '{m_name}' write note: {exc}")

            for ch_cfg in (cfg.get("channels") or []):
                idx = int(ch_cfg.get("index", 0))
                if idx >= len(node.channels):
                    continue
                ch_obj = node.channels[idx]
                role_str = ch_cfg.get("role", "DISABLED")
                if role_str in channel_pb2.Channel.Role.keys():
                    ch_obj.role = channel_pb2.Channel.Role.Value(role_str)
                s_data = ch_cfg.get("settings") or {}
                for fk in ("name", "psk", "uplink_enabled", "downlink_enabled", "use_aead"):
                    if fk in s_data:
                        applied = _safe_set_proto_field(ch_obj.settings, fk, s_data[fk])
                        if fk == "use_aead" and s_data[fk] and not applied:
                            notes.append("use_aead not exposed in installed meshtastic Python protobuf wheel; set AEAD in Android/Web 2.8 app if needed.")
                ms_data = s_data.get("module_settings") or {}
                for fk in ("position_precision", "is_muted"):
                    if fk in ms_data:
                        _safe_set_proto_field(ch_obj.settings.module_settings, fk, ms_data[fk])
                node.writeChannel(idx)

            if favorite_ids:
                for fid in favorite_ids:
                    if hasattr(node, "setFavorite"):
                        try:
                            node.setFavorite(fid)
                        except Exception as exc:
                            notes.append(f"Favorite {fid} note: {exc}")
        finally:
            if in_tx and hasattr(node, "commitSettingsTransaction"):
                try:
                    node.commitSettingsTransaction()
                except Exception:
                    pass

    # ---------- High-Level Operations ----------

    def create_backup(self, label: str = "manual") -> Dict[str, Any]:
        cfg = self.export_current_config()
        info = self.status().get("local_node") or {}
        return save_backup(cfg, info, label=label)

    def restore_backup(self, filename: str, mode: str, confirm_key_overwrite: bool) -> Dict[str, Any]:
        info = self.status().get("local_node") or {}
        allowed, msg, sanitized_cfg, guard = prepare_restore(
            filename=filename,
            target_node_info=info,
            restore_mode=mode,
            confirm_key_overwrite=confirm_key_overwrite,
        )
        if not allowed or sanitized_cfg is None:
            return {"ok": False, "blocked": True, "message": msg, "guard": guard}

        notes: List[str] = []
        if self.transport == "demo" and self.simulator:
            self.simulator.apply_config(sanitized_cfg)
        elif self.iface:
            self._apply_config_to_node(self.iface.localNode, sanitized_cfg, notes)
        else:
            return {"ok": False, "message": "No radio connected.", "guard": guard}

        return {"ok": True, "blocked": False, "message": msg, "guard": guard, "notes": notes}

    def provision(
        self,
        profile_key: str,
        mode: Optional[OperatingMode] = None,
        override_long_name: Optional[str] = None,
        override_short_name: Optional[str] = None,
        auto_backup: bool = True,
        favorite_node_ids: Optional[List[str]] = None,
        set_admin_key: bool = True,
        apply_v4_gps_pins: bool = False,
        v4_wifi_enabled: Optional[bool] = None,
        v4_wifi_ssid: Optional[str] = None,
        v4_wifi_psk: Optional[str] = None,
    ) -> Dict[str, Any]:
        bp = self.get_blueprint()
        if self.transport == "tcp" and profile_key == "lead_v4":
            effective_wifi = bp.v4_wifi_enabled if v4_wifi_enabled is None else bool(v4_wifi_enabled)
            if not effective_wifi:
                raise ValueError(
                    "Connected over Wi-Fi/TCP — refusing to disable V4 Wi-Fi and drop your session. "
                    "Tick 'Enable / Keep V4 Wi-Fi ON' in Fleet Setup, or switch to USB Serial to turn Wi-Fi off."
                )

        backup_meta = None
        if auto_backup:
            try:
                backup_meta = self.create_backup(label=f"pre_{profile_key}")
            except Exception:
                backup_meta = None

        desired = build_desired_config(
            bp,
            profile_key,
            mode=mode,
            override_long_name=override_long_name,
            override_short_name=override_short_name,
            apply_v4_gps_pins=apply_v4_gps_pins,
            v4_wifi_enabled=v4_wifi_enabled,
            v4_wifi_ssid=v4_wifi_ssid,
            v4_wifi_psk=v4_wifi_psk,
        )
        if not set_admin_key:
            desired["security"]["admin_keys"] = []

        notes: List[str] = []
        if self.transport == "demo" and self.simulator:
            self.simulator.apply_config(desired)
        elif self.iface:
            self._apply_config_to_node(self.iface.localNode, desired, notes, favorite_ids=favorite_node_ids)
        else:
            raise RuntimeError("No radio connected.")

        if self.transport == "tcp" and profile_key == "lead_v4":
            notes.append("Provisioned over Wi-Fi/TCP: Heltec V4 may reboot briefly after committing settings.")

        audit_bp = bp.model_copy(deep=True)
        if profile_key == "lead_v4":
            if v4_wifi_enabled is not None:
                audit_bp.v4_wifi_enabled = bool(v4_wifi_enabled)
            if v4_wifi_ssid and v4_wifi_ssid.strip():
                audit_bp.v4_wifi_ssid = v4_wifi_ssid.strip()

        actual = self.export_current_config()
        audit = audit_node_config(actual, audit_bp, profile_key, mode=mode)
        return {
            "ok": True,
            "profile_key": profile_key,
            "mode": mode or bp.mode,
            "backup": backup_meta,
            "notes": notes,
            "audit": audit,
        }

    def audit(self, profile_key: str, mode: Optional[OperatingMode] = None) -> Dict[str, Any]:
        bp = self.get_blueprint()
        actual = self.export_current_config()
        return audit_node_config(actual, bp, profile_key, mode=mode)

    def mode_switch(
        self,
        target: str,
        mode: OperatingMode,
        preset: Optional[str] = None,
        use_aead: Optional[bool] = None,
        node_ids: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        bp = self.get_blueprint()
        temp_bp = bp.model_copy(deep=True)
        temp_bp.mode = mode
        if preset:
            if mode == "offgrid_secure":
                temp_bp.secure_preset = preset  # type: ignore[assignment]
            else:
                temp_bp.public_preset = preset  # type: ignore[assignment]
        if use_aead is not None:
            temp_bp.use_aead = use_aead

        if self.transport == "demo" and self.simulator:
            targets = [self.simulator.local_node_id] if target == "local" else (node_ids or self.simulator.list_fleet_ids())
            results = [self.simulator.switch_node_mode(nid, mode, temp_bp, preset=preset, use_aead=use_aead) for nid in targets]
            return {"ok": True, "target": target, "mode": mode, "results": results}

        if not self.iface:
            raise RuntimeError("No radio connected.")

        results = []
        active_preset = temp_bp.secure_preset if mode == "offgrid_secure" else temp_bp.public_preset
        if target == "local":
            targets = ["^local"]
        else:
            targets = node_ids or [n["node_id"] for n in self.db.get_nodes()]

        for dest in targets:
            try:
                node = self.iface.localNode if dest == "^local" else self.iface.getNode(dest)
                notes: List[str] = []
                # Minimal delta for LoRa + Ch 1 + Rebroadcast
                patch: Dict[str, Any] = {
                    "lora": {
                        "modem_preset": active_preset,
                        "channel_num": temp_bp.channel_num,
                    },
                    "channels": [
                        {
                            "index": 1,
                            "role": "DISABLED" if mode == "offgrid_secure" else "SECONDARY",
                            "settings": {
                                "name": "" if mode == "offgrid_secure" else temp_bp.public_channel_name[:11],
                                "psk": "" if mode == "offgrid_secure" else (temp_bp.public_psk or "AQ=="),
                                "module_settings": {"position_precision": 0, "is_muted": True},
                            },
                        }
                    ],
                }
                if dest == "^local":
                    self._apply_config_to_node(node, patch, notes)
                else:
                    if not temp_bp.admin_public_key:
                        notes.append("No admin public key set in Blueprint — remote admin may fail without PKI admin key.")
                    self._apply_config_to_node(node, patch, notes)
                results.append({"node_id": dest, "ok": True, "mode": mode, "preset": active_preset, "notes": notes})
            except Exception as exc:
                results.append({"node_id": dest, "ok": False, "error": str(exc)})
        return {"ok": any(r["ok"] for r in results), "target": target, "mode": mode, "results": results}

    def factory_reset(self, wipe_keys: bool = False) -> Dict[str, Any]:
        if self.transport == "demo" and self.simulator:
            res = self.simulator.reset_device(wipe_keys=wipe_keys)
            return {
                "ok": True,
                "message": "Simulated factory reset completed." + (" Keys regenerated." if wipe_keys else " Keys kept."),
                "data": res,
            }
        if not self.iface:
            raise RuntimeError("No radio connected.")
        try:
            self.iface.localNode.factoryReset(full=wipe_keys)
            return {
                "ok": True,
                "message": "Factory reset command sent. Reconnect after reboot and set EU_868 first.",
                "data": {"wipe_keys": wipe_keys},
            }
        except Exception as exc:
            return {
                "ok": False,
                "message": f"Factory reset failed: {exc}. If using protobuf 7.x or nRF52, use flasher.meshtastic.org erase UF2 / Full Erase.",
                "data": {"fallback_url": "https://flasher.meshtastic.org/"},
            }

    # ---------- Active Field Tools ----------

    def send_text(self, text: str, channel: int = 0, destination: str = "^all", want_ack: bool = True) -> Dict[str, Any]:
        if self.transport == "demo" and self.simulator:
            return self.simulator.send_text(text, channel=channel, destination=destination)
        if not self.iface:
            raise RuntimeError("No radio connected.")
        pkt = self.iface.sendText(text, destinationId=destination, wantAck=want_ack, channelIndex=channel)
        local_id = self._read_local_info_from_iface().get("node_id") or "^local"
        row = self.db.log_packet({
            "packet_id": getattr(pkt, "id", ""),
            "from_id": local_id,
            "to_id": destination,
            "channel": channel,
            "portnum": "TEXT_MESSAGE_APP",
            "hop_start": self.get_blueprint().hop_limit,
            "hop_limit": self.get_blueprint().hop_limit,
            "hops_away": 0,
            "summary": text,
            "payload": {"text": text, "tx": True},
        })
        self._emit({"type": "packet", "packet": row})
        return row

    def send_traceroute(self, destination: str, hop_limit: int = 3) -> Dict[str, Any]:
        if self.transport == "demo" and self.simulator:
            return self.simulator.run_traceroute(destination)
        if not self.iface:
            raise RuntimeError("No radio connected.")
        self.iface.sendTraceRoute(dest=destination, hopLimit=hop_limit)
        return {"ok": True, "message": f"Traceroute dispatched to {destination}. Response will appear in Packet Log & Traceroute table."}

    def request_telemetry(self, destination: str = "^local", telemetry_type: str = "device_metrics") -> Dict[str, Any]:
        if self.transport == "demo" and self.simulator:
            return {"ok": True, "message": f"Simulated {telemetry_type} telemetry polled from {destination}."}
        if not self.iface:
            raise RuntimeError("No radio connected.")
        self.iface.sendTelemetry(destinationId=destination, wantResponse=True, telemetryType=telemetry_type)
        return {"ok": True, "message": f"Telemetry request ({telemetry_type}) sent to {destination}."}

    def control_range_test(self, enabled: bool, save: bool, sender_interval: int, clear_on_reboot: bool) -> Dict[str, Any]:
        if self.transport == "demo" and self.simulator:
            return {"ok": True, "state": self.simulator.control_range_test(enabled, save, sender_interval, clear_on_reboot)}
        if not self.iface:
            raise RuntimeError("No radio connected.")
        notes: List[str] = []
        self._apply_config_to_node(self.iface.localNode, {
            "modules": {
                "range_test": {
                    "enabled": enabled,
                    "save": save,
                    "sender": sender_interval,
                    "clear_on_reboot": clear_on_reboot,
                }
            }
        }, notes)
        return {"ok": True, "notes": notes}

    def request_store_forward(self, server_node_id: Optional[str] = None, window_mins: int = 240) -> Dict[str, Any]:
        if self.transport == "demo" and self.simulator:
            pkt = self.db.log_packet({
                "from_id": "!a8f104c2",
                "to_id": self.simulator.local_node_id,
                "channel": 0,
                "portnum": "STORE_FORWARD_APP",
                "snr": 9.25,
                "rssi": -66,
                "summary": f"S&F History Sync OK (0 missed in last {window_mins}m; 14/200 PSRAM records used)",
                "payload": {"window_mins": window_mins, "records_stored": 14, "records_max": 200},
            })
            self._emit({"type": "packet", "packet": pkt})
            return {"ok": True, "message": pkt["summary"]}
        if not self.iface:
            raise RuntimeError("No radio connected.")
        try:
            from meshtastic.protobuf import portnums_pb2, storeforward_pb2

            sf = storeforward_pb2.StoreAndForward()
            sf.rr = storeforward_pb2.StoreAndForward.RequestResponse.CLIENT_HISTORY
            sf.history.window = int(window_mins)
            self.iface.sendData(
                sf,
                destinationId=server_node_id or "^all",
                portNum=portnums_pb2.PortNum.STORE_FORWARD_APP,
                wantAck=True,
            )
            return {"ok": True, "message": f"Store & Forward history request sent ({window_mins}m window)."}
        except Exception as exc:
            return {"ok": False, "message": f"Store & Forward request failed: {exc}"}

    def pull_v4_rangetest_csv(self, host: str = "meshtastic.local", scheme: str = "http", timeout_secs: float = 8.0) -> Dict[str, Any]:
        if self.transport == "demo" and self.simulator:
            csv_text = self.simulator.generate_v4_rangetest_csv()
            source = "v4_wifi_sim"
        else:
            url = f"{scheme}://{host}/rangetest.csv"
            resp = httpx.get(url, timeout=timeout_secs)
            resp.raise_for_status()
            csv_text = resp.text
            source = f"v4_wifi:{host}"

        DEFAULT_LOGS_DIR.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
        out_path = DEFAULT_LOGS_DIR / f"v4_rangetest_{stamp}.csv"
        out_path.write_text(csv_text, encoding="utf-8")

        reader = csv.DictReader(io.StringIO(csv_text))
        imported = 0
        for row in reader:
            try:
                rx_lat = float(row.get("rx lat") or 0)
                rx_lon = float(row.get("rx long") or 0)
                tx_lat = float(row.get("sender lat") or 0) if row.get("sender lat") else None
                tx_lon = float(row.get("sender long") or 0) if row.get("sender long") else None
                if rx_lat == 0 and rx_lon == 0:
                    continue
                self.db.log_range_point({
                    "ts": row.get("time") or utc_now_iso(),
                    "sender_id": row.get("from") or "",
                    "receiver_id": "LEAD-V4",
                    "tx_lat": tx_lat,
                    "tx_lon": tx_lon,
                    "rx_lat": rx_lat,
                    "rx_lon": rx_lon,
                    "snr": float(row["rx snr"]) if row.get("rx snr") else None,
                    "rssi": float(row["rx rssi"]) if row.get("rx rssi") else None,
                    "distance_m": float(row["distance"]) if row.get("distance") else None,
                    "payload": row.get("payload") or "",
                    "source": source,
                })
                imported += 1
            except (ValueError, KeyError):
                continue

        self._emit({"type": "range_points_updated", "count": imported})
        return {"ok": True, "imported": imported, "saved_file": out_path.name}
