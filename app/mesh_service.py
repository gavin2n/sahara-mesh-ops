"""Unified Meshtastic RadioManager supporting USB Serial, TCP/Wi-Fi, BLE, and Demo Simulator."""
from __future__ import annotations

import base64
import csv
import functools
import io
import ipaddress
import logging
import os
import re
import socket
import threading
import time
import uuid
from collections import deque
from pathlib import Path
from typing import Any, Callable, Deque, Dict, List, Optional, Sequence, Tuple
from urllib.parse import urlsplit

import httpx
from google.protobuf.json_format import MessageToDict
from pubsub import pub

from .backups import prepare_restore, save_backup
from .database import MeshDatabase, haversine_m, utc_now_iso
from .models import FleetBlueprint, OperatingMode
from .profiles import _same_value, audit_node_config, build_desired_config, diff_config_for_rewrite
from .simulator import SaharaSimulator

# How long to wait for a remote radio to confirm each over-the-air admin request.
_REMOTE_ADMIN_TIMEOUT_SECS = 60.0

_ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")

logger = logging.getLogger(__name__)

# V4 rangetest.csv pull hardening (SSRF mitigation).
_V4_DEFAULT_ALLOWED_HOSTS = ("meshtastic.local",)
_V4_MAX_RESPONSE_BYTES = 5 * 1024 * 1024
_V4_METADATA_IPS = frozenset({ipaddress.ip_address("169.254.169.254"), ipaddress.ip_address("fd00:ec2::254")})


def _v4_allowed_entries() -> set:
    """Hosts/IPs exempt from the private-address check: defaults plus SAHARA_V4_ALLOWED_HOSTS (comma list)."""
    extra = os.environ.get("SAHARA_V4_ALLOWED_HOSTS", "").split(",")
    return {e.strip().lower() for e in (*_V4_DEFAULT_ALLOWED_HOSTS, *extra) if e.strip()}


def _validated_v4_url(scheme: str, host: str) -> str:
    """Return the rangetest.csv URL for an allowed scheme/host, or raise ValueError."""
    scheme = (scheme or "").lower()
    if scheme not in ("http", "https"):
        raise ValueError("Only http and https are allowed for V4 pulls.")
    host = (host or "").strip()
    parts = urlsplit(f"{scheme}://{host}")
    # Reject userinfo, paths, queries and fragments smuggled into the host field.
    if not parts.hostname or parts.netloc != host or parts.username is not None or parts.password is not None:
        raise ValueError(f"Invalid V4 host: {host!r}")
    try:
        infos = socket.getaddrinfo(parts.hostname, parts.port, proto=socket.IPPROTO_TCP)
    except socket.gaierror as exc:
        raise ValueError(f"Cannot resolve V4 host {parts.hostname!r}: {exc}") from exc
    ips = {ipaddress.ip_address(info[4][0].split("%", 1)[0]) for info in infos}
    if ips & _V4_METADATA_IPS:
        raise ValueError("V4 host resolves to a cloud metadata address; refusing.")
    allowed = _v4_allowed_entries()
    if parts.hostname.lower() not in allowed and not any(str(ip) in allowed for ip in ips):
        for ip in ips:
            # not is_global also covers shared/CGNAT space (100.64.0.0/10), which is_private misses.
            if not ip.is_global or ip.is_multicast or ip.is_reserved:
                raise ValueError(
                    f"V4 host {parts.hostname!r} resolves to non-public address {ip}; "
                    "add it to SAHARA_V4_ALLOWED_HOSTS to permit it."
                )
    return f"{scheme}://{parts.netloc}/rangetest.csv"


def _fetch_v4_csv(url: str, timeout_secs: float) -> str:
    """GET the CSV with an overall deadline and a hard response-size cap."""
    deadline = time.monotonic() + timeout_secs
    buf = bytearray()
    with httpx.stream("GET", url, timeout=timeout_secs) as resp:
        resp.raise_for_status()
        for chunk in resp.iter_bytes():
            buf.extend(chunk)
            if len(buf) > _V4_MAX_RESPONSE_BYTES:
                raise ValueError(f"V4 response exceeds {_V4_MAX_RESPONSE_BYTES} bytes.")
            if time.monotonic() > deadline:
                raise TimeoutError(f"V4 pull exceeded {timeout_secs}s.")
    return buf.decode("utf-8", errors="replace")
_SECRET_KEY_TOKENS = ("psk", "privatekey", "adminkey", "passkey", "password", "secret", "fixedpin")

# Quoted values, tolerating escapes and a missing closing quote.
_DQ = r'"(?:\\.|[^"\\])*(?:"|\\?$)'
_SQ = r"'(?:\\.|[^'\\])*(?:'|\\?$)"

# Applied in order to every piece of free text that reaches the ops log.
_SCRUB_RULES: Tuple[Tuple["re.Pattern[str]", str], ...] = (
    # Python bytes reprs (raw SDK / protobuf payloads)
    (re.compile(rf"(?<![A-Za-z0-9_])b(?:{_SQ}|{_DQ})", re.DOTALL), "<bytes-redacted>"),
    # BLE transport hex dumps of any length
    (re.compile(r"((?:FROMRADIO read|TORADIO write):\s*)[0-9a-fA-F]+"), r"\1<hex-redacted>"),
    # Quoted protobuf payload / encrypted fields
    (
        re.compile(
            rf"((?<![A-Za-z0-9_])[\"']?(?:payload|encrypted)[\"']?\s*[:=]\s*)(?:{_DQ}|{_SQ})",
            re.DOTALL,
        ),
        r"\1***",
    ),
    # Named secret fields
    (
        re.compile(
            r"((?:psk|private_?key|admin_?keys?|session_?passkey|password|secret|fixed_?pin)"
            r"[\"']?\s*[:=]\s*)"
            # leave values that are already redacted summaries alone
            r"(?!\*\*\*|\(empty\)|default(?![^\s,}\])])|\[\d+ (?:key|item)\(s\)\]|<(?:bytes|hex|key)-redacted>)"
            rf"(?:{_DQ}|{_SQ}|\[(?:{_DQ}|{_SQ}|[^\]\"'])*\]?|[^\s,}}\])\"']+)",
            re.IGNORECASE | re.DOTALL,
        ),
        r"\1***",
    ),
    # Channel-set share URLs carry the PSK in the fragment
    (re.compile(r"(meshtastic\.org/e/[^#\s]*#)[A-Za-z0-9_\-=+/]+"), r"\1***"),
    # Long contiguous or byte-separated hex
    (re.compile(r"(?<![0-9A-Fa-f])[0-9A-Fa-f]{32,}(?![0-9A-Fa-f])"), "<hex-redacted>"),
    (
        re.compile(
            r"(?<![0-9A-Fa-f])(?:(?:0x)?[0-9A-Fa-f]{2}(?:\s*,\s*|[\s:\-])){15,}"
            r"(?:0x)?[0-9A-Fa-f]{2}(?![0-9A-Fa-f])"
        ),
        "<hex-redacted>",
    ),
    # Standalone base64 encodings of 16- or 32-byte keys
    (
        re.compile(
            r"(?<![A-Za-z0-9+/_\-])(?:[A-Za-z0-9+/_\-]{43}=|[A-Za-z0-9+/_\-]{22}==)(?![A-Za-z0-9+/_\-=])"
        ),
        "<key-redacted>",
    ),
)

# Modules supported directly by meshtastic-2.7.11 Node.writeConfig()
_SDK_WRITE_CONFIG_MODULES = {
    "mqtt",
    "serial",
    "external_notification",
    "store_forward",
    "range_test",
    "telemetry",
    "canned_message",
    "audio",
    "remote_hardware",
    "neighbor_info",
    "detection_sensor",
    "ambient_lighting",
    "paxcounter",
    "traffic_management",
}


def _scrub_inline_secrets(text: str) -> str:
    for pattern, replacement in _SCRUB_RULES:
        text = pattern.sub(replacement, text)
    return text


def _is_secret_key(key: str) -> bool:
    normalized = key.lower().replace("_", "").replace("-", "")
    return any(tok in normalized for tok in _SECRET_KEY_TOKENS)


def _redact_secret_fields(value: Any) -> Any:
    """Return a redacted copy; the input (shared with the SDK) is never modified."""
    if isinstance(value, dict):
        return {k: "***" if _is_secret_key(str(k)) else _redact_secret_fields(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_redact_secret_fields(v) for v in value]
    return value


def _sanitize_packet_payload(portnum: str, decoded: Dict[str, Any]) -> Dict[str, Any]:
    """Copy of a decoded packet that is safe to persist to SQLite / JSONL."""
    data = dict(decoded)
    if portnum in ("ADMIN_APP", "6") or "admin" in data:
        if "payload" in data:
            payload = data["payload"]
            size = f" {len(payload)}B" if isinstance(payload, (bytes, bytearray)) else ""
            data["payload"] = f"<redacted{size}>"
        admin = data.get("admin")
        if isinstance(admin, dict):
            data["admin"] = {k: "<redacted>" if k == "raw" else v for k, v in admin.items()}
        elif admin is not None:
            data["admin"] = "<redacted>"
    return _redact_secret_fields(data)


def _redact_value(key: str, value: Any) -> str:
    lk = key.lower()
    if isinstance(value, list):
        if "key" in lk:
            return f"[{len(value)} key(s)]"
        return f"[{len(value)} item(s)]"
    if _is_secret_key(key):
        if value is None or value == "" or value == b"":
            return "(empty)"
        if isinstance(value, (bytes, bytearray)):
            return f"*** ({len(value)}B)"
        s = str(value)
        if s.lower() == "default":
            return "default"
        try:
            raw = base64.b64decode(s, validate=True)
            if len(raw) in (1, 16, 32):
                return f"*** ({len(raw)}B)"
        except Exception:
            pass
        return "*** (set)"
    if isinstance(value, (bytes, bytearray)):
        return f"<{len(value)}B>"
    return str(value)


def _summarize_fields(mapping: Dict[str, Any]) -> str:
    parts = [f"{k}={_redact_value(k, v)}" for k, v in mapping.items()]
    return ", ".join(parts)


_ATAK_SKIP_TOKENS = {"GROUP", "ATAK", "COT", "DIR5", "NULL", "TRUE", "FALSE", "NONE"}


def _summarize_atak_packet(portnum: str, decoded: Dict[str, Any]) -> str:
    """Produce a readable summary with byte count and best-effort callsign hint for TAK V1/V2 packets."""
    raw = decoded.get("payload")
    if isinstance(raw, (bytes, bytearray)):
        data = bytes(raw)
    elif isinstance(raw, str):
        try:
            data = bytes.fromhex(raw)
        except ValueError:
            data = raw.encode("utf-8", errors="ignore")
    else:
        data = b""

    label = "TAK V2" if "V2" in portnum else "TAK"
    if not data:
        return label

    ascii_str = "".join(chr(b) if 32 <= b < 127 else " " for b in data)
    candidates = re.findall(r"[A-Za-z][A-Za-z0-9_-]{2,11}", ascii_str)
    hint = ""
    for tok in candidates:
        up = tok.upper()
        if up in _ATAK_SKIP_TOKENS:
            continue
        if up.startswith("SC") and len(tok) <= 6:
            hint = tok
            break
        if any(c.isalpha() for c in tok) and not tok.startswith(("0x", "74e")):
            # Prefer clean uppercase callsigns or hyphenated labels
            if tok.isupper() or "-" in tok:
                hint = tok
                break
            if not hint:
                hint = tok
    if hint:
        return f"{label} • {hint} ({len(data)} B)"
    return f"{label} ({len(data)} B)"


def _write_module_config(node: Any, m_name: str) -> None:
    """Write a moduleConfig section safely without hitting SDK our_exit() for 2.8 'tak'."""
    if m_name in _SDK_WRITE_CONFIG_MODULES:
        node.writeConfig(m_name)
        return
    from meshtastic.protobuf import admin_pb2

    p = admin_pb2.AdminMessage()
    if not hasattr(p.set_module_config, m_name):
        raise ValueError(f"Module '{m_name}' is not supported by installed meshtastic protobuf wheel.")
    if hasattr(node, "ensureSessionKey"):
        node.ensureSessionKey()
    getattr(p.set_module_config, m_name).CopyFrom(getattr(node.moduleConfig, m_name))
    iface = getattr(node, "iface", None)
    local_node = getattr(iface, "localNode", None) if iface else None
    on_resp = None if (node is local_node or local_node is None) else getattr(node, "onAckNak", None)
    node._sendAdmin(p, onResponse=on_resp)


class _OpsLogStream:
    """Line-buffered writable stream passed as debugOut to Meshtastic Serial/TCP interfaces."""

    def __init__(self, log_fn: Callable[..., Any]) -> None:
        self._log_fn = log_fn
        self._buf = ""

    def write(self, data: Any) -> int:
        if not data:
            return 0
        text = data.decode("utf-8", errors="replace") if isinstance(data, (bytes, bytearray)) else str(data)
        self._buf += text
        while "\n" in self._buf:
            line, self._buf = self._buf.split("\n", 1)
            clean = _scrub_inline_secrets(_ANSI_RE.sub("", line).strip())
            if clean:
                self._log_fn("debug", "radio", clean, verbose=True)
        return len(text)

    def flush(self) -> None:
        clean = _scrub_inline_secrets(_ANSI_RE.sub("", self._buf).strip())
        self._buf = ""
        if clean:
            self._log_fn("debug", "radio", clean, verbose=True)

    def isatty(self) -> bool:
        return False


class _MeshtasticLoggingHandler(logging.Handler):
    """Forwards Meshtastic Python SDK log records to RadioManager's ops debug log."""

    def __init__(self, log_fn: Callable[..., Any]) -> None:
        super().__init__(level=logging.DEBUG)
        self._log_fn = log_fn

    def emit(self, record: logging.LogRecord) -> None:
        try:
            msg = _scrub_inline_secrets(_ANSI_RE.sub("", record.getMessage()).strip())
            if not msg:
                return
            if record.levelno >= logging.ERROR:
                lvl = "error"
            elif record.levelno >= logging.WARNING:
                lvl = "warn"
            elif record.levelno >= logging.INFO:
                lvl = "info"
            else:
                lvl = "debug"
            self._log_fn(lvl, "sdk", msg, verbose=(record.levelno < logging.INFO))
        except Exception:
            pass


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


def _module_dict(msg: Any) -> Dict[str, Any]:
    """Serialize a protobuf message keeping explicit False/0/default values (needed for backups)."""
    try:
        out = MessageToDict(msg, preserving_proto_field_name=True, always_print_fields_with_no_presence=True)
    except TypeError:  # older protobuf without always_print_fields_with_no_presence
        out = MessageToDict(msg, preserving_proto_field_name=True, including_default_value_fields=True)
    # Fields with explicit presence (proto3 optional) are still omitted when unset; add them back.
    for field in msg.DESCRIPTOR.fields:
        if field.name in out or field.label == field.LABEL_REPEATED or field.message_type is not None:
            continue
        value = getattr(msg, field.name)
        if field.enum_type is not None:
            enum_val = field.enum_type.values_by_number.get(int(value))
            value = enum_val.name if enum_val else int(value)
        elif isinstance(value, (bytes, bytearray)):
            value = base64.b64encode(bytes(value)).decode("ascii")
        out[field.name] = value
    return out


def _restore_mismatches(want: Dict[str, Any], got: Dict[str, Any]) -> List[str]:
    """Sections of a restored snapshot that differ on read-back, checking every restored value."""

    def differs(w: Dict[str, Any], g: Dict[str, Any]) -> bool:
        # An empty admin key list is never written, so there is nothing to verify for it.
        return any(k in g and not (k == "admin_keys" and not v) and not _same_value(v, g[k]) for k, v in w.items())

    bad = set(diff_config_for_rewrite(want, got))
    for section, values in want.items():
        if not isinstance(values, dict):
            continue
        got_sec = got.get(section) or {}
        if section == "modules":
            if any(isinstance(v, dict) and differs(v, got_sec.get(m) or {}) for m, v in values.items()):
                bad.add(section)
        elif differs(values, got_sec):
            bad.add(section)
    return sorted(bad)


def _enum_name(enum_cls: Any, number: Any) -> str:
    try:
        return enum_cls.Name(int(number))
    except Exception:
        return str(number)


def _b64_bytes(val: Any) -> str:
    if isinstance(val, (bytes, bytearray)):
        return base64.b64encode(val).decode("ascii")
    return str(val or "")


def _idle_ops_state() -> Dict[str, Any]:
    return {
        "active": False,
        "op_id": "",
        "operation": "",
        "title": "Idle — ready for radio operations",
        "stage": "idle",
        "step": 0,
        "total_steps": 0,
        "percent": 0,
        "status": "idle",
        "started_at": None,
        "finished_at": None,
        "duration_ms": 0,
        "steps": [],
    }


def _connection_error_hint(transport: str, exc: Exception) -> str:
    msg = str(exc).lower()
    if transport == "serial":
        if "permission" in msg or "access is denied" in msg or "busy" in msg or "resource" in msg:
            return "Hint: COM port appears busy — close Meshtastic Web, PuTTY, Cura, or another serial monitor and retry."
        if "could not open port" in msg or "no such file" in msg:
            return "Hint: Check USB data cable (not charge-only) and press Scan to refresh COM ports."
    elif transport == "tcp":
        if "refused" in msg or "timed out" in msg or "unreachable" in msg or "4403" in msg:
            return "Hint: Verify V4 is on the same 2.4 GHz network/Windows Hotspot, IP is correct, and no other TCP client holds port 4403."
    elif transport == "ble":
        return "Hint: Ensure Windows Bluetooth is ON, radio is nearby, and BLE isn't blocked by Wi-Fi being enabled on ESP32-S3."
    return ""


class RadioBusyError(RuntimeError):
    """Another mutually exclusive radio operation is still running."""


def _exclusive_radio_op(fn:Callable[..., Any]) -> Callable[..., Any]:
    """Refuse to start a mutually exclusive radio operation while another one is still running."""

    @functools.wraps(fn)
    def wrapper(self: "RadioManager", *args: Any, **kwargs: Any) -> Any:
        if not self._radio_op_lock.acquire(blocking=False):
            raise RadioBusyError(
                f"Radio busy:cannot start {fn.__name__} while another radio operation is running. "
                "Wait for it to finish and try again."
            )
        try:
            return fn(self, *args, **kwargs)
        finally:
            self._radio_op_lock.release()

    return wrapper


class RadioManager:
    """Manages active Meshtastic transport (Serial / TCP / BLE / Demo) and logging."""

    def __init__(
        self,
        db: MeshDatabase,
        blueprint_getter: Callable[[], FleetBlueprint],
        event_cb: Optional[Callable[[Dict[str, Any]], None]] = None,
        backups_dir: Optional[Path] = None,
        demo_db: Optional[MeshDatabase] = None,
    ) -> None:
        self.live_db = db
        self.demo_db = demo_db
        self.get_blueprint = blueprint_getter
        self._event_cb = event_cb or (lambda _evt: None)
        self.backups_dir = backups_dir
        # Lock order: _conn_lock (serializes connect/disconnect), then _lock (short state access only).
        self._conn_lock = threading.RLock()
        self._lock = threading.RLock()
        self._ops_lock = threading.RLock()
        # Held for the whole of provision / restore / disconnect / mode_switch; see _exclusive_radio_op.
        self._radio_op_lock = threading.RLock()
        self._ops_logs: Deque[Dict[str, Any]] = deque(maxlen=500)
        self._ops_seq: int = 0
        self._ops_state: Dict[str, Any] = _idle_ops_state()
        self._ops_start_mono: float = 0.0
        self._step_start_mono: Dict[str, float] = {}
        self._sdk_handler: Optional[_MeshtasticLoggingHandler] = None
        self._prev_sdk_log_level: Optional[int] = None
        self._radio_debug_stream: Optional[_OpsLogStream] = None
        self.transport: str = "disconnected"
        self.connection_target: str = ""
        self.connected_at: Optional[str] = None
        self.iface: Any = None
        self.simulator: Optional[SaharaSimulator] = None
        self._subscribed = False
        self._last_error: str = ""
        # Count of inbound packets that failed processing (logged with context in _on_receive).
        self.packet_errors: int = 0
        # Set by the SDK's connection.lost event; cleared by a new established link.
        self._link_lost: bool = False
        # Routing NAKs (e.g. PKI_SEND_FAIL_PUBLIC_KEY, RATE_LIMIT_EXCEEDED) returned for our admin writes
        self._nak_events: Deque[Dict[str, Any]] = deque(maxlen=200)

    @property
    def db(self) -> MeshDatabase:
        """The database for the active transport; demo traffic never shares the real logs."""
        if self.transport == "demo" and self.demo_db is not None:
            return self.demo_db
        return self.live_db

    def set_event_callback(self, cb: Callable[[Dict[str, Any]], None]) -> None:
        self._event_cb = cb

    def _emit(self, evt: Dict[str, Any]) -> None:
        try:
            self._event_cb(evt)
        except Exception:
            pass

    # ---------- Live Operation Progress & Debug Log Buffer ----------

    def log_op(
        self,
        level: str,
        stage: str,
        message: str,
        detail: str = "",
        verbose: bool = False,
    ) -> Dict[str, Any]:
        # Scrub before truncating: a cut-off key would no longer match the patterns.
        message = _scrub_inline_secrets(str(message))[:400]
        detail = _scrub_inline_secrets(str(detail))[:500] if detail else ""
        with self._ops_lock:
            self._ops_seq += 1
            entry = {
                "seq": self._ops_seq,
                "ts": utc_now_iso(),
                "level": level,  # info | ok | warn | error | debug
                "stage": stage,
                "message": message,
                "detail": detail,
                "verbose": bool(verbose),
            }
            self._ops_logs.append(entry)
        self._emit({"type": "ops_log", "entry": entry})
        return entry

    def get_ops_state(self) -> Dict[str, Any]:
        with self._ops_lock:
            st = dict(self._ops_state)
            st["steps"] = [dict(s) for s in self._ops_state.get("steps", [])]
            if st.get("active") and self._ops_start_mono > 0:
                st["duration_ms"] = int((time.monotonic() - self._ops_start_mono) * 1000)
            return st

    def get_ops_log(self, limit: int = 250, include_verbose: bool = True) -> List[Dict[str, Any]]:
        with self._ops_lock:
            items = list(self._ops_logs)
        if not include_verbose:
            items = [e for e in items if not e.get("verbose")]
        return items[-max(1, limit):]

    def format_ops_log_text(self) -> str:
        with self._ops_lock:
            items = list(self._ops_logs)
        lines = []
        for e in items:
            t = e.get("ts", "")
            lvl = e.get("level", "info").upper().ljust(5)
            stg = e.get("stage", "ops")
            msg = e.get("message", "")
            det = f" | {e['detail']}" if e.get("detail") else ""
            lines.append(f"[{t}] {lvl} [{stg}] {msg}{det}")
        return ("\n".join(lines) + "\n") if lines else "# No operations logged yet.\n"

    def clear_ops_log(self) -> None:
        with self._ops_lock:
            self._ops_logs.clear()
            if not self._ops_state.get("active"):
                self._ops_state = _idle_ops_state()
        self._emit({"type": "ops_progress", "progress": self.get_ops_state()})

    def _begin_op(self, operation: str, title: str, step_defs: Sequence[Tuple[str, str]]) -> str:
        op_id = uuid.uuid4().hex[:8]
        self._ops_start_mono = time.monotonic()
        self._step_start_mono.clear()
        steps = [
            {"key": k, "label": lbl, "status": "pending", "detail": "", "duration_ms": 0}
            for k, lbl in step_defs
        ]
        with self._ops_lock:
            self._ops_state = {
                "active": True,
                "op_id": op_id,
                "operation": operation,
                "title": title,
                "stage": step_defs[0][0] if step_defs else "start",
                "step": 0,
                "total_steps": len(steps),
                "percent": 2,
                "status": "running",
                "started_at": utc_now_iso(),
                "finished_at": None,
                "duration_ms": 0,
                "steps": steps,
            }
        self._emit({"type": "ops_progress", "progress": self.get_ops_state()})
        self.log_op("info", operation, f"▶ {title} ({len(steps)} steps)")
        return op_id

    def _step_start(self, key: str, detail: str = "") -> None:
        label = key
        with self._ops_lock:
            self._step_start_mono[key] = time.monotonic()
            steps = self._ops_state.get("steps", [])
            for idx, s in enumerate(steps):
                if s["key"] == key:
                    s["status"] = "running"
                    if detail:
                        s["detail"] = detail
                    label = s["label"]
                    self._ops_state["stage"] = key
                    self._ops_state["step"] = idx + 1
                    total = max(1, len(steps))
                    done_cnt = sum(1 for x in steps if x["status"] in ("done", "warn", "error", "skipped"))
                    self._ops_state["percent"] = min(98, max(2, int(((done_cnt + 0.35) / total) * 100)))
                    break
        self._emit({"type": "ops_progress", "progress": self.get_ops_state()})
        self.log_op("info", key, label, detail=detail)

    def _step_done(self, key: str, status: str = "done", detail: str = "") -> None:
        label = key
        dur = 0
        with self._ops_lock:
            t0 = self._step_start_mono.pop(key, None)
            if t0 is not None:
                dur = int((time.monotonic() - t0) * 1000)
            steps = self._ops_state.get("steps", [])
            for s in steps:
                if s["key"] == key:
                    s["status"] = status
                    s["duration_ms"] = dur
                    if detail:
                        s["detail"] = detail
                    label = s["label"]
                    break
            total = max(1, len(steps))
            done_cnt = sum(1 for x in steps if x["status"] in ("done", "warn", "error", "skipped"))
            self._ops_state["percent"] = min(100, int((done_cnt / total) * 100))
        self._emit({"type": "ops_progress", "progress": self.get_ops_state()})
        lvl = "ok" if status == "done" else ("warn" if status == "warn" else ("error" if status == "error" else "debug"))
        suffix = f" ({dur} ms)" if dur > 0 else ""
        self.log_op(lvl, key, f"{label} — {status.upper()}{suffix}", detail=detail, verbose=(status == "skipped"))

    def _finish_op(self, status: str = "success", summary: str = "") -> None:
        dur = int((time.monotonic() - self._ops_start_mono) * 1000) if self._ops_start_mono > 0 else 0
        with self._ops_lock:
            self._ops_state["active"] = False
            self._ops_state["status"] = status
            self._ops_state["finished_at"] = utc_now_iso()
            self._ops_state["duration_ms"] = dur
            if status in ("success", "warn"):
                self._ops_state["percent"] = 100
        self._emit({"type": "ops_progress", "progress": self.get_ops_state()})
        lvl = "ok" if status == "success" else ("warn" if status == "warn" else "error")
        msg = summary or f"Operation finished: {status.upper()}"
        self.log_op(lvl, self._ops_state.get("operation") or "ops", f"{msg} ({dur / 1000.0:.2f}s)")

    def _attach_sdk_logging(self) -> None:
        if self._sdk_handler is not None:
            return
        logger = logging.getLogger("meshtastic")
        self._prev_sdk_log_level = logger.level
        handler = _MeshtasticLoggingHandler(self.log_op)
        logger.addHandler(handler)
        if logger.level == logging.NOTSET or logger.level > logging.DEBUG:
            logger.setLevel(logging.DEBUG)
        self._sdk_handler = handler

    def _detach_sdk_logging(self) -> None:
        if self._sdk_handler is None:
            return
        logger = logging.getLogger("meshtastic")
        try:
            logger.removeHandler(self._sdk_handler)
        except Exception:
            pass
        if self._prev_sdk_log_level is not None:
            logger.setLevel(self._prev_sdk_log_level)
        self._sdk_handler = None
        self._prev_sdk_log_level = None

    def _ensure_pubsub(self) -> None:
        if self._subscribed:
            return
        pub.subscribe(self._on_receive, "meshtastic.receive")
        pub.subscribe(self._on_node_updated, "meshtastic.node.updated")
        pub.subscribe(self._on_conn_established, "meshtastic.connection.established")
        pub.subscribe(self._on_conn_lost, "meshtastic.connection.lost")
        self._subscribed = True

    def _link_up(self) -> bool:
        """False once the SDK reported the link lost, or the interface is gone or closed."""
        if self.transport == "disconnected" or self._link_lost:
            return False
        if self.transport == "demo":
            return self.simulator is not None
        if self.iface is None:
            return False
        ev = getattr(self.iface, "isConnected", None)
        return not (ev is not None and hasattr(ev, "is_set") and not ev.is_set())

    def status(self) -> Dict[str, Any]:
        with self._lock:
            local_info: Dict[str, Any] = {}
            if self.transport == "demo" and self.simulator:
                local_info = self.simulator.get_local_info()
            elif self.iface is not None:
                local_info = self._read_local_info_from_iface()
            if local_info:
                from .device_catalog import detect_hardware_class

                local_info["detected_hardware_class"] = detect_hardware_class(local_info.get("hw_model") or "")
            return {
                "connected": self._link_up(),
                "transport": self.transport,
                "target": self.connection_target,
                "connected_at": self.connected_at,
                "last_error": self._last_error,
                "packet_errors": self.packet_errors,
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
        # _conn_lock only: slow radio I/O must not hold _lock, which status() needs.
        with self._conn_lock:
            self.disconnect(silent=True)
            with self._lock:
                self._last_error = ""
            target_label = (
                "5-Radio Convoy Demo Simulator"
                if transport == "demo"
                else (port or "auto-serial" if transport == "serial" else (f"{host}:{tcp_port}" if transport == "tcp" else (ble_address or "auto-ble")))
            )
            self._begin_op(
                "connect",
                f"Connecting via {transport.upper()} ({target_label})",
                [
                    ("open", "Open Link"),
                    ("handshake", "Handshake & NodeDB"),
                    ("ready", "Ready"),
                ],
            )
            if transport == "demo":
                self._step_start("open", "Starting 5-radio convoy demo simulator")
                if self.demo_db is None:
                    err_msg = "Demo mode needs a separate demo database."
                    self._step_done("open", "error", err_msg)
                    self._finish_op("error", f"Connect failed: {err_msg}")
                    raise RuntimeError(err_msg)
                simulator = SaharaSimulator(self.demo_db, self.get_blueprint, self._emit)
                simulator.start()
                self._step_done("open", "done", "Simulator thread started")
                self._step_start("handshake", "Seeding convoy demo fleet")
                with self._lock:
                    self.simulator = simulator
                    self.transport = "demo"
                    self.connection_target = target_label
                    self.connected_at = utc_now_iso()
                self._step_done("handshake", "done", "5 demo radios online")
                self._step_start("ready", "Reading local node metadata")
                st = self.status()
                local_id = (st.get("local_node") or {}).get("node_id") or ""
                self._step_done("ready", "done", f"Local node {local_id}")
                self._finish_op("success", f"Connected to {target_label}")
                self._emit({"type": "connection", "status": st})
                return st

            self._ensure_pubsub()
            self._attach_sdk_logging()
            debug_stream = _OpsLogStream(self.log_op)
            with self._lock:
                self._radio_debug_stream = debug_stream
            iface: Any = None
            try:
                self._step_start("open", f"Opening {transport.upper()} target {target_label}")
                if transport == "serial":
                    from meshtastic.serial_interface import SerialInterface

                    iface = SerialInterface(devPath=port, debugOut=debug_stream) if port else SerialInterface(debugOut=debug_stream)
                    target = port or "auto-serial"
                elif transport == "tcp":
                    if not host:
                        raise ValueError("Host/IP required for TCP/Wi-Fi connection.")
                    from meshtastic.tcp_interface import TCPInterface

                    iface = TCPInterface(hostname=host, portNumber=tcp_port, debugOut=debug_stream)
                    target = f"{host}:{tcp_port}"
                elif transport == "ble":
                    from meshtastic.ble_interface import BLEInterface

                    iface = BLEInterface(address=ble_address) if ble_address else BLEInterface(None)
                    target = ble_address or "auto-ble"
                else:
                    raise ValueError(f"Unsupported transport: {transport}")

                self._verify_link(iface, auto_serial=transport == "serial" and not port)
                with self._lock:
                    self.iface = iface
                    self.transport = transport
                    self.connection_target = target
                    self.connected_at = utc_now_iso()

                self._step_done("open", "done", f"Opened {target}")
                self._step_start("handshake", "Syncing NodeDB & device config from radio")
                self._sync_nodedb_from_iface()
                node_cnt = len(getattr(self.iface, "nodes", None) or {})
                self._step_done("handshake", "done", f"Synced {node_cnt} node(s)")

                self._step_start("ready", "Reading local node identity")
                st = self.status()
                ln = st.get("local_node") or {}
                self._step_done(
                    "ready",
                    "done",
                    f"{ln.get('long_name') or ln.get('node_id') or 'connected'} • {ln.get('hw_model') or 'hw?'} • fw {ln.get('firmware') or '?'}",
                )
                self._finish_op("success", f"Connected to {self.connection_target}")
                self._emit({"type": "connection", "status": st})
                return st
            except (Exception, SystemExit) as exc:
                # The SDK calls sys.exit() on some failures; that must never take the server down.
                error: BaseException = exc
                if isinstance(exc, SystemExit):
                    if transport == "serial" and not port:
                        error = RuntimeError(
                            "Automatic port selection failed: multiple serial ports may be present. "
                            "Select a specific port and connect again."
                        )
                    else:
                        error = RuntimeError(f"The Meshtastic SDK aborted the connection (exit code {exc.code}).")
                hint = _connection_error_hint(transport, error)
                self._step_done("open", "error", str(error))
                if hint:
                    self.log_op("warn", "connect", hint)
                self._finish_op("error", f"Connect failed: {error}")
                for link in {id(i): i for i in (iface, self.iface) if i is not None}.values():
                    try:
                        link.close()
                    except (Exception, SystemExit):
                        pass
                with self._lock:
                    self.iface = None
                    self.transport = "disconnected"
                    self.connection_target = ""
                    self.connected_at = None
                    self._last_error = str(error)
                    self._radio_debug_stream = None
                debug_stream.flush()
                self._detach_sdk_logging()
                if error is exc:
                    raise
                raise error from exc

    @staticmethod
    def _verify_link(iface: Any, auto_serial: bool) -> None:
        """Raise unless a radio actually answered: the SDK can return a half-built interface."""
        connected = getattr(iface, "isConnected", None)
        if connected is not None and connected.is_set() and getattr(iface, "myInfo", None) is not None:
            return
        if auto_serial:
            raise RuntimeError("No Meshtastic radio was detected. Connect a radio or select a port.")
        raise RuntimeError("The radio did not respond.")

    @_exclusive_radio_op
    def disconnect(self, silent: bool = False) -> None:
        with self._conn_lock:
            with self._lock:
                was_connected = self.transport != "disconnected"
                old_target = self.connection_target
                simulator, self.simulator = self.simulator, None
                iface, self.iface = self.iface, None
                debug_stream, self._radio_debug_stream = self._radio_debug_stream, None
                self.transport = "disconnected"
                self.connection_target = ""
                self.connected_at = None
                self._link_lost = False
            # Outside _lock: SDK reader callbacks call status() while close() joins them.
            if simulator:
                simulator.stop()
            if iface:
                try:
                    iface.close()
                except Exception:
                    pass
            if debug_stream:
                try:
                    debug_stream.flush()
                except Exception:
                    pass
            self._detach_sdk_logging()
            if was_connected and not silent:
                self.log_op("info", "disconnect", f"Disconnected from {old_target or 'radio'}")
            self._emit({"type": "connection", "status": self.status()})

    # ---------- PubSub callbacks (hardware mode) ----------

    def _on_conn_established(self, interface: Any = None, topic: Any = pub.AUTO_TOPIC) -> None:
        with self._lock:
            self._link_lost = False
        self.log_op("ok", "radio", "Meshtastic connection.established event received")
        self._sync_nodedb_from_iface()
        self._emit({"type": "connection", "status": self.status()})

    def _on_conn_lost(self, interface: Any = None, topic: Any = pub.AUTO_TOPIC) -> None:
        with self._lock:
            # The SDK delivers this asynchronously, so a closed (replaced) interface can report late.
            if interface is not None and interface is not self.iface:
                return
            self._link_lost = True
            self._last_error = "Radio connection lost"
        self.log_op("warn", "radio", "Meshtastic connection.lost event received (radio may be rebooting or unplugged)")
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
            if portnum == "ROUTING_APP":
                # The SDK silently drops NAKs for local admin writes; surface them so a write that the
                # radio refused can never masquerade as a success.
                nak = str((decoded.get("routing") or {}).get("errorReason") or "NONE")
                if nak != "NONE":
                    req_id = decoded.get("requestId") or packet.get("requestId")
                    self._nak_events.append({"ts": time.time(), "error": nak, "request_id": req_id})
                    self.log_op(
                        "warn",
                        "nak",
                        f"Radio REFUSED a request: {nak}",
                        detail=f"request_id={req_id} (a config write may not have been applied)",
                    )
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
            from_coords = self.live_db.get_node_coords(from_id)
            local_coords = self.live_db.get_node_coords(local_id) if local_id else None
            if from_coords and local_coords and from_id != local_id:
                distance_m = round(haversine_m(local_coords[0], local_coords[1], from_coords[0], from_coords[1]), 1)

            summary = ""
            payload_obj: Dict[str, Any] = _sanitize_packet_payload(portnum, decoded)
            if "text" in decoded:
                summary = str(decoded["text"])
            elif "position" in decoded:
                pos = decoded["position"]
                lat = pos.get("latitude")
                lon = pos.get("longitude")
                if lat is not None and lon is not None:
                    if local_coords and from_id != local_id:
                        distance_m = round(haversine_m(local_coords[0], local_coords[1], float(lat), float(lon)), 1)
                    self.live_db.log_position({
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
                    self.live_db.upsert_node({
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
                self.live_db.log_telemetry({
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
                    self.live_db.upsert_node({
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
                self.live_db.log_neighbors(from_id, nbs)
                summary = f"NeighborInfo ({len(nbs)} links)"
            elif "traceroute" in decoded:
                tr = decoded["traceroute"]
                route = [f"!{int(x):08x}" for x in (tr.get("route") or [])]
                route_back = [f"!{int(x):08x}" for x in (tr.get("routeBack") or [])]
                snr_to = [round(float(x) / 4.0, 2) for x in (tr.get("snrTowards") or [])]
                snr_bk = [round(float(x) / 4.0, 2) for x in (tr.get("snrBack") or [])]
                logged_tr = self.live_db.log_traceroute({
                    "from_id": to_id,
                    "to_id": from_id,
                    "route": route,
                    "snr_towards": snr_to,
                    "route_back": route_back,
                    "snr_back": snr_bk,
                })
                self._emit({"type": "traceroute", "traceroute": logged_tr})
                summary = f"Traceroute ({len(route)} hops)"
            elif portnum == "NODEINFO_APP" or "user" in decoded:
                user = decoded.get("user") or {}
                ni_role = user.get("role") or "CLIENT"
                self.live_db.upsert_node({
                    "node_id": from_id,
                    "long_name": user.get("longName"),
                    "short_name": user.get("shortName"),
                    "hw_model": user.get("hwModel"),
                    "role": ni_role,
                    "public_key": user.get("publicKey"),
                    "snr": snr,
                    "rssi": rssi,
                    "hops_away": hops_away,
                    "last_heard": time.time(),
                })
                self._emit({"type": "nodes_updated", "node_id": from_id})
                sname = user.get("shortName") or ""
                lname = user.get("longName") or from_id
                summary = f"NodeInfo: {lname} [{sname}]" if sname else f"NodeInfo: {lname}"
            elif portnum in ("ATAK_PLUGIN_V2", "ATAK_PLUGIN"):
                summary = _summarize_atak_packet(portnum, decoded)
            elif portnum == "RANGE_TEST_APP":
                summary = str(decoded.get("payload") or "RangeTest")
                self.live_db.log_range_point({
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

            pkt_row = self.live_db.log_packet({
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
        except Exception as exc:
            with self._lock:
                self.packet_errors += 1
            logger.warning(
                "Failed to process received packet (id=%s from=%s portnum=%s): %s",
                packet.get("id"),
                packet.get("fromId") or packet.get("from"),
                (packet.get("decoded") or {}).get("portnum"),
                exc,
                exc_info=True,
            )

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
        # Protobuf omits enum value 0 (CLIENT), so default explicitly when user info is present
        resolved_role = (user.get("role") or "CLIENT") if user else None
        self.live_db.upsert_node({
            "node_id": nid,
            "node_num": num,
            "long_name": user.get("longName"),
            "short_name": user.get("shortName"),
            "hw_model": user.get("hwModel"),
            "role": resolved_role,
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

    def _ensure_live_link(self) -> None:
        """Refuse to read config from a dead link: the SDK would hand back its stale in-memory copy."""
        ev = getattr(self.iface, "isConnected", None)
        if ev is not None and hasattr(ev, "is_set") and not ev.is_set():
            raise RuntimeError(
                "Radio link is down (device rebooted or unplugged) — click Connect again. "
                "Reading now would return stale cached settings, not what the radio actually holds."
            )

    def _can_reopen(self) -> bool:
        return self.transport in ("serial", "tcp") and bool(self.connection_target)

    def _reopen_iface(self, settle_secs: float = 10.0, wait_secs: float = 60.0) -> bool:
        """Close and re-open the current serial/TCP link so the next read comes from the radio's flash.

        Writing config and then reading ``localNode.localConfig`` only echoes the values we just put into the
        SDK's own cache. After a commit the radio reboots; reconnecting forces a genuine re-read.
        Returns False when the transport cannot be re-opened automatically (BLE / demo).
        """
        transport, target = self.transport, self.connection_target
        if not self._can_reopen():
            return False
        with self._lock:
            old, self.iface = self.iface, None
        if old is not None:
            try:
                old.close()
            except Exception:
                pass
        time.sleep(settle_secs)  # let the radio finish rebooting / re-enumerating USB
        deadline = time.time() + wait_secs
        last_exc: Optional[BaseException] = None
        while time.time() < deadline:
            try:
                if transport == "serial":
                    from meshtastic.serial_interface import SerialInterface

                    new_iface = SerialInterface(devPath=target, debugOut=self._radio_debug_stream)
                else:
                    from meshtastic.tcp_interface import TCPInterface

                    host, _, port = target.rpartition(":")
                    new_iface = TCPInterface(hostname=host, portNumber=int(port or 4403), debugOut=self._radio_debug_stream)
                with self._lock:
                    self.iface = new_iface
                    self._last_error = ""
                    self._link_lost = False
                    self.connected_at = utc_now_iso()
                self._sync_nodedb_from_iface()
                self._emit({"type": "connection", "status": self.status()})
                return True
            except (Exception, SystemExit) as exc:
                last_exc = exc
                time.sleep(2.0)
        with self._lock:
            self.transport = "disconnected"
            self.connection_target = ""
        raise RuntimeError(f"Could not re-open {target} after reboot within {int(wait_secs)}s: {last_exc}")

    def _wait_for_local_pubkey(self, timeout: float = 25.0) -> bool:
        """A freshly flashed radio refuses early local admin writes (PKI_SEND_FAIL_PUBLIC_KEY) until its own
        key is in its NodeDB. Give it a moment to settle before the first write."""
        deadline = time.time() + timeout
        while time.time() < deadline:
            if (self._read_local_info_from_iface() or {}).get("public_key"):
                return True
            time.sleep(1.0)
        return False

    def _reread_and_heal(self, desired: Dict[str, Any], notes: List[str], max_passes: int = 3) -> List[str]:
        """Re-open the link, read the radio's real config, and re-write anything it did not keep.

        Returns the list of sections that had to be re-written (empty when the first write fully stuck).
        """
        healed: List[str] = []
        for attempt in range(1, max_passes + 1):
            if not self._reopen_iface():
                notes.append("Link cannot be re-opened automatically on this transport; reconnect and run Verify to confirm the write.")
                return healed
            actual = self.export_current_config()
            patch = diff_config_for_rewrite(desired, actual)
            if not patch:
                if healed:
                    self.log_op("ok", "verify", f"Radio kept everything after {attempt - 1} retry pass(es)")
                return healed
            names = sorted(k for k in patch if k not in ("owner_short",))
            recent_naks = sorted({str(e["error"]) for e in list(self._nak_events)[-20:]})
            self.log_op(
                "warn",
                "verify",
                f"Pass {attempt}: radio did not keep {', '.join(names)}" + (" — rewriting" if attempt < max_passes else " — giving up"),
                detail=("Recent radio NAKs: " + ", ".join(recent_naks)) if recent_naks else "",
            )
            if attempt >= max_passes:
                notes.append(f"Radio still did not keep: {', '.join(names)} after {max_passes} passes.")
                return healed
            healed.extend(n for n in names if n not in healed)
            time.sleep(3.0)  # back off (firmware rate-limits admin writes)
            self._apply_config_to_node(self.iface.localNode, patch, notes, emit_steps=False, simulated=False)
        return healed

    def export_current_config(self) -> Dict[str, Any]:
        with self._lock:
            if self.transport == "demo" and self.simulator:
                return self.simulator.export_config()
            if not self.iface:
                raise RuntimeError("No radio connected.")
            self._ensure_live_link()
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
                        modules[m_name] = _module_dict(getattr(mc, m_name))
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
                    "node_info_broadcast_secs": int(getattr(lc.device, "node_info_broadcast_secs", 0) or 0),
                    "led_heartbeat_disabled": bool(getattr(lc.device, "led_heartbeat_disabled", False)),
                },
                "position": {
                    "gps_mode": _enum_name(config_pb2.Config.PositionConfig.GpsMode, lc.position.gps_mode),
                    "gps_update_interval": int(lc.position.gps_update_interval),
                    "gps_attempt_time": int(getattr(lc.position, "gps_attempt_time", 0) or 0),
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
                "power": {
                    "is_power_saving": bool(getattr(lc.power, "is_power_saving", False)) if hasattr(lc, "power") else False,
                    "on_battery_shutdown_after_secs": int(getattr(lc.power, "on_battery_shutdown_after_secs", 0) or 0) if hasattr(lc, "power") else 0,
                    "wait_bluetooth_secs": int(getattr(lc.power, "wait_bluetooth_secs", 0) or 0) if hasattr(lc, "power") else 0,
                    "ls_secs": int(getattr(lc.power, "ls_secs", 0) or 0) if hasattr(lc, "power") else 0,
                    "min_wake_secs": int(getattr(lc.power, "min_wake_secs", 0) or 0) if hasattr(lc, "power") else 0,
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

    def _apply_config_to_node(
        self,
        node: Any,
        cfg: Dict[str, Any],
        notes: List[str],
        favorite_ids: Optional[List[str]] = None,
        emit_steps: bool = False,
        simulated: bool = False,
    ) -> None:
        from meshtastic.protobuf import channel_pb2

        in_tx = False
        if emit_steps:
            self._step_start("tx_open", "Opening settings transaction")
        if not simulated and hasattr(node, "beginSettingsTransaction"):
            try:
                node.beginSettingsTransaction()
                in_tx = True
                if emit_steps:
                    self._step_done("tx_open", "done", "Transaction opened")
            except (Exception, SystemExit) as exc:
                in_tx = False
                notes.append(f"Transaction begin note: {exc}")
                if emit_steps:
                    self._step_done("tx_open", "warn", f"Non-transactional write ({exc})")
        elif emit_steps:
            self._step_done("tx_open", "done", "Simulator transaction opened" if simulated else "Direct write mode")

        try:
            # Owner
            if cfg.get("owner") or cfg.get("owner_short"):
                if emit_steps:
                    self._step_start("owner", f"{cfg.get('owner') or ''} ({cfg.get('owner_short') or ''})")
                if simulated:
                    if emit_steps:
                        self._step_done("owner", "done", f"Set owner {cfg.get('owner')} / {cfg.get('owner_short')}")
                else:
                    try:
                        node.setOwner(long_name=cfg.get("owner"), short_name=cfg.get("owner_short"))
                        if emit_steps:
                            self._step_done("owner", "done", f"Owner written: {cfg.get('owner')} / {cfg.get('owner_short')}")
                    except (Exception, SystemExit) as exc:
                        notes.append(f"Owner write note: {exc}")
                        if emit_steps:
                            self._step_done("owner", "warn", str(exc))
            elif emit_steps:
                self._step_done("owner", "skipped", "No owner change")

            # Local config sections grouped into clear progress steps
            lc = getattr(node, "localConfig", None) if not simulated else None
            section_groups = [
                ("cfg_lora", ("lora",)),
                ("cfg_device", ("device",)),
                ("cfg_position", ("position",)),
                ("cfg_system", ("power", "display", "bluetooth", "network", "security")),
            ]
            for step_key, sec_names in section_groups:
                present = [s for s in sec_names if isinstance(cfg.get(s), dict) and (simulated or (lc is not None and hasattr(lc, s)))]
                if emit_steps:
                    if not present:
                        self._step_done(step_key, "skipped", "No changes")
                        continue
                    self._step_start(step_key, ", ".join(present))

                step_warn = ""
                written_secs: List[str] = []
                for section in present:
                    sec_data = cfg[section]
                    self.log_op(
                        "debug",
                        section,
                        f"Applying {section} config",
                        detail=_summarize_fields(sec_data),
                        verbose=True,
                    )
                    if simulated:
                        written_secs.append(f"{section}({len(sec_data)})")
                        continue
                    target_msg = getattr(lc, section)
                    changed = False
                    fixed_coords = None
                    if section == "position":
                        sec_data = dict(sec_data)
                        f_lat = sec_data.pop("fixed_latitude", None)
                        f_lon = sec_data.pop("fixed_longitude", None)
                        f_alt = sec_data.pop("fixed_altitude", None)
                        if sec_data.get("fixed_position"):
                            if f_lat is None or f_lon is None:
                                # Keep a fixed position the radio already holds; never newly claim one.
                                sec_data["fixed_position"] = bool(target_msg.fixed_position)
                                notes.append("Fixed position NOT set: no latitude/longitude configured for this node.")
                            else:
                                # The SDK takes altitude as whole metres (int32).
                                fixed_coords = (float(f_lat), float(f_lon), int(round(float(f_alt or 0))))
                    for fk, fv in sec_data.items():
                        if section == "security" and fk == "admin_keys" and not fv:
                            continue  # never overwrite the radio's existing admin keys with an empty list
                        proto_key = "admin_key" if (section == "security" and fk == "admin_keys") else fk
                        if _safe_set_proto_field(target_msg, proto_key, fv):
                            changed = True
                        else:
                            self.log_op(
                                "debug",
                                section,
                                f"Skipped field {section}.{proto_key} (absent or None in installed protobuf)",
                                verbose=True,
                            )
                    if changed:
                        try:
                            node.writeConfig(section)
                            written_secs.append(section)
                        except (Exception, SystemExit) as exc:
                            msg = f"Config '{section}' write note: {exc}"
                            notes.append(msg)
                            step_warn = step_warn or str(exc)
                            self.log_op("warn", section, msg)
                    if fixed_coords is not None:
                        try:
                            node.setFixedPosition(*fixed_coords)
                            written_secs.append("fixed_coords")
                        except (Exception, SystemExit) as exc:
                            msg = f"Fixed position coordinates write note: {exc}"
                            notes.append(msg)
                            step_warn = step_warn or str(exc)
                            self.log_op("warn", section, msg)

                if emit_steps:
                    if step_warn:
                        self._step_done(step_key, "warn", step_warn)
                    else:
                        self._step_done(step_key, "done", f"Wrote {', '.join(written_secs)}" if written_secs else "Unchanged")

            # Module config sections (uses _write_module_config to avoid SDK our_exit on 'tak')
            mc = getattr(node, "moduleConfig", None) if not simulated else None
            mods = cfg.get("modules") or {}
            mod_names = [m for m, d in mods.items() if isinstance(d, dict) and (simulated or (mc is not None and hasattr(mc, m)))]
            if emit_steps:
                if mod_names:
                    self._step_start("cfg_modules", ", ".join(mod_names))
                else:
                    self._step_done("cfg_modules", "skipped", "No module changes")
            mod_warn = ""
            mod_written: List[str] = []
            for m_name in mod_names:
                m_data = mods[m_name]
                self.log_op(
                    "debug",
                    f"mod:{m_name}",
                    f"Applying module {m_name}",
                    detail=_summarize_fields(m_data),
                    verbose=True,
                )
                if simulated:
                    mod_written.append(m_name)
                    continue
                target_msg = getattr(mc, m_name)
                changed = False
                for fk, fv in m_data.items():
                    if _safe_set_proto_field(target_msg, fk, fv):
                        changed = True
                    else:
                        self.log_op("debug", f"mod:{m_name}", f"Skipped field {m_name}.{fk}", verbose=True)
                if changed:
                    try:
                        _write_module_config(node, m_name)
                        mod_written.append(m_name)
                    except (Exception, SystemExit) as exc:
                        notes.append(f"Module '{m_name}' write note: {exc}")
                        mod_warn = mod_warn or f"{m_name}: {exc}"
                        self.log_op("warn", f"mod:{m_name}", f"Module '{m_name}' write failed: {exc}")
            if emit_steps and mod_names:
                if mod_warn:
                    self._step_done("cfg_modules", "warn", mod_warn)
                else:
                    self._step_done("cfg_modules", "done", f"Wrote {', '.join(mod_written)}" if mod_written else "Unchanged")

            # Channels
            ch_list = cfg.get("channels") or []
            if emit_steps:
                if ch_list:
                    self._step_start("channels", f"{len(ch_list)} channel(s)")
                else:
                    self._step_done("channels", "skipped", "No channel changes")
            ch_warn = ""
            ch_written: List[str] = []
            for ch_cfg in ch_list:
                idx = int(ch_cfg.get("index", 0))
                role_str = ch_cfg.get("role", "DISABLED")
                s_data = ch_cfg.get("settings") or {}
                self.log_op(
                    "debug",
                    f"ch{idx}",
                    f"Channel {idx} ({role_str})",
                    detail=_summarize_fields(s_data),
                    verbose=True,
                )
                if simulated:
                    ch_written.append(f"Ch{idx}:{role_str}")
                    continue
                if idx >= len(node.channels):
                    continue
                ch_obj = node.channels[idx]
                if role_str in channel_pb2.Channel.Role.keys():
                    ch_obj.role = channel_pb2.Channel.Role.Value(role_str)
                for fk in ("name", "psk", "uplink_enabled", "downlink_enabled", "use_aead"):
                    if fk in s_data:
                        applied = _safe_set_proto_field(ch_obj.settings, fk, s_data[fk])
                        if fk == "use_aead" and s_data[fk] and not applied:
                            note = "use_aead not exposed in installed meshtastic Python protobuf wheel; set AEAD in Android/Web 2.8 app if needed."
                            notes.append(note)
                            ch_warn = ch_warn or note
                            self.log_op("warn", f"ch{idx}", note)
                ms_data = s_data.get("module_settings") or {}
                for fk in ("position_precision", "is_muted"):
                    if fk in ms_data:
                        _safe_set_proto_field(ch_obj.settings.module_settings, fk, ms_data[fk])
                try:
                    node.writeChannel(idx)
                    ch_written.append(f"Ch{idx}:{role_str}")
                except (Exception, SystemExit) as exc:
                    notes.append(f"Channel {idx} write note: {exc}")
                    ch_warn = ch_warn or str(exc)
                    self.log_op("warn", f"ch{idx}", f"Channel {idx} write failed: {exc}")
            if emit_steps and ch_list:
                if ch_warn:
                    self._step_done("channels", "warn", ch_warn)
                else:
                    self._step_done("channels", "done", ", ".join(ch_written) if ch_written else "Unchanged")

            # Favorites (Lead V4 CLIENT_BASE priority)
            if favorite_ids:
                if emit_steps:
                    self._step_start("favorites", f"{len(favorite_ids)} convoy node(s)")
                fav_warn = ""
                if simulated:
                    self.log_op("debug", "favorites", f"Marked favorites: {', '.join(favorite_ids)}", verbose=True)
                else:
                    for fid in favorite_ids:
                        if hasattr(node, "setFavorite"):
                            try:
                                node.setFavorite(fid)
                                self.log_op("debug", "favorites", f"Favorited {fid}", verbose=True)
                            except (Exception, SystemExit) as exc:
                                notes.append(f"Favorite {fid} note: {exc}")
                                fav_warn = fav_warn or str(exc)
                if emit_steps:
                    self._step_done("favorites", "warn" if fav_warn else "done", fav_warn or f"Marked {len(favorite_ids)} favorite(s)")
        finally:
            if emit_steps:
                self._step_start("tx_commit", "Committing settings to radio flash")
            if in_tx and not simulated and hasattr(node, "commitSettingsTransaction"):
                try:
                    node.commitSettingsTransaction()
                    if emit_steps:
                        self._step_done("tx_commit", "done", "Committed — radio may reboot briefly")
                except (Exception, SystemExit) as exc:
                    notes.append(f"Commit note: {exc}")
                    if emit_steps:
                        self._step_done("tx_commit", "warn", str(exc))
            elif emit_steps:
                self._step_done("tx_commit", "done", "Simulator settings committed" if simulated else "Writes committed individually")

    # ---------- High-Level Operations ----------

    def create_backup(self, label: str = "manual", emit_op: bool = True) -> Dict[str, Any]:
        if emit_op:
            self._begin_op("backup", f"Backing up connected radio ({label})", [("read", "Read Config"), ("save", "Save YAML")])
            self._step_start("read", "Exporting live config & node metadata")
        try:
            cfg = self.export_current_config()
            info = self.status().get("local_node") or {}
            if emit_op:
                self._step_done("read", "done", f"Node {info.get('node_id') or '?'}")
                self._step_start("save", "Writing Key-Guard YAML snapshot")
            meta = save_backup(cfg, info, label=label, backups_dir=self.backups_dir)
            if emit_op:
                self._step_done("save", "done", f"{meta['filename']} ({meta['size_bytes']} B)")
                self._finish_op("success", f"Backup saved: {meta['filename']}")
            return meta
        except (Exception, SystemExit) as exc:
            if emit_op:
                self._step_done("save" if self._ops_state.get("stage") == "save" else "read", "error", str(exc))
                self._finish_op("error", f"Backup failed: {exc}")
            raise

    @_exclusive_radio_op
    def restore_backup(self, filename: str, mode: str, confirm_key_overwrite: bool) -> Dict[str, Any]:
        self._begin_op("restore", f"Restoring backup {filename} ({mode})", [("guard", "Key-Guard Check"), ("apply", "Write Snapshot")])
        self._step_start("guard", "Checking public key SHA-256 fingerprint")
        info = self.status().get("local_node") or {}
        allowed, msg, sanitized_cfg, guard = prepare_restore(
            filename=filename,
            target_node_info=info,
            restore_mode=mode,
            confirm_key_overwrite=confirm_key_overwrite,
            backups_dir=self.backups_dir,
        )
        if not allowed or sanitized_cfg is None:
            self._step_done("guard", "warn", "Blocked by Key-Guard")
            self._finish_op("warn", msg)
            return {"ok": False, "blocked": True, "message": msg, "guard": guard}

        self._step_done("guard", "done", f"Match={guard.get('identity_match')} • mode={mode}")
        self._step_start("apply", "Applying snapshot to radio")
        notes: List[str] = []
        if self.transport == "demo" and self.simulator:
            self.simulator.apply_config(sanitized_cfg)
        elif self.iface:
            self._apply_config_to_node(self.iface.localNode, sanitized_cfg, notes)
            try:
                # Re-open so the read-back comes from the radio, not the SDK's cache of what we just wrote.
                if self._can_reopen():
                    self._reopen_iface()
                else:
                    notes.append("Restore NOT verified: link cannot be re-opened automatically; reconnect and check settings.")
                mismatched = _restore_mismatches(sanitized_cfg, self.export_current_config())
                if mismatched:
                    notes.append(f"Radio did not keep restored sections: {', '.join(mismatched)}")
            except (Exception, SystemExit) as exc:
                notes.append(f"Restore read-back note: {exc}")
        else:
            self._step_done("apply", "error", "No radio connected")
            self._finish_op("error", "No radio connected.")
            return {"ok": False, "message": "No radio connected.", "guard": guard}

        self._step_done("apply", "warn" if notes else "done", f"{len(notes)} note(s)" if notes else "Snapshot applied")
        self._finish_op("warn" if notes else "success", f"Restore completed: {filename}")
        return {"ok": True, "blocked": False, "message": msg, "guard": guard, "notes": notes}

    @_exclusive_radio_op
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
        from .device_catalog import device_supports_wifi

        bp = self.get_blueprint()
        prof = bp.profiles.get(req_key := profile_key)
        supports_wifi = (prof is not None and device_supports_wifi(prof)) or profile_key == "lead_v4"
        is_legacy_pa = profile_key == "lead_v4" or (prof is not None and prof.hardware_class == "pa_base")
        if self.transport == "tcp" and supports_wifi:
            if v4_wifi_enabled is not None:
                effective_wifi = bool(v4_wifi_enabled)
            elif prof is not None and prof.wifi_enabled_default:
                effective_wifi = True
            elif is_legacy_pa:
                effective_wifi = bool(bp.v4_wifi_enabled)
            else:
                effective_wifi = False
            if not effective_wifi:
                err_msg = (
                    "Connected over Wi-Fi/TCP — refusing to disable Wi-Fi and drop your session. "
                    "Tick 'Enable / Keep Wi-Fi ON' in Fleet Setup, or switch to USB Serial to turn Wi-Fi off."
                )
                self.log_op("error", "preflight", err_msg)
                raise ValueError(err_msg)

        step_defs: List[Tuple[str, str]] = [
            ("preflight", "Preflight"),
            ("backup", "Backup"),
            ("tx_open", "Open TX"),
            ("owner", "Owner Name"),
            ("cfg_lora", "LoRa"),
            ("cfg_device", "Device Role"),
            ("cfg_position", "GNSS / Pos"),
            ("cfg_system", "Power / BLE / Wi-Fi / Keys"),
            ("cfg_modules", "Modules"),
            ("channels", "Channels"),
        ]
        if favorite_node_ids:
            step_defs.append(("favorites", "Favorites"))
        step_defs.extend([("tx_commit", "Commit"), ("reboot", "Reboot & Re-read"), ("verify", "2.8 Audit")])

        self._begin_op("provision", f"Provisioning {profile_key} ({mode or bp.mode})", step_defs)
        try:
            self._step_start("preflight", f"Target={self.transport.upper()} ({self.connection_target or 'none'})")
            if self.transport == "disconnected" or (not self.iface and not self.simulator):
                raise RuntimeError("No radio connected.")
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
            preflight_detail = f"Blueprint ready • {desired['lora']['region']} / {desired['lora']['modem_preset']}"
            if self.iface and self.transport != "demo":
                if not self._wait_for_local_pubkey():
                    preflight_detail += " • radio has not published its own key yet (freshly flashed?) — will verify & retry"
            self._step_done("preflight", "done", preflight_detail)

            backup_meta = None
            if auto_backup:
                self._step_start("backup", f"Snapshotting pre_{profile_key}.yaml")
                try:
                    backup_meta = self.create_backup(label=f"pre_{profile_key}", emit_op=False)
                    self._step_done("backup", "done", backup_meta["filename"])
                except Exception as exc:
                    backup_meta = None
                    self._step_done("backup", "warn", f"Skipped after error: {exc}")
            else:
                self._step_done("backup", "skipped", "Auto-backup disabled")

            notes: List[str] = []
            pos = desired["position"]
            if pos.get("fixed_position") and "fixed_latitude" not in pos:
                # Leave the radio's setting alone, so verify/heal never chases a position we cannot send.
                del pos["fixed_position"]
                notes.append("Fixed position NOT set: no latitude/longitude configured for this node.")
            if self.transport == "demo" and self.simulator:
                self._apply_config_to_node(None, desired, notes, favorite_ids=favorite_node_ids, emit_steps=True, simulated=True)
                self.simulator.apply_config(desired)
            elif self.iface:
                self._apply_config_to_node(self.iface.localNode, desired, notes, favorite_ids=favorite_node_ids, emit_steps=True, simulated=False)
            else:
                raise RuntimeError("No radio connected.")

            # Without a re-open, a read-back only echoes the SDK's own cache, so nothing can be verified.
            skip_verify = self.transport != "demo" and not self._can_reopen()
            if self.transport == "demo":
                self._step_done("reboot", "skipped", "Simulator — nothing to re-read")
            elif skip_verify:
                self._step_done("reboot", "skipped", "Link cannot be re-opened automatically")
            else:
                self._step_start("reboot", "Waiting for the radio to reboot, then re-reading its real config")
                healed = self._reread_and_heal(desired, notes)
                if healed:
                    self._step_done("reboot", "warn", f"Re-wrote what the radio dropped: {', '.join(healed)}")
                else:
                    self._step_done("reboot", "done", "Config re-read from the radio matches")

            if self.transport == "tcp" and supports_wifi:
                note = "Provisioned over Wi-Fi/TCP: device may reboot briefly after committing settings."
                notes.append(note)
                self.log_op("info", "provision", note)

            if skip_verify:
                notes.append("Settings written but NOT verified: reconnect to the radio, then run Verify.")
                self._step_done("verify", "skipped", "Not verified")
                self._finish_op("warn", f"Provisioned {profile_key}: written, not verified")
                return {
                    "ok": True,
                    "profile_key": profile_key,
                    "mode": mode or bp.mode,
                    "backup": backup_meta,
                    "notes": notes,
                    "verified": False,
                    "audit": {
                        "profile_key": profile_key,
                        "mode": mode or bp.mode,
                        "passed": 0,
                        "warned": 0,
                        "failed": 0,
                        "total": 0,
                        "ready": False,
                        "checks": [],
                        "verified": False,
                        "skipped": True,
                    },
                }

            audit_bp = bp.model_copy(deep=True)
            if supports_wifi and req_key in audit_bp.profiles:
                audit_prof = audit_bp.profiles[req_key]
                if v4_wifi_enabled is not None:
                    audit_prof.wifi_enabled_default = bool(v4_wifi_enabled)
                    if is_legacy_pa:
                        audit_bp.v4_wifi_enabled = bool(v4_wifi_enabled)
                if v4_wifi_ssid and v4_wifi_ssid.strip():
                    audit_prof.wifi_ssid = v4_wifi_ssid.strip()
                    if is_legacy_pa:
                        audit_bp.v4_wifi_ssid = v4_wifi_ssid.strip()

            self._step_start("verify", "Reading back config & running Meshtastic 2.8 Audit")
            actual = self.export_current_config()
            audit = audit_node_config(actual, audit_bp, profile_key, mode=mode)
            summary = f"{audit['passed']}/{audit['total']} PASS"
            if audit["warned"]:
                summary += f", {audit['warned']} WARN"
            if audit["failed"]:
                summary += f", {audit['failed']} FAIL"
            self._step_done("verify", "error" if audit["failed"] else ("warn" if audit["warned"] else "done"), summary)

            verified = audit["failed"] == 0
            if self.transport != "demo":
                verified = verified and not diff_config_for_rewrite(desired, actual)
            audit["verified"] = verified
            final_status = "error" if audit["failed"] else ("warn" if (audit["warned"] or notes or not verified) else "success")
            self._finish_op(final_status, f"Provisioned {profile_key}: {summary}")
            return {
                "ok": True,
                "profile_key": profile_key,
                "mode": mode or bp.mode,
                "backup": backup_meta,
                "notes": notes,
                "verified": verified,
                "audit": audit,
            }
        except (Exception, SystemExit) as exc:
            self.log_op("error", "provision", f"Provisioning aborted: {exc}")
            self._finish_op("error", f"Provision failed: {exc}")
            raise

    def audit(self, profile_key: str, mode: Optional[OperatingMode] = None) -> Dict[str, Any]:
        bp = self.get_blueprint()
        self._begin_op("audit", f"Running 2.8 Audit ({profile_key})", [("read", "Read Live Config"), ("check", "Verify Checks")])
        try:
            self._step_start("read", "Exporting non-hanging config snapshot")
            actual = self.export_current_config()
            self._step_done("read", "done", f"Owner: {actual.get('owner') or '(unset)'}")
            self._step_start("check", "Evaluating Meshtastic 2.8 rules")
            audit = audit_node_config(actual, bp, profile_key, mode=mode)
            summary = f"{audit['passed']}/{audit['total']} PASS"
            if audit["warned"]:
                summary += f", {audit['warned']} WARN"
            if audit["failed"]:
                summary += f", {audit['failed']} FAIL"
            self._step_done("check", "error" if audit["failed"] else ("warn" if audit["warned"] else "done"), summary)
            self._finish_op("error" if audit["failed"] else ("warn" if audit["warned"] else "success"), f"Audit complete: {summary}")
            return audit
        except (Exception, SystemExit) as exc:
            self._step_done(self._ops_state.get("stage") or "read", "error", str(exc))
            self._finish_op("error", f"Audit failed: {exc}")
            raise

    def _remote_admin_request(self, node: Any, msg: Any, label: str, expect_config: Optional[str] = None) -> Any:
        """Send one admin message to a remote node and require that node's own confirmation.

        Returns the config section for reads (``expect_config`` set), otherwise None.
        Raises RuntimeError on NAK, invalid reply or timeout.
        """
        done = threading.Event()
        result: Dict[str, Any] = {"error": "", "section": None, "implicit": False}

        def callback(packet: Dict[str, Any]) -> None:
            decoded = packet.get("decoded") or {}
            sender = int(packet.get("from", 0) or 0)
            expected = getattr(node, "nodeNum", None)
            if expected is not None and sender not in (int(expected), int(self.iface.localNode.nodeNum)):
                return  # a relay's or another node's packet is not the target's confirmation
            routing = decoded.get("routing")
            reason = (routing or {}).get("errorReason", "NONE")
            if reason != "NONE":
                result["error"] = str(reason)
            elif expect_config:
                raw = (decoded.get("admin") or {}).get("raw")
                if (
                    raw is not None
                    and raw.WhichOneof("payload_variant") == "get_config_response"
                    and raw.get_config_response.WhichOneof("payload_variant") == expect_config
                ):
                    section = getattr(raw.get_config_response, expect_config)
                    result["section"] = type(section)()
                    result["section"].CopyFrom(section)
                else:
                    result["error"] = "invalid response"
            elif int(packet.get("from", 0)) == int(self.iface.localNode.nodeNum):
                # Implicit ACK from the mesh, not from the target: keep waiting for the real one.
                result["implicit"] = True
                request_id = decoded.get("requestId")
                if request_id is not None:
                    self.iface._addResponseHandler(request_id, callback, ackPermitted=True)
                return
            done.set()

        if not expect_config:
            callback.__name__ = "onAckNak"  # the SDK only delivers plain ACKs to this name
        node._sendAdmin(msg, wantResponse=True, onResponse=callback)
        if not done.wait(_REMOTE_ADMIN_TIMEOUT_SECS):
            hint = " (only an implicit ACK was seen)" if result["implicit"] else ""
            raise RuntimeError(f"{label}: no acknowledgement was received from the remote node{hint}")
        if result["error"]:
            raise RuntimeError(f"{label} failed: {result['error']}")
        return result["section"]

    def _switch_remote_node_mode(self, node: Any, patch: Dict[str, Any]) -> None:
        """Read-modify-write a remote node's mode settings, confirming every step."""
        from meshtastic.protobuf import admin_pb2, channel_pb2

        def set_field(target: Any, key: str, value: Any, label: str) -> None:
            if not _safe_set_proto_field(target, key, value):
                raise RuntimeError(f"Could not apply {label}.{key} with the installed meshtastic SDK")

        # Read and validate everything before the first write.
        sections: Dict[str, Any] = {}
        for name, config_type in (
            ("lora", admin_pb2.AdminMessage.LORA_CONFIG),
            ("device", admin_pb2.AdminMessage.DEVICE_CONFIG),
        ):
            request = admin_pb2.AdminMessage()
            request.get_config_request = config_type
            sections[name] = self._remote_admin_request(node, request, f"Read {name} config", expect_config=name)
        if sections["lora"].region == 0:
            raise RuntimeError("Remote LoRa config reports region UNSET; refusing to write")
        if not sections["lora"].tx_enabled:
            raise RuntimeError("Remote LoRa config reports tx_enabled=false; refusing to write")

        for name, section in sections.items():
            target = getattr(node.localConfig, name)
            target.CopyFrom(section)
            for key, value in patch[name].items():
                set_field(target, key, value, name)

        channels = []
        for ch_cfg in patch["channels"]:
            idx = int(ch_cfg["index"])
            if idx >= len(node.channels or []):
                raise RuntimeError(f"Remote channel {idx} was not loaded; refusing to write")
            channel = node.channels[idx]
            if "role" in ch_cfg:
                channel.role = channel_pb2.Channel.Role.Value(ch_cfg["role"])
            settings = ch_cfg.get("settings") or {}
            for key in ("name", "psk", "use_aead"):
                if key in settings:
                    set_field(channel.settings, key, settings[key], f"channel{idx}")
            for key, value in (settings.get("module_settings") or {}).items():
                set_field(channel.settings.module_settings, key, value, f"channel{idx}.module_settings")
            channels.append(channel)

        writes: List[Tuple[str, Any]] = []
        begin = admin_pb2.AdminMessage()
        begin.begin_edit_settings = True
        writes.append(("Begin settings transaction", begin))
        device = admin_pb2.AdminMessage()
        device.set_config.device.CopyFrom(node.localConfig.device)
        writes.append(("Write device config", device))
        for channel in channels:
            message = admin_pb2.AdminMessage()
            message.set_channel.CopyFrom(channel)
            writes.append((f"Write channel {channel.index}", message))
        lora = admin_pb2.AdminMessage()
        lora.set_config.lora.CopyFrom(node.localConfig.lora)
        writes.append(("Write LoRa config", lora))
        for label, message in writes:
            self._remote_admin_request(node, message, label)

        commit = admin_pb2.AdminMessage()
        commit.commit_edit_settings = True
        try:
            self._remote_admin_request(node, commit, "Commit settings")
        except RuntimeError as exc:
            raise RuntimeError(
                f"Switch unconfirmed, the radio may already have changed preset: {exc}"
            ) from exc

    @_exclusive_radio_op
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

        self._begin_op("mode_switch", f"Mode switch ({target}) → {mode}", [("apply", "Push Mode Patch")])
        self._step_start("apply", f"target={target}, preset={temp_bp.secure_preset if mode == 'offgrid_secure' else temp_bp.public_preset}")

        if self.transport == "demo" and self.simulator:
            targets = [self.simulator.local_node_id] if target == "local" else (node_ids or self.simulator.list_fleet_ids())
            results = [self.simulator.switch_node_mode(nid, mode, temp_bp, preset=preset, use_aead=use_aead) for nid in targets]
            return self._finish_mode_switch(target, mode, results)

        if not self.iface:
            self._step_done("apply", "error", "No radio connected")
            self._finish_op("error", "No radio connected.")
            raise RuntimeError("No radio connected.")

        results = []
        active_preset = temp_bp.secure_preset if mode == "offgrid_secure" else temp_bp.public_preset
        if target == "local":
            targets = ["^local"]
        elif node_ids:
            targets = list(node_ids)
        else:
            bound = [p.bound_node_id for p in bp.profiles.values() if p.bound_node_id]
            if bound:
                local_id = self._read_local_info_from_iface().get("node_id") or ""
                remote_bound = [nid for nid in dict.fromkeys(bound) if nid != local_id]
                targets = list(remote_bound)
                if local_id in bound:
                    targets.append("^local")
            else:
                targets = [n["node_id"] for n in self.db.get_nodes()]

        local_id = self._read_local_info_from_iface().get("node_id") or ""
        if target != "local":
            targets = list(dict.fromkeys(targets))
            remote = [nid for nid in targets if nid not in (local_id, "^local")]
            targets = remote + (["^local"] if len(remote) < len(targets) else [])

        from meshtastic.protobuf import channel_pb2

        aead_supported = "use_aead" in channel_pb2.ChannelSettings.DESCRIPTOR.fields_by_name
        secure = mode == "offgrid_secure"

        for dest in targets:
            try:
                node = self.iface.localNode if dest == "^local" else self.iface.getNode(dest)
                notes: List[str] = []
                bound_id = local_id if dest == "^local" else dest
                profile = next((p for p in bp.profiles.values() if bound_id and p.bound_node_id == bound_id), None)
                if profile is None:
                    rebroadcast = "LOCAL_ONLY" if secure else "ALL"
                elif profile.role == "TAK_TRACKER":
                    rebroadcast = "NONE"
                else:
                    rebroadcast = profile.secure_rebroadcast_mode if secure else profile.rebroadcast_mode
                # Minimal delta for LoRa + Ch 1 + Rebroadcast
                patch: Dict[str, Any] = {
                    "lora": {
                        "use_preset": True,
                        "modem_preset": active_preset,
                        "channel_num": temp_bp.channel_num,
                    },
                    "device": {"rebroadcast_mode": rebroadcast},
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
                if dest != "^local" and not temp_bp.admin_public_key:
                    notes.append("No admin public key set in Blueprint — remote admin may fail without PKI admin key.")
                if aead_supported:
                    aead_entry: Dict[str, Any] = {"index": 0, "settings": {"use_aead": bool(temp_bp.use_aead)}}
                    if dest == "^local":
                        aead_entry["role"] = "PRIMARY"  # _apply_config_to_node defaults a missing role to DISABLED
                    patch["channels"].insert(0, aead_entry)
                elif temp_bp.use_aead:
                    if secure:
                        raise RuntimeError(
                            "The installed meshtastic SDK cannot set use_aead. "
                            "Turn AEAD off in the blueprint or upgrade the SDK."
                        )
                    notes.append("use_aead was not changed: the installed meshtastic SDK cannot set it.")
                if dest == "^local":
                    apply_notes: List[str] = []
                    self._apply_config_to_node(node, patch, apply_notes)
                    if apply_notes:
                        raise RuntimeError("; ".join(apply_notes))
                else:
                    self._switch_remote_node_mode(node, patch)
                self.log_op("ok", "mode_switch", f"Switched {dest} → {mode} ({active_preset})")
                results.append({"node_id": dest, "ok": True, "mode": mode, "preset": active_preset, "notes": notes})
            except (Exception, SystemExit) as exc:
                self.log_op("error", "mode_switch", f"Failed switching {dest}: {exc}")
                results.append({"node_id": dest, "ok": False, "mode": mode, "error": str(exc)})
        return self._finish_mode_switch(target, mode, results)

    def _finish_mode_switch(self, target: str, mode: OperatingMode, results: List[Dict[str, Any]]) -> Dict[str, Any]:
        ok_cnt = sum(1 for r in results if r["ok"])
        all_ok = bool(results) and ok_cnt == len(results)
        status = "success" if all_ok else ("warn" if ok_cnt > 0 else "error")
        self._step_done("apply", "done" if all_ok else status, f"{ok_cnt}/{len(results)} succeeded")
        self._finish_op(status, f"Mode switch to {mode} complete ({ok_cnt}/{len(results)})")
        return {
            "ok": all_ok,
            "partial": 0 < ok_cnt < len(results),
            "succeeded": ok_cnt,
            "failed": len(results) - ok_cnt,
            "target": target,
            "mode": mode,
            "results": results,
        }

    def factory_reset(self, wipe_keys: bool = False) -> Dict[str, Any]:
        self._begin_op(
            "reset",
            f"Factory reset ({'FULL + wipe keys' if wipe_keys else 'config only'})",
            [("send", "Send Reset Command"), ("done", "Reboot Guidance")],
        )
        self._step_start("send", f"wipe_keys={wipe_keys}")
        if self.transport == "demo" and self.simulator:
            res = self.simulator.reset_device(wipe_keys=wipe_keys)
            self._step_done("send", "done", "Simulator reset executed")
            self._step_done("done", "done", "Keys regenerated" if wipe_keys else "Keys kept")
            self._finish_op("success", "Simulated factory reset completed.")
            return {
                "ok": True,
                "message": "Simulated factory reset completed." + (" Keys regenerated." if wipe_keys else " Keys kept."),
                "data": res,
            }
        if not self.iface:
            self._step_done("send", "error", "No radio connected")
            self._finish_op("error", "No radio connected.")
            raise RuntimeError("No radio connected.")
        try:
            self.iface.localNode.factoryReset(full=wipe_keys)
            self._step_done("send", "done", "Command dispatched to radio")
            self._step_done("done", "done", "Reconnect after reboot & set EU_868 first")
            self._finish_op("success", "Factory reset command sent.")
            return {
                "ok": True,
                "message": "Factory reset command sent. Reconnect after reboot and set EU_868 first.",
                "data": {"wipe_keys": wipe_keys},
            }
        except (Exception, SystemExit) as exc:
            self._step_done("send", "error", str(exc))
            self._finish_op("error", f"Factory reset failed: {exc}")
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

    def request_nodeinfo(self, destination: str) -> Dict[str, Any]:
        if self.transport == "demo" and self.simulator:
            return {"ok": True, "message": f"Simulated NodeInfo requested from {destination}."}
        if not self.iface:
            raise RuntimeError("No radio connected.")
        from meshtastic.protobuf import portnums_pb2

        self.iface.sendData(
            b"",
            destinationId=destination,
            portNum=portnums_pb2.PortNum.NODEINFO_APP,
            wantResponse=True,
            channelIndex=0,
        )
        return {"ok": True, "message": f"NodeInfo request sent to {destination}."}

    def run_convoy_exercise(self, node_ids: Optional[List[str]] = None) -> Dict[str, Any]:
        bp = self.get_blueprint()
        self._begin_op(
            "exercise",
            "Convoy RF Exercise",
            [("local_stats", "Local Stats"), ("ping", "Ping Convoy"), ("collect", "Collect Scorecard")],
        )
        if self.transport == "demo" and self.simulator:
            local_id = self.simulator.local_node_id
            targets = list(node_ids) if node_ids else [nid for nid in self.simulator.list_fleet_ids() if nid != local_id]
            self._step_start("local_stats", "Polling simulator local stats")
            self._step_done("local_stats", "done", "Simulator ready")
            self._step_start("ping", f"Pinging {len(targets)} convoy node(s)")
            for dest in targets:
                self.simulator.send_text("SC RF exercise ping", channel=0, destination=dest)
            self._step_done("ping", "done", f"Sent {len(targets)} check(s)")
            self._step_start("collect", "Building scorecard")
            node_map = {n["node_id"]: n for n in self.db.get_nodes()}
            results = []
            for dest in targets:
                n = node_map.get(dest) or {}
                results.append({
                    "node_id": dest,
                    "short_name": n.get("short_name") or dest[-4:],
                    "long_name": n.get("long_name") or dest,
                    "ack_ok": True,
                    "ack_error": "NONE",
                    "snr": n.get("snr"),
                    "rssi": n.get("rssi"),
                    "battery_level": n.get("battery_level"),
                    "air_util_tx": n.get("air_util_tx"),
                    "has_gps_fix": n.get("lat") is not None and n.get("lon") is not None,
                })
            self._step_done("collect", "done", f"{len(results)}/{len(results)} ACK OK")
            self._finish_op("success", f"Convoy RF check: {len(results)}/{len(results)} ACK OK")
            return {
                "ok": True,
                "local_node_id": local_id,
                "targets": results,
                "summary": f"{len(results)}/{len(results)} responded",
            }

        if not self.iface:
            self._step_done("local_stats", "error", "No radio connected")
            self._finish_op("error", "No radio connected.")
            raise RuntimeError("No radio connected.")

        local_id = self._read_local_info_from_iface().get("node_id") or ""
        if node_ids:
            targets = [nid for nid in dict.fromkeys(node_ids) if nid and nid != local_id]
        else:
            targets = [p.bound_node_id for p in bp.profiles.values() if p.bound_node_id and p.bound_node_id != local_id]
            targets = list(dict.fromkeys(targets))

        self._step_start("local_stats", "Polling local_stats")
        try:
            self.request_telemetry("^local", "local_stats")
            self._step_done("local_stats", "done", "Local stats requested")
        except Exception as exc:
            self._step_done("local_stats", "warn", str(exc))

        self._step_start("ping", f"Pinging {len(targets)} bound convoy node(s)")
        sent_ids: Dict[str, str] = {}
        start_ts = time.time()
        for dest in targets:
            try:
                pkt = self.send_text("SC RF check", channel=0, destination=dest, want_ack=True)
                sent_ids[dest] = str(pkt.get("packet_id") or "")
            except Exception as exc:
                self.log_op("warn", "exercise", f"DM ping failed for {dest}: {exc}")
            time.sleep(2.0)
            try:
                self.request_telemetry(dest, "device_metrics")
            except Exception as exc:
                self.log_op("warn", "exercise", f"Telemetry poll failed for {dest}: {exc}")
            time.sleep(2.0)
        self._step_done("ping", "done", f"Dispatched {len(sent_ids)}/{len(targets)}")

        self._step_start("collect", "Waiting 6s for ACKs and telemetry")
        time.sleep(6.0)
        import json as _json

        recent = self.db.get_packets(limit=80)
        node_map = {n["node_id"]: n for n in self.db.get_nodes()}
        # Keyed by (sender, request id): only an ACK from the ping's own target counts for that target.
        acks_by_req: Dict[Tuple[str, str], Tuple[str, str, Optional[float], Optional[float]]] = {}
        for p in recent:
            if p.get("portnum") == "ROUTING_APP":
                try:
                    pl = _json.loads(p.get("payload_json") or "{}")
                except Exception:
                    pl = {}
                req_id = str(pl.get("requestId") or "")
                err = str((pl.get("routing") or {}).get("errorReason") or "NONE")
                if req_id:
                    sender = str(p.get("from_id") or "")
                    acks_by_req[(sender, req_id)] = (sender, err, p.get("snr"), p.get("rssi"))

        results = []
        for dest in targets:
            n = node_map.get(dest) or {}
            pid = sent_ids.get(dest, "")
            ack_info = acks_by_req.get((dest, pid)) if pid else None
            if ack_info:
                _, err, snr, rssi = ack_info
                ack_ok = err == "NONE"
                ack_err = err
            else:
                ack_ok = False
                ack_err = "TIMEOUT"
                snr, rssi = n.get("snr"), n.get("rssi")
            results.append({
                "node_id": dest,
                "short_name": n.get("short_name") or dest[-4:],
                "long_name": n.get("long_name") or dest,
                "ack_ok": ack_ok,
                "ack_error": ack_err,
                "snr": snr,
                "rssi": rssi,
                "battery_level": n.get("battery_level"),
                "air_util_tx": n.get("air_util_tx"),
                "has_gps_fix": n.get("lat") is not None and n.get("lon") is not None,
            })

        ok_cnt = sum(1 for r in results if r["ack_ok"])
        summary = f"{ok_cnt}/{len(results)} ACK OK"
        status = "success" if (results and ok_cnt == len(results)) else ("warn" if ok_cnt > 0 else "error")
        self._step_done("collect", "done" if status == "success" else status, summary)
        self._finish_op(status, f"Convoy RF check: {summary} ({round(time.time() - start_ts, 1)}s)")
        return {"ok": True, "local_node_id": local_id, "targets": results, "summary": summary}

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
            url = _validated_v4_url(scheme, host)
            csv_text = _fetch_v4_csv(url, timeout_secs)
            source = f"v4_wifi:{host}"

        db = self.db  # pin one database for the whole import
        db.logs_dir.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
        out_path = db.logs_dir / f"v4_rangetest_{stamp}.csv"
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
                db.log_range_point({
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
