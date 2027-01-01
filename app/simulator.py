"""Realistic 5-radio Moroccan Sahara convoy simulator for offline testing & demos."""
from __future__ import annotations

import base64
import copy
import math
import random
import threading
import time
from typing import Any, Callable, Dict, List, Optional

from .database import MeshDatabase, bearing_deg, haversine_m, utc_now_iso
from .profiles import build_desired_config, generate_psk_b64, sahara_starter_profiles
from .models import FleetBlueprint, OperatingMode

# Real Moroccan Sahara expedition corridor: Merzouga (Erg Chebbi) -> Taouz -> Ouzina -> Tafraoute -> Zagora -> M'Hamid -> Erg Chigaga
SAHARA_WAYPOINTS: List[tuple[float, float, float]] = [
    (31.0994, -4.0127, 710.0),   # Merzouga / Erg Chebbi
    (30.9225, -3.9908, 690.0),   # Taouz
    (30.7830, -4.1150, 680.0),   # Ouzina Dunes
    (30.6540, -4.3820, 745.0),   # Ramlia Crossing
    (30.6630, -4.7620, 785.0),   # Tafraoute Sidi Ali
    (30.3324, -5.8384, 725.0),   # Zagora
    (29.8260, -5.7240, 560.0),   # M'Hamid El Ghizlane
    (29.8450, -6.1650, 520.0),   # Erg Chigaga Base
]

DEMO_NODES_META: List[Dict[str, Any]] = [
    {
        "profile_key": "lead_v4",
        "node_id": "!a8f104c2",
        "node_num": 0xA8F104C2,
        "hw_model": "HELTEC_V4",
        "firmware": "2.8.4.518d1da",
        "bat_start": 100.0,
        "volt_start": 13.82,
        "offset_idx": 0.0,
        "lat_jitter": 0.0,
        "lon_jitter": 0.0,
        "ch_util": 6.4,
        "air_tx": 2.3,
    },
    {
        "profile_key": "veh2_t114",
        "node_id": "!b4c219e8",
        "node_num": 0xB4C219E8,
        "hw_model": "HELTEC_MESH_NODE_T114",
        "firmware": "2.8.4.518d1da",
        "bat_start": 91.0,
        "volt_start": 4.11,
        "offset_idx": -0.08,
        "lat_jitter": 0.0022,
        "lon_jitter": -0.0018,
        "ch_util": 5.8,
        "air_tx": 1.9,
    },
    {
        "profile_key": "veh3_t114",
        "node_id": "!c9d3421b",
        "node_num": 0xC9D3421B,
        "hw_model": "HELTEC_MESH_NODE_T114",
        "firmware": "2.8.4.518d1da",
        "bat_start": 84.0,
        "volt_start": 4.03,
        "offset_idx": -0.17,
        "lat_jitter": -0.0031,
        "lon_jitter": 0.0026,
        "ch_util": 6.1,
        "air_tx": 2.1,
    },
    {
        "profile_key": "nav_pocket",
        "node_id": "!d2e478a1",
        "node_num": 0xD2E478A1,
        "hw_model": "HELTEC_MESH_POCKET",
        "firmware": "2.8.4.518d1da",
        "bat_start": 96.0,
        "volt_start": 4.18,
        "offset_idx": 0.0,
        "lat_jitter": 0.00018,
        "lon_jitter": -0.00012,
        "ch_util": 5.1,
        "air_tx": 0.6,
    },
    {
        "profile_key": "scout_tag",
        "node_id": "!e7f5093d",
        "node_num": 0xE7F5093D,
        "hw_model": "RAK_WISMESH_TAG",
        "firmware": "2.8.4.518d1da",
        "bat_start": 74.0,
        "volt_start": 3.92,
        "offset_idx": 0.09,
        "lat_jitter": 0.0045,
        "lon_jitter": 0.0038,
        "ch_util": 4.2,
        "air_tx": 1.1,
    },
]


def _interp_route(progress: float) -> tuple[float, float, float, float]:
    n_seg = len(SAHARA_WAYPOINTS) - 1
    p = max(0.0, min(progress, 0.9999)) * n_seg
    idx = int(p)
    frac = p - idx
    lat1, lon1, alt1 = SAHARA_WAYPOINTS[idx]
    lat2, lon2, alt2 = SAHARA_WAYPOINTS[idx + 1]
    lat = lat1 + (lat2 - lat1) * frac
    lon = lon1 + (lon2 - lon1) * frac
    alt = alt1 + (alt2 - alt1) * frac
    hdg = bearing_deg(lat1, lon1, lat2, lon2)
    return lat, lon, alt, hdg


def _estimate_snr_rssi(distance_m: float, high_power: bool = False) -> tuple[float, float]:
    km = max(0.05, distance_m / 1000.0)
    tx_bonus = 3.5 if high_power else 0.0
    snr = 11.5 - 4.8 * math.log10(km + 0.5) + tx_bonus + random.uniform(-1.4, 1.4)
    snr = max(-17.5, min(14.0, round(snr, 2)))
    rssi = -52.0 - 26.0 * math.log10(km + 0.4) + tx_bonus + random.uniform(-3.0, 3.0)
    rssi = max(-126.0, min(-38.0, round(rssi, 0)))
    return snr, rssi


class SaharaSimulator:
    """In-memory 5-radio fleet simulator feeding SQLite + live event callback."""

    def __init__(
        self,
        db: MeshDatabase,
        blueprint_getter: Callable[[], FleetBlueprint],
        event_cb: Callable[[Dict[str, Any]], None],
    ) -> None:
        self.db = db
        self.get_blueprint = blueprint_getter
        self.emit = event_cb
        self._lock = threading.RLock()
        self._stop_evt = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._progress = 0.22  # Start near Ouzina / Ramlia Dunes
        self._tick_count = 0
        self._local_node_id = "!a8f104c2"
        self._configs: Dict[str, Dict[str, Any]] = {}
        self._node_meta: Dict[str, Dict[str, Any]] = {}
        self._range_test_state: Dict[str, Any] = {
            "enabled": False,
            "save": True,
            "sender_interval": 0,
            "clear_on_reboot": False,
        }
        self._init_nodes()

    def _sim_blueprint(self, bp: FleetBlueprint) -> FleetBlueprint:
        if all(m["profile_key"] in bp.profiles for m in DEMO_NODES_META):
            return bp
        merged = bp.model_copy(deep=True)
        starter = sahara_starter_profiles(bp.region)
        for m in DEMO_NODES_META:
            pkey = m["profile_key"]
            if pkey not in merged.profiles and pkey in starter:
                merged.profiles[pkey] = starter[pkey]
        return merged

    def _init_nodes(self) -> None:
        bp = self._sim_blueprint(self.get_blueprint())
        for m in DEMO_NODES_META:
            pkey = m["profile_key"]
            cfg = build_desired_config(bp, pkey, bp.mode)
            pub_key = generate_psk_b64()
            priv_key = generate_psk_b64()
            cfg["security"]["public_key"] = pub_key
            cfg["security"]["private_key"] = priv_key
            # Deliberately seed 2 realistic 2.8 gotchas on VEH3-T114 so Audit demonstrates catching them
            if pkey == "veh3_t114":
                cfg["modules"]["telemetry"]["device_telemetry_enabled"] = False
                if len(cfg["channels"]) > 1:
                    cfg["channels"][1]["settings"]["module_settings"]["position_precision"] = 15
            self._configs[m["node_id"]] = cfg
            self._node_meta[m["node_id"]] = {
                **m,
                "public_key": pub_key,
                "private_key": priv_key,
                "battery": m["bat_start"],
                "voltage": m["volt_start"],
                "uptime": 7400 + random.randint(0, 3600),
            }

    @property
    def local_node_id(self) -> str:
        return self._local_node_id

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop_evt.clear()
        self._seed_history()
        self._thread = threading.Thread(target=self._loop, daemon=True, name="sahara-sim")
        self._thread.start()

    def stop(self) -> None:
        self._stop_evt.set()
        if self._thread:
            self._thread.join(timeout=2.0)

    def _seed_history(self) -> None:
        """Seed initial historical trail, telemetry, neighbors, traceroute, and messages."""
        if self.db.get_stats()["positions"] >= 10:
            # Refresh nodes into memory cleanly
            for nid, meta in self._node_meta.items():
                cfg = self._configs[nid]
                self.db.upsert_node(
                    {
                        "node_id": nid,
                        "node_num": meta["node_num"],
                        "long_name": cfg["owner"],
                        "short_name": cfg["owner_short"],
                        "hw_model": meta["hw_model"],
                        "firmware": meta["firmware"],
                        "role": cfg["device"]["role"],
                        "is_favorite": nid != self._local_node_id,
                        "public_key": meta["public_key"],
                        "last_heard": time.time(),
                        "battery_level": meta["battery"],
                        "voltage": meta["voltage"],
                        "ch_util": meta["ch_util"],
                        "air_util_tx": meta["air_tx"],
                        "uptime_secs": meta["uptime"],
                    }
                )
            return

        now = time.time()
        lead_lat0, lead_lon0, _, _ = _interp_route(0.22)
        for step in range(12):
            prog = 0.08 + step * (0.14 / 11.0)
            ts = utc_now_iso()
            for m in DEMO_NODES_META:
                nid = m["node_id"]
                meta = self._node_meta[nid]
                cfg = self._configs[nid]
                lat, lon, alt, hdg = _interp_route(prog + m["offset_idx"] * 0.4)
                lat += m["lat_jitter"] * (0.7 + 0.3 * math.sin(step + m["node_num"] % 7))
                lon += m["lon_jitter"] * (0.7 + 0.3 * math.cos(step + m["node_num"] % 5))
                dist = haversine_m(lead_lat0, lead_lon0, lat, lon)
                snr, rssi = (None, None) if nid == self._local_node_id else _estimate_snr_rssi(dist, m["profile_key"] == "lead_v4")
                sats = 0 if m["profile_key"] == "nav_pocket" else random.randint(9, 14)
                speed = 0.0 if m["profile_key"] == "scout_tag" else round(random.uniform(32.0, 58.0), 1)
                self.db.log_position(
                    {
                        "ts": ts,
                        "node_id": nid,
                        "lat": lat,
                        "lon": lon,
                        "alt": round(alt + random.uniform(-6, 12), 1),
                        "speed": speed,
                        "heading": round(hdg, 1),
                        "sats": sats,
                        "snr": snr,
                        "rssi": rssi,
                        "distance_m": round(dist, 1),
                        "source": "phone" if m["profile_key"] == "nav_pocket" else "mesh",
                    }
                )
                if step == 11:
                    self.db.upsert_node(
                        {
                            "node_id": nid,
                            "node_num": meta["node_num"],
                            "long_name": cfg["owner"],
                            "short_name": cfg["owner_short"],
                            "hw_model": meta["hw_model"],
                            "firmware": meta["firmware"],
                            "role": cfg["device"]["role"],
                            "is_favorite": nid != self._local_node_id,
                            "public_key": meta["public_key"],
                            "last_heard": now - random.randint(2, 25),
                            "snr": snr,
                            "rssi": rssi,
                            "hops_away": 0 if nid != "!e7f5093d" else 1,
                            "battery_level": meta["battery"],
                            "voltage": meta["voltage"],
                            "ch_util": meta["ch_util"],
                            "air_util_tx": meta["air_tx"],
                            "uptime_secs": meta["uptime"],
                            "lat": lat,
                            "lon": lon,
                            "alt": round(alt, 1),
                            "speed": speed,
                            "heading": round(hdg, 1),
                            "sats": sats,
                        }
                    )
                    self.db.log_telemetry(
                        {
                            "ts": ts,
                            "node_id": nid,
                            "metric_type": "device_metrics",
                            "battery_level": meta["battery"],
                            "voltage": meta["voltage"],
                            "ch_util": meta["ch_util"],
                            "air_util_tx": meta["air_tx"],
                            "uptime_secs": meta["uptime"],
                            "temperature": 31.4 if m["profile_key"] == "lead_v4" else None,
                            "pressure": 934.2 if m["profile_key"] == "lead_v4" else None,
                            "raw": {"sim": True},
                        }
                    )

        # Seed neighbor SNR graph
        self.db.log_neighbors("!a8f104c2", [
            {"neighbor_id": "!b4c219e8", "snr": 8.25},
            {"neighbor_id": "!c9d3421b", "snr": 2.75},
            {"neighbor_id": "!d2e478a1", "snr": 12.5},
            {"neighbor_id": "!e7f5093d", "snr": -4.25},
        ])
        self.db.log_neighbors("!b4c219e8", [
            {"neighbor_id": "!a8f104c2", "snr": 9.0},
            {"neighbor_id": "!c9d3421b", "snr": 6.5},
            {"neighbor_id": "!e7f5093d", "snr": -2.5},
        ])
        self.db.log_neighbors("!c9d3421b", [
            {"neighbor_id": "!b4c219e8", "snr": 5.75},
            {"neighbor_id": "!a8f104c2", "snr": 1.5},
        ])

        # Seed one initial traceroute
        self.db.log_traceroute({
            "from_id": "!a8f104c2",
            "to_id": "!c9d3421b",
            "route": ["!b4c219e8"],
            "snr_towards": [8.5, 6.25],
            "route_back": ["!b4c219e8"],
            "snr_back": [5.75, 9.0],
        })

        # Seed sample range points
        for i in range(6):
            rlat, rlon, _, _ = _interp_route(0.10 + i * 0.022)
            dist = haversine_m(SAHARA_WAYPOINTS[0][0], SAHARA_WAYPOINTS[0][1], rlat, rlon)
            snr, rssi = _estimate_snr_rssi(dist, high_power=True)
            self.db.log_range_point({
                "sender_id": "!a8f104c2",
                "receiver_id": "!b4c219e8",
                "tx_lat": SAHARA_WAYPOINTS[0][0],
                "tx_lon": SAHARA_WAYPOINTS[0][1],
                "rx_lat": rlat,
                "rx_lon": rlon,
                "snr": snr,
                "rssi": rssi,
                "distance_m": round(dist, 1),
                "payload": f"seq {101 + i}",
                "source": "sim_v4",
            })

        # Seed initial convoy chat messages
        for frm, txt, ch in (
            ("!b4c219e8", "VEH2 clear past Ouzina wadi — soft fesh-fesh on left line.", 0),
            ("!e7f5093d", "TAK_TRACKER PLI beacon active ahead on ridge.", 0),
            ("!a8f104c2", "Copy VEH2. Holding 40 km/h, convoy spacing ~2 km. Store & Forward active.", 0),
        ):
            self.db.log_packet({
                "packet_id": f"{random.randint(100000, 999999):x}",
                "from_id": frm,
                "to_id": "^all",
                "channel": ch,
                "portnum": "TEXT_MESSAGE_APP",
                "snr": 7.5 if frm != "!e7f5093d" else -3.75,
                "rssi": -78 if frm != "!e7f5093d" else -108,
                "hop_start": 3,
                "hop_limit": 3 if frm != "!e7f5093d" else 2,
                "hops_away": 0 if frm != "!e7f5093d" else 1,
                "summary": txt,
                "payload": {"text": txt},
            })

    def _loop(self) -> None:
        while not self._stop_evt.wait(3.5):
            try:
                self._tick()
            except Exception:
                pass

    def _tick(self) -> None:
        with self._lock:
            self._tick_count += 1
            self._progress = (self._progress + 0.0022)
            if self._progress > 0.94:
                self._progress = 0.06
            lead_lat, lead_lon, _, _ = _interp_route(self._progress)

            # Rotate one node update per tick for authentic live radio rhythm
            m = DEMO_NODES_META[self._tick_count % len(DEMO_NODES_META)]
            nid = m["node_id"]
            meta = self._node_meta[nid]
            cfg = self._configs[nid]

            lat, lon, alt, hdg = _interp_route(max(0.0, min(0.99, self._progress + m["offset_idx"] * 0.35)))
            lat += m["lat_jitter"] * (0.8 + 0.25 * math.sin(self._tick_count * 0.3))
            lon += m["lon_jitter"] * (0.8 + 0.25 * math.cos(self._tick_count * 0.3))
            dist = haversine_m(lead_lat, lead_lon, lat, lon)
            snr, rssi = (None, None) if nid == self._local_node_id else _estimate_snr_rssi(dist, m["profile_key"] == "lead_v4")
            hops_away = 0 if dist < 6500 else 1

            # Realistic battery curve
            if m["profile_key"] != "lead_v4":
                meta["battery"] = max(18.0, round(meta["battery"] - (0.04 if m["profile_key"] == "scout_tag" else 0.015), 2))
                meta["voltage"] = round(3.45 + 0.72 * (meta["battery"] / 100.0), 2)
            else:
                meta["voltage"] = round(13.75 + random.uniform(-0.08, 0.14), 2)
            meta["uptime"] += 4
            ch_util = round(max(1.5, min(28.0, m["ch_util"] + random.uniform(-1.3, 1.8))), 1)
            air_tx = round(max(0.3, min(9.4, m["air_tx"] + random.uniform(-0.4, 0.6))), 2)
            sats = 0 if m["profile_key"] == "nav_pocket" else random.randint(9, 14)
            speed = round(random.uniform(3.0, 9.0), 1) if m["profile_key"] == "scout_tag" else round(random.uniform(28.0, 56.0), 1)
            now = time.time()
            ts = utc_now_iso()

            self.db.upsert_node({
                "node_id": nid,
                "node_num": meta["node_num"],
                "long_name": cfg["owner"],
                "short_name": cfg["owner_short"],
                "hw_model": meta["hw_model"],
                "firmware": meta["firmware"],
                "role": cfg["device"]["role"],
                "is_favorite": nid != self._local_node_id,
                "public_key": meta["public_key"],
                "last_heard": now,
                "snr": snr,
                "rssi": rssi,
                "hops_away": hops_away,
                "battery_level": round(meta["battery"], 1),
                "voltage": meta["voltage"],
                "ch_util": ch_util,
                "air_util_tx": air_tx,
                "uptime_secs": meta["uptime"],
                "lat": round(lat, 6),
                "lon": round(lon, 6),
                "alt": round(alt, 1),
                "speed": speed,
                "heading": round(hdg, 1),
                "sats": sats,
            })

            self.db.log_position({
                "ts": ts,
                "node_id": nid,
                "lat": round(lat, 6),
                "lon": round(lon, 6),
                "alt": round(alt, 1),
                "speed": speed,
                "heading": round(hdg, 1),
                "sats": sats,
                "snr": snr,
                "rssi": rssi,
                "distance_m": round(dist, 1),
                "source": "phone" if m["profile_key"] == "nav_pocket" else "mesh",
            })

            if self._tick_count % 2 == 0:
                portnum = "ATAK_PLUGIN" if cfg["device"]["role"] in ("TAK", "TAK_TRACKER") else "POSITION_APP"
                summary = f"PLI {lat:.4f}, {lon:.4f} • {speed:.0f} km/h • {sats} sats"
                pkt = self.db.log_packet({
                    "ts": ts,
                    "rx_time": now,
                    "packet_id": f"{random.randint(0x100000, 0xFFFFFF):x}",
                    "from_id": nid,
                    "to_id": "^all",
                    "channel": 0,
                    "portnum": portnum,
                    "snr": snr,
                    "rssi": rssi,
                    "hop_start": 3,
                    "hop_limit": 3 - hops_away,
                    "hops_away": hops_away,
                    "distance_m": round(dist, 1),
                    "summary": summary,
                    "payload": {"lat": round(lat, 6), "lon": round(lon, 6), "alt": round(alt, 1), "speed": speed, "heading": round(hdg, 1), "sats": sats, "tak_v2_port": 78 if portnum == "ATAK_PLUGIN" else None},
                })
                self.emit({"type": "packet", "packet": pkt})
            else:
                self.db.log_telemetry({
                    "ts": ts,
                    "node_id": nid,
                    "metric_type": "device_metrics",
                    "battery_level": round(meta["battery"], 1),
                    "voltage": meta["voltage"],
                    "ch_util": ch_util,
                    "air_util_tx": air_tx,
                    "uptime_secs": meta["uptime"],
                    "raw": {"ch_util": ch_util, "air_util_tx": air_tx, "battery": meta["battery"]},
                })
                pkt = self.db.log_packet({
                    "ts": ts,
                    "rx_time": now,
                    "packet_id": f"{random.randint(0x100000, 0xFFFFFF):x}",
                    "from_id": nid,
                    "to_id": "^all",
                    "channel": 0,
                    "portnum": "TELEMETRY_APP",
                    "snr": snr,
                    "rssi": rssi,
                    "hop_start": 3,
                    "hop_limit": 3 - hops_away,
                    "hops_away": hops_away,
                    "distance_m": round(dist, 1),
                    "summary": f"Bat {meta['battery']:.0f}% ({meta['voltage']}V) • Ch {ch_util}% • AirTX {air_tx}%",
                    "payload": {"battery_level": round(meta["battery"], 1), "voltage": meta["voltage"], "ch_util": ch_util, "air_util_tx": air_tx},
                })
                self.emit({"type": "packet", "packet": pkt})

            self.emit({"type": "nodes_updated", "node_id": nid})

    # ---------- Control operations matching RadioManager ----------

    def get_local_info(self) -> Dict[str, Any]:
        meta = self._node_meta[self._local_node_id]
        cfg = self._configs[self._local_node_id]
        return {
            "node_id": self._local_node_id,
            "node_num": meta["node_num"],
            "long_name": cfg["owner"],
            "short_name": cfg["owner_short"],
            "hw_model": meta["hw_model"],
            "firmware": meta["firmware"],
            "role": cfg["device"]["role"],
            "public_key": meta["public_key"],
            "range_test": dict(self._range_test_state),
        }

    def export_config(self, node_id: Optional[str] = None) -> Dict[str, Any]:
        nid = node_id or self._local_node_id
        with self._lock:
            return copy.deepcopy(self._configs.get(nid, self._configs[self._local_node_id]))

    def apply_config(self, cfg: Dict[str, Any], node_id: Optional[str] = None) -> Dict[str, Any]:
        nid = node_id or self._local_node_id
        with self._lock:
            current = self._configs.setdefault(nid, {})
            for k, v in cfg.items():
                if k == "security" and isinstance(v, dict):
                    merged_sec = dict(current.get("security") or {})
                    merged_sec.update({sk: sv for sk, sv in v.items() if sk != "admin_keys" or sv})
                    current["security"] = merged_sec
                    if v.get("public_key"):
                        self._node_meta[nid]["public_key"] = v["public_key"]
                elif k == "network" and isinstance(v, dict):
                    merged_net = dict(current.get("network") or {})
                    merged_net.update(v)
                    current["network"] = merged_net
                else:
                    current[k] = copy.deepcopy(v)
            self.db.upsert_node({
                "node_id": nid,
                "long_name": current.get("owner"),
                "short_name": current.get("owner_short"),
                "role": (current.get("device") or {}).get("role"),
                "public_key": (current.get("security") or {}).get("public_key"),
            })
            self.emit({"type": "nodes_updated", "node_id": nid})
            return copy.deepcopy(current)

    def send_text(self, text: str, channel: int = 0, destination: str = "^all") -> Dict[str, Any]:
        pkt = self.db.log_packet({
            "packet_id": f"{random.randint(0x100000, 0xFFFFFF):x}",
            "from_id": self._local_node_id,
            "to_id": destination,
            "channel": channel,
            "portnum": "TEXT_MESSAGE_APP",
            "snr": None,
            "rssi": None,
            "hop_start": 3,
            "hop_limit": 3,
            "hops_away": 0,
            "summary": text,
            "payload": {"text": text, "tx": True},
        })
        self.emit({"type": "packet", "packet": pkt})
        return pkt

    def run_traceroute(self, destination: str) -> Dict[str, Any]:
        if destination in ("!c9d3421b", "!e7f5093d"):
            route = ["!b4c219e8"]
            snr_to = [round(random.uniform(6.5, 9.5), 2), round(random.uniform(2.5, 6.8), 2)]
            snr_bk = [round(random.uniform(2.0, 6.0), 2), round(random.uniform(6.0, 9.0), 2)]
            route_back = ["!b4c219e8"]
        else:
            route = []
            snr_to = [round(random.uniform(4.0, 11.5), 2)]
            route_back = []
            snr_bk = [round(random.uniform(3.5, 11.0), 2)]
        tr = self.db.log_traceroute({
            "from_id": self._local_node_id,
            "to_id": destination,
            "route": route,
            "snr_towards": snr_to,
            "route_back": route_back,
            "snr_back": snr_bk,
        })
        pkt = self.db.log_packet({
            "packet_id": f"{random.randint(0x100000, 0xFFFFFF):x}",
            "from_id": destination,
            "to_id": self._local_node_id,
            "channel": 0,
            "portnum": "TRACEROUTE_APP",
            "snr": snr_bk[-1],
            "rssi": -72,
            "hops_away": len(route_back),
            "summary": f"Traceroute {self._local_node_id} → {destination} ({len(route)} relay)",
            "payload": tr,
        })
        self.emit({"type": "packet", "packet": pkt})
        self.emit({"type": "traceroute", "traceroute": tr})
        return tr

    def generate_v4_rangetest_csv(self) -> str:
        lines = [
            "time,from,sender name,sender lat,sender long,rx lat,rx long,rx elevation,rx snr,distance,rx rssi,payload"
        ]
        lead_lat, lead_lon, _, _ = _interp_route(self._progress)
        for i in range(10):
            prog = max(0.02, self._progress - (9 - i) * 0.018)
            rlat, rlon, ralt, _ = _interp_route(prog)
            dist = haversine_m(lead_lat, lead_lon, rlat, rlon)
            snr, rssi = _estimate_snr_rssi(dist, high_power=True)
            lines.append(
                f"{utc_now_iso()},!a8f104c2,LEAD-V4,{lead_lat:.6f},{lead_lon:.6f},"
                f"{rlat:.6f},{rlon:.6f},{ralt:.1f},{snr:.2f},{dist:.1f},{rssi:.0f},seq {201 + i}"
            )
        return "\n".join(lines) + "\n"

    def control_range_test(self, enabled: bool, save: bool, sender_interval: int, clear_on_reboot: bool) -> Dict[str, Any]:
        self._range_test_state = {
            "enabled": enabled,
            "save": save,
            "sender_interval": sender_interval,
            "clear_on_reboot": clear_on_reboot,
        }
        return dict(self._range_test_state)

    def reset_device(self, wipe_keys: bool) -> Dict[str, Any]:
        with self._lock:
            nid = self._local_node_id
            old_meta = self._node_meta[nid]
            cfg = {
                "owner": "Meshtastic",
                "owner_short": "MSH",
                "lora": {"region": "UNSET", "modem_preset": "LONG_FAST", "channel_num": 0, "hop_limit": 3, "tx_power": 0, "ignore_mqtt": False, "config_ok_to_mqtt": False},
                "device": {"role": "CLIENT", "rebroadcast_mode": "ALL", "node_info_broadcast_secs": 10800, "led_heartbeat_disabled": False},
                "position": {"gps_mode": "ENABLED", "position_flags": 0, "fixed_position": False, "gps_attempt_time": 900},
                "power": {"is_power_saving": False, "on_battery_shutdown_after_secs": 0, "wait_bluetooth_secs": 0, "ls_secs": 0, "min_wake_secs": 0},
                "display": {"screen_on_secs": 60},
                "bluetooth": {"enabled": True, "mode": "FIXED_PIN", "fixed_pin": 123456},
                "security": {
                    "public_key": generate_psk_b64() if wipe_keys else old_meta["public_key"],
                    "private_key": generate_psk_b64() if wipe_keys else old_meta["private_key"],
                    "admin_keys": [],
                },
                "channels": [{"index": 0, "role": "PRIMARY", "settings": {"name": "", "psk": "AQ==", "module_settings": {"position_precision": 13}}}],
                "modules": {"telemetry": {"device_telemetry_enabled": False}, "neighbor_info": {"enabled": False, "transmit_over_lora": False}, "store_forward": {"enabled": False, "is_server": False}},
            }
            old_meta["public_key"] = cfg["security"]["public_key"]
            old_meta["private_key"] = cfg["security"]["private_key"]
            self._configs[nid] = cfg
            return {"wiped_keys": wipe_keys, "node_id": nid, "new_public_key": old_meta["public_key"] if wipe_keys else None}

    def list_fleet_ids(self) -> List[str]:
        return list(self._node_meta.keys())

    def switch_node_mode(self, node_id: str, mode: OperatingMode, bp: FleetBlueprint, preset: Optional[str] = None, use_aead: Optional[bool] = None) -> Dict[str, Any]:
        with self._lock:
            meta = self._node_meta.get(node_id)
            if not meta:
                return {"node_id": node_id, "ok": False, "error": "Unknown node"}
            temp_bp = bp.model_copy(deep=True)
            if preset:
                if mode == "offgrid_secure":
                    temp_bp.secure_preset = preset  # type: ignore[assignment]
                else:
                    temp_bp.public_preset = preset  # type: ignore[assignment]
            if use_aead is not None:
                temp_bp.use_aead = use_aead
            temp_bp = self._sim_blueprint(temp_bp)
            cfg = build_desired_config(temp_bp, meta["profile_key"], mode)
            cfg["security"]["public_key"] = meta["public_key"]
            cfg["security"]["private_key"] = meta["private_key"]
            self._configs[node_id] = cfg
            self.db.upsert_node({"node_id": node_id, "role": cfg["device"]["role"]})
            return {"node_id": node_id, "ok": True, "mode": mode, "preset": cfg["lora"]["modem_preset"], "ack": "Simulated ACK"}
