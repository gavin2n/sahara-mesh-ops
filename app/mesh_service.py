"""Unified Meshtastic RadioManager supporting USB Serial, TCP/Wi-Fi, BLE, and Demo Simulator."""
from __future__ import annotations

import base64
import csv
import functools
import io
import ipaddress
import json
import logging
import re
import socket
import threading
import time
import uuid
from collections import deque
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Deque, Dict, Iterator, List, Optional, Sequence, Tuple

import httpx
from google.protobuf.json_format import MessageToDict
from pubsub import pub

from .backups import prepare_restore, save_backup
from .database import MeshDatabase, haversine_m, utc_now_iso
from .models import FleetBlueprint, OperatingMode
from .paths import atomic_write_text
from .profiles import audit_node_config, build_desired_config, diff_config_for_rewrite
from .simulator import SaharaSimulator

_ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
_SECRET_KEY_TOKENS = ("psk", "private_key", "password", "secret", "passkey", "passphrase", "fixed_pin")

# Quoted string bodies with escapes (linear "unrolled" form); the *_OPEN variants also accept a cut-off tail
_DQ_OPEN = r'"[^"\\]*(?:\\.[^"\\]*)*(?:"|\\?\Z)'
_SQ_OPEN = r"'[^'\\]*(?:\\.[^'\\]*)*(?:'|\\?\Z)"
# Python bytes literals. "skip" steps over whole `key: "..."` strings so a b" inside one is not misread.
_BYTES_LITERAL_RE = re.compile(
    r"""(?P<skip>(?<=: )(?:"[^"\\]*(?:\\.[^"\\]*)*"|'[^'\\]*(?:\\.[^'\\]*)*'))"""
    r"|(?:^|(?<=[\s:=(\[{,]))[bB](?:" + _SQ_OPEN + "|" + _DQ_OPEN + ")",
    re.DOTALL,
)
_KEYED_SECRET_RE = re.compile(
    r"""(?P<key>(?:psk|private_?key|password|passphrase|passkey|secret|fixed_?pin)s?["']?\s*[:=]\s*)"""
    r"(?P<value>b?" + _DQ_OPEN + "|b?" + _SQ_OPEN + r"""|[^"'\s,{}\[\]]+)""",
    re.IGNORECASE | re.DOTALL,
)
# Protobuf text prints admin message bytes under these names
_KEYED_BLOB_RE = re.compile(
    r"""(?<![A-Za-z0-9_])(?P<key>(?:payload(?:_?chunk)?|encrypted|data)["']?\s*:\s*)"""
    r"(?P<value>b?" + _DQ_OPEN + "|b?" + _SQ_OPEN + ")",
    re.IGNORECASE | re.DOTALL,
)
_HEX_DUMP_RE = re.compile(
    r"(?<![0-9A-Za-z])(?:[0-9a-fA-F]{16,}|(?:[0-9a-fA-F]{2}[ :]){7,}[0-9a-fA-F]{2})(?![0-9A-Za-z])"
)
_BASE64_KEY_RE = re.compile(
    r"(?<![A-Za-z0-9+/_-])(?:[A-Za-z0-9+/_-]{43}=|[A-Za-z0-9+/_-]{22}==)(?![A-Za-z0-9+/=_-])"
)
_CHANNEL_URL_RE = re.compile(r"""(meshtastic\.org/e/[^\s#'"]*#)[A-Za-z0-9_+/=%-]+""", re.IGNORECASE)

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


_OTA_ACK_TIMEOUT_SECS = 45.0
_OTA_ATTEMPTS = 2
# NAK reasons that only say delivery was not confirmed, not that the node refused the request
_UNCONFIRMED_NAKS = {"MAX_RETRANSMIT", "TIMEOUT", "NO_RESPONSE"}
_AEAD_UNSUPPORTED_NOTE = (
    "use_aead not exposed in installed meshtastic Python protobuf wheel; set AEAD in Android/Web 2.8 app if needed."
)


_logger = logging.getLogger(__name__)

# The radio is on the local network; anything else (loopback, link-local, public) is refused
_RADIO_NETWORKS = tuple(
    ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7")
)
_HOSTNAME_RE = re.compile(r"[A-Za-z0-9_](?:[A-Za-z0-9_-]{0,62})(?:\.[A-Za-z0-9_-]{1,63})*\.?")
_CSV_MAX_BYTES = 16 * 1024 * 1024
_CSV_DEADLINE_SECS = 60.0
# One message for every failure, so that the pull cannot be used to probe the network
_CSV_PULL_ERROR = (
    "No rangetest.csv could be read from that address. Enter the radio's private-network IP address "
    "or host name (no port) and check that its Wi-Fi is on."
)


def _resolve_radio_address(host: str, port: int) -> str:
    """Resolve a bare IP or host name to a private-network address, preferring IPv4."""
    try:
        ipaddress.ip_address(host)
        valid = "%" not in host
    except ValueError:
        valid = len(host) <= 253 and _HOSTNAME_RE.fullmatch(host) is not None
    if not valid:
        raise ValueError("Not a bare IP address or host name.")
    allowed = []
    for info in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM):
        ip = ipaddress.ip_address(info[4][0])
        ip = getattr(ip, "ipv4_mapped", None) or ip
        if any(ip in net for net in _RADIO_NETWORKS):
            allowed.append(ip)
    if not allowed:
        raise ValueError("Host does not resolve to a private-network address.")
    return str(min(allowed, key=lambda a: a.version))


def _fetch_radio_csv(host: str, scheme: str, timeout_secs: float) -> str:
    """Download rangetest.csv from a radio, connecting to the exact address that was checked."""
    deadline = time.monotonic() + _CSV_DEADLINE_SECS
    ip = _resolve_radio_address(host, 443 if scheme == "https" else 80)
    url = f"{scheme}://{f'[{ip}]' if ':' in ip else ip}/rangetest.csv"
    headers = {"Host": f"[{host}]" if ":" in host else host}
    extensions = {"sni_hostname": host} if scheme == "https" else {}
    body = bytearray()
    with httpx.Client(timeout=timeout_secs, trust_env=False, follow_redirects=False) as client:
        with client.stream("GET", url, headers=headers, extensions=extensions) as resp:
            if resp.status_code != 200:
                raise ValueError(f"HTTP status {resp.status_code}")
            for chunk in resp.iter_bytes():
                body.extend(chunk)
                if len(body) > _CSV_MAX_BYTES:
                    raise ValueError("Response is too large.")
                if time.monotonic() > deadline:
                    raise ValueError("Download took too long.")
    text = body.decode("utf-8", errors="replace").lstrip("\ufeff")
    header = next(csv.reader(io.StringIO(text)), [])
    if "rx lat" not in header or "rx long" not in header:
        raise ValueError("Response is not a rangetest.csv.")
    return text


class _AdminTimeout(RuntimeError):
    """No conclusive reply to an admin request within the deadline."""


class _AdminLinkDown(RuntimeError):
    """The local radio link dropped or was replaced during an admin request."""


class _AdminNak(RuntimeError):
    def __init__(self, reason: str) -> None:
        super().__init__(f"Radio refused the request: {reason}")
        self.reason = reason


class _CommitUnknown(RuntimeError):
    uncertain = True


class RadioBusy(RuntimeError):
    """Another exclusive radio operation is running."""


class OperationCancelled(RuntimeError):
    """The radio was disconnected while an operation was running."""


class ConnectBusy(RadioBusy):
    """Another connection attempt is still pending."""


class ConnectCancelled(RuntimeError):
    """The user cancelled a pending connection attempt."""


_EXERCISE_GAP_SECS = 2.0
_EXERCISE_COLLECT_SECS = 6.0
_CONNECT_TIMEOUT_SECS = 120.0
_CANCEL_WAIT_SECS = 6.0
_CANCELLED_MESSAGE = "Connection attempt cancelled."
_SDK_EXIT_MESSAGE = (
    "The Meshtastic library aborted the request (for example an unknown node ID, or a radio that is not ready). "
    "The server console has its message."
)


def _guard_sdk_exit(func: Callable[..., Any]) -> Callable[..., Any]:
    """The SDK calls sys.exit() on some errors; SystemExit would otherwise take the server down."""

    @functools.wraps(func)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        try:
            return func(*args, **kwargs)
        except SystemExit as exc:
            raise RuntimeError(_SDK_EXIT_MESSAGE) from exc

    return wrapper


def _exclusive(name: str) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """Run a RadioManager method as the only active radio operation."""

    def decorate(func: Callable[..., Any]) -> Callable[..., Any]:
        @functools.wraps(func)
        def wrapper(self: Any, *args: Any, **kwargs: Any) -> Any:
            with self.operation(name):
                return func(self, *args, **kwargs)

        return wrapper

    return decorate


class _Operation:
    def __init__(self, name: str) -> None:
        self.name = name
        self.thread_id = threading.get_ident()
        self.cancelled = threading.Event()
        self.finished = threading.Event()

    def cancelled_error(self) -> OperationCancelled:
        return OperationCancelled(f"{self.name} cancelled: the radio was disconnected.")


def _close_iface(iface: Any, timeout: float = 5.0) -> None:
    """Close an SDK interface without letting a hung close() block the caller."""
    if iface is None:
        return
    # Release any thread waiting for TX queue space, which the SDK does without a limit
    try:
        queue = getattr(iface, "queue", None)
        if queue is not None:
            queue.clear()
        iface.queueStatus = None
    except Exception:
        pass

    def run() -> None:
        try:
            iface.close()
        except BaseException:
            pass

    thread = threading.Thread(target=run, daemon=True, name="iface-close")
    thread.start()
    thread.join(timeout)


def _mark_unverified(audit: Dict[str, Any]) -> Dict[str, Any]:
    """Downgrade an audit of values that were sent to the radio but never read back from it."""
    note = "Sent to the radio but not confirmed; reconnect and run Verify."
    checks = [
        {**c, "status": "warn", "note": f"{c.get('note') or ''} {note}".strip()} if c["status"] == "pass" else c
        for c in audit["checks"]
    ]
    return {
        **audit,
        "checks": checks,
        "passed": 0,
        "warned": sum(1 for c in checks if c["status"] == "warn"),
        "failed": sum(1 for c in checks if c["status"] == "fail"),
        "ready": False,
        "verified": False,
    }


class _LinkAttempt:
    def __init__(self, target: str) -> None:
        self.target = target
        self.cancelled = threading.Event()
        self.finished = threading.Event()


def _aead_supported() -> bool:
    from meshtastic.protobuf import channel_pb2

    return "use_aead" in channel_pb2.ChannelSettings.DESCRIPTOR.fields_by_name


def _mode_patch(
    bp: FleetBlueprint,
    mode: OperatingMode,
    node_id: str,
    current_role: str,
    current_rebroadcast: str,
) -> Dict[str, Any]:
    """Minimal LoRa + rebroadcast + Ch 1 delta for a mode switch (``bp`` already carries mode/preset)."""
    secure = mode == "offgrid_secure"
    key = next(
        (k for k, p in bp.profiles.items() if p.bound_node_id and p.bound_node_id.lower() == node_id.lower()),
        None,
    )
    if key is not None:
        rebroadcast = build_desired_config(bp, key, mode=mode)["device"]["rebroadcast_mode"]
    elif current_role == "TAK_TRACKER" or current_rebroadcast == "NONE":
        rebroadcast = "NONE"
    else:
        rebroadcast = "LOCAL_ONLY" if secure else "ALL"

    return {
        "lora": {
            "use_preset": True,
            "modem_preset": bp.secure_preset if secure else bp.public_preset,
            "channel_num": bp.channel_num,
        },
        "device": {"rebroadcast_mode": rebroadcast},
        "channels": [
            {
                "index": 1,
                "role": "DISABLED" if secure else "SECONDARY",
                "settings": {
                    "name": "" if secure else bp.public_channel_name[:11],
                    "psk": "" if secure else (bp.public_psk or "AQ=="),
                    "uplink_enabled": False,
                    "downlink_enabled": False,
                    "module_settings": {"position_precision": 0, "is_muted": True},
                },
            }
        ],
    }


def _summarize_mode_results(target: str, mode: OperatingMode, results: List[Dict[str, Any]]) -> Dict[str, Any]:
    ok_ids = [r["node_id"] for r in results if r.get("ok")]
    failed = [r["node_id"] for r in results if not r.get("ok")]
    return {
        "ok": bool(results) and not failed,
        "partial": bool(ok_ids) and bool(failed),
        "failed_node_ids": failed,
        "aead_applied": not any(r.get("aead_applied") is False for r in results),
        "target": target,
        "mode": mode,
        "results": results,
    }


def _mask_keyed_value(match: "re.Match[str]") -> str:
    value = match["value"]
    quote = next((c for c in value[:2] if c in "\"'"), "")
    inner = value
    if quote:
        inner = value[value.index(quote) + 1 :]
        if inner.endswith(quote):
            inner = inner[:-1]
    if inner in ("", "***", "default", "(empty)"):
        return match[0]
    return f"{match['key']}{quote}***{quote}"


def _scrub_inline_secrets(text: str) -> str:
    text = _BYTES_LITERAL_RE.sub(lambda m: m["skip"] or "b'***'", text)
    text = _KEYED_SECRET_RE.sub(_mask_keyed_value, text)
    text = _KEYED_BLOB_RE.sub(_mask_keyed_value, text)
    text = _HEX_DUMP_RE.sub("***", text)
    text = _BASE64_KEY_RE.sub("***", text)
    return _CHANNEL_URL_RE.sub(r"\1***", text)


def _redact_value(key: str, value: Any) -> str:
    lk = key.lower()
    if any(tok in lk for tok in _SECRET_KEY_TOKENS):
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
    if isinstance(value, list):
        if any(tok in lk for tok in ("admin_key", "key")):
            return f"[{len(value)} key(s)]"
        return f"[{len(value)} item(s)]"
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
    # An all-default module needs the SetInParent below, or the "turn it off" write may carry no section
    if m_name in _SDK_WRITE_CONFIG_MODULES and getattr(node.moduleConfig, m_name).ByteSize() != 0:
        node.writeConfig(m_name)
        return
    from meshtastic.protobuf import admin_pb2

    p = admin_pb2.AdminMessage()
    if not hasattr(p.set_module_config, m_name):
        raise ValueError(f"Module '{m_name}' is not supported by installed meshtastic protobuf wheel.")
    if hasattr(node, "ensureSessionKey"):
        node.ensureSessionKey()
    getattr(p.set_module_config, m_name).CopyFrom(getattr(node.moduleConfig, m_name))
    getattr(p.set_module_config, m_name).SetInParent()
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
                # Convert everything first: a bad item must not leave the list emptied
                items = [
                    base64.b64decode(item) if desc.type == desc.TYPE_BYTES and isinstance(item, str) else item
                    for item in value
                ]
                repeated = getattr(msg, field_name)
                previous = list(repeated)
                del repeated[:]
                try:
                    repeated.extend(items)
                except Exception:
                    del repeated[:]
                    repeated.extend(previous)
                    raise
                return True
            return False
        if desc.message_type is not None and isinstance(value, dict):
            sub = getattr(msg, field_name)
            sub.SetInParent()
            results = [_safe_set_proto_field(sub, k, v) for k, v in value.items()]
            return all(results)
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


_MAX_ADMIN_KEYS = 3


def _admin_key_b64(value: str) -> str:
    """Canonical base64 of a 32-byte admin public key. Errors never contain the key."""
    s = "".join(str(value).split())
    if s.lower().startswith("base64:"):
        s = s[7:]
    body = s.rstrip("=").replace("-", "+").replace("_", "/")
    try:
        raw = base64.b64decode(body + "=" * (-len(body) % 4), validate=True)
    except ValueError:
        raise ValueError("Admin public key is not valid base64.") from None
    if len(raw) != 32:
        raise ValueError(f"Admin public key must decode to 32 bytes (got {len(raw)}).")
    return base64.b64encode(raw).decode("ascii")


def _merge_admin_keys(current: Sequence[str], wanted: Sequence[str]) -> Tuple[List[str], List[str]]:
    """Radio's own keys first, then new ones. Returns (merged, dropped_for_lack_of_space)."""
    keys = list(dict.fromkeys(k for k in [*current, *wanted] if k))
    return keys[:_MAX_ADMIN_KEYS], keys[_MAX_ADMIN_KEYS:]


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


class RadioManager:
    """Manages active Meshtastic transport (Serial / TCP / BLE / Demo) and logging."""

    def __init__(
        self,
        db: MeshDatabase,
        blueprint_getter: Callable[[], FleetBlueprint],
        event_cb: Optional[Callable[[Dict[str, Any]], None]] = None,
        backups_dir: Optional[Path] = None,
    ) -> None:
        self.db = db
        self.get_blueprint = blueprint_getter
        self._event_cb = event_cb or (lambda _evt: None)
        self.backups_dir = backups_dir
        self._lock = threading.RLock()
        self._ops_lock = threading.RLock()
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
        # Routing NAKs (e.g. PKI_SEND_FAIL_PUBLIC_KEY, RATE_LIMIT_EXCEEDED) returned for our admin writes
        self._nak_events: Deque[Dict[str, Any]] = deque(maxlen=200)
        self._op: Optional[_Operation] = None  # the active exclusive operation
        self._local = threading.local()
        self._attempt: Optional[_LinkAttempt] = None
        self._pending_iface: Any = None
        self._link_gen = 0  # bumped by every connect/disconnect
        self._dirty_iface: Any = None  # interface whose config cache holds unverified writes
        self._demo_db: Optional[MeshDatabase] = None
        self._demo_db_lock = threading.Lock()
        self._packet_error_lock = threading.Lock()
        self._packet_error_count = 0
        self._last_packet_error: Optional[Dict[str, str]] = None

    @property
    def demo_db_path(self) -> Path:
        return self.db.db_path.with_name(f"{self.db.db_path.stem}_demo.db")

    def _demo_database(self) -> MeshDatabase:
        with self._demo_db_lock:
            if self._demo_db is None:
                self._demo_db = MeshDatabase(
                    db_path=self.demo_db_path, logs_dir=self.db.logs_dir / "demo", is_demo=True
                )
            return self._demo_db

    @property
    def active_db(self) -> MeshDatabase:
        return self._demo_database() if self.transport == "demo" else self.db

    def close(self) -> None:
        self.disconnect()
        with self._demo_db_lock:
            if self._demo_db is not None:
                self._demo_db.close()
                self._demo_db = None

    def set_event_callback(self, cb: Callable[[Dict[str, Any]], None]) -> None:
        self._event_cb = cb

    def _emit(self, evt: Dict[str, Any]) -> None:
        try:
            self._event_cb(evt)
        except Exception:
            pass

    # ---------- Exclusive operations & cancellation ----------

    @contextmanager
    def operation(self, name: str) -> Iterator[None]:
        """Hold the radio for one operation. Nested use on the same thread joins the outer one."""
        current = getattr(self._local, "op", None)
        if current is not None:
            if current is not self._op:
                raise current.cancelled_error()
            yield
            return
        with self._lock:
            if self._op is not None:
                raise RadioBusy(
                    f"{self._op.name} is in progress. Wait for it to finish, or disconnect to cancel it."
                )
            op = self._op = _Operation(name)
        self._local.op = op
        try:
            yield
        finally:
            with self._lock:
                if self._op is op:
                    self._op = None
            self._local.op = None
            op.finished.set()
            with self._lock:
                transport, iface = self.transport, self.iface
            if transport in ("serial", "tcp", "ble") and not self._link_up(transport, iface):
                self._emit({"type": "connection", "status": self.status()})

    def _check_op(self) -> None:
        op = getattr(self._local, "op", None)
        if op is not None and op.cancelled.is_set():
            raise op.cancelled_error()

    def _abandoned(self) -> bool:
        """True on a thread whose operation was given up on by disconnect."""
        op = getattr(self._local, "op", None)
        return op is not None and op is not self._op

    def _op_sleep(self, secs: float) -> None:
        # Counted rather than timed, so that a stubbed time.sleep cannot turn this into a busy loop
        remaining = float(secs)
        self._check_op()
        while remaining > 0:
            chunk = min(0.25, remaining)
            time.sleep(chunk)
            remaining -= chunk
            self._check_op()

    def _link_up(self, transport: str, iface: Any) -> bool:
        if transport == "demo":
            return self.simulator is not None
        if transport == "disconnected" or iface is None:
            return False
        ev = getattr(iface, "isConnected", None)
        if ev is None or not hasattr(ev, "is_set"):
            return True
        return bool(ev.is_set())

    def _require_link(self) -> Any:
        """The live hardware interface; use the returned object rather than re-reading self.iface."""
        with self._lock:
            self._check_op()
            if self.iface is None:
                raise RuntimeError("No radio connected.")
            self._ensure_live_link()
            return self.iface

    # ---------- Live Operation Progress & Debug Log Buffer ----------

    def log_op(
        self,
        level: str,
        stage: str,
        message: str,
        detail: str = "",
        verbose: bool = False,
    ) -> Dict[str, Any]:
        with self._ops_lock:
            self._ops_seq += 1
            entry = {
                "seq": self._ops_seq,
                "ts": utc_now_iso(),
                "level": level,  # info | ok | warn | error | debug
                "stage": stage,
                "message": _scrub_inline_secrets(str(message))[:400],
                "detail": _scrub_inline_secrets(str(detail))[:500] if detail else "",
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
        if self._abandoned():
            return ""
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
        if self._abandoned():
            return
        detail = _scrub_inline_secrets(str(detail)) if detail else ""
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
        if self._abandoned():
            return
        detail = _scrub_inline_secrets(str(detail)) if detail else ""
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
        if self._abandoned():
            return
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

    def status(self) -> Dict[str, Any]:
        with self._lock:
            transport = self.transport
            target = self.connection_target
            connected_at = self.connected_at
            simulator = self.simulator
            iface = self.iface
            attempt = self._attempt
        local_info: Dict[str, Any] = {}
        if transport == "demo" and simulator:
            local_info = simulator.get_local_info()
        elif iface is not None:
            local_info = self._read_local_info_from_iface()
        if local_info:
            from .device_catalog import detect_hardware_class

            local_info["detected_hardware_class"] = detect_hardware_class(local_info.get("hw_model") or "")
        connecting = attempt is not None and transport == "disconnected"
        link_up = self._link_up(transport, iface)
        link_down = transport in ("serial", "tcp", "ble") and not link_up
        busy = self._op is not None
        active_db = self.active_db
        with self._packet_error_lock:
            packet_errors = {
                "count": self._packet_error_count,
                "last": dict(self._last_packet_error) if self._last_packet_error else None,
                "jsonl_failed": active_db.jsonl_errors,
            }
        return {
            "packet_errors": packet_errors,
            "connected": link_up,
            "reconnecting": link_down and busy,
            "link_lost": link_down and not busy,
            "connecting": connecting,
            "pending_target": attempt.target if connecting else "",
            "transport": transport,
            "target": target,
            "connected_at": connected_at,
            "last_error": self._last_error,
            "local_node": local_info,
            "db_stats": self.active_db.get_stats(),
        }

    def _open_link(
        self,
        transport: str,
        *,
        cancelled: Callable[[], bool],
        timeout: float,
        port: Optional[str] = None,
        host: Optional[str] = None,
        tcp_port: int = 4403,
        ble_address: Optional[str] = None,
    ) -> Any:
        """Open a hardware link in a daemon worker so that it can be cancelled or timed out."""
        done = threading.Event()
        guard = threading.Lock()
        state: Dict[str, Any] = {"iface": None, "error": None, "abandoned": False}
        debug_out = self._radio_debug_stream

        def record(iface: Any) -> None:
            with guard:
                state["iface"] = iface
                if state["abandoned"]:
                    raise ConnectCancelled(_CANCELLED_MESSAGE)
                self._pending_iface = iface

        def open_ble() -> None:
            from meshtastic.ble_interface import BLEInterface

            class _CancellableBLE(BLEInterface):
                def __init__(inner, address: Optional[str]) -> None:
                    inner._exit_handler = lambda: None  # close() needs it even if __init__ fails
                    record(inner)
                    super().__init__(address)

                def connect(inner, address: Optional[str] = None) -> Any:
                    client = super().connect(address)
                    if state["abandoned"]:
                        try:
                            client.disconnect()
                        finally:
                            client.close()
                        raise ConnectCancelled(_CANCELLED_MESSAGE)
                    return client

            _CancellableBLE(ble_address or None)

        def worker() -> None:
            try:
                if transport == "ble":
                    open_ble()
                    return
                if transport == "serial":
                    from meshtastic.serial_interface import SerialInterface

                    iface = SerialInterface(devPath=port, debugOut=debug_out, connectNow=False)
                else:
                    from meshtastic.tcp_interface import TCPInterface

                    iface = TCPInterface(hostname=host, portNumber=tcp_port, debugOut=debug_out, connectNow=False)
                record(iface)
                iface.connect()
                iface.waitForConfig()
            except BaseException as exc:
                state["error"] = exc
            finally:
                with guard:
                    orphaned = state["abandoned"]
                    done.set()
                if orphaned:
                    _close_iface(state["iface"])

        threading.Thread(target=worker, daemon=True, name="radio-connect").start()
        opened = False
        try:
            deadline = time.monotonic() + timeout
            while not done.wait(0.1):
                if cancelled():
                    raise ConnectCancelled(_CANCELLED_MESSAGE)
                if time.monotonic() >= deadline:
                    raise RuntimeError(f"Timed out after {timeout:g}s waiting for the radio to answer.")
            if cancelled():
                raise ConnectCancelled(_CANCELLED_MESSAGE)
            error = state["error"]
            if isinstance(error, SystemExit):
                raise RuntimeError(_SDK_EXIT_MESSAGE) from error
            if error is not None:
                raise error
            iface = state["iface"]
            ready = getattr(iface, "isConnected", None)
            if ready is None or not ready.is_set() or getattr(iface, "myInfo", None) is None:
                raise RuntimeError("No radio answered on this link. Check the cable, address or pairing and retry.")
            opened = True
            return iface
        finally:
            if not opened:
                with guard:
                    state["abandoned"] = True
                    iface = state["iface"]
                if self._pending_iface is iface:
                    self._pending_iface = None
                _close_iface(iface)

    def _release_link(self) -> Tuple[bool, str]:
        """Detach and close the current link. Returns (was_connected, old_target)."""
        with self._lock:
            was_connected = self.transport != "disconnected"
            old_target = self.connection_target
            simulator, self.simulator = self.simulator, None
            iface, self.iface = self.iface, None
            stream, self._radio_debug_stream = self._radio_debug_stream, None
            self.transport = "disconnected"
            self.connection_target = ""
            self.connected_at = None
            self._dirty_iface = None
        if simulator:
            simulator.stop()
        _close_iface(iface)
        if stream:
            try:
                stream.flush()
            except Exception:
                pass
        self._detach_sdk_logging()
        return was_connected, old_target

    def _clear_attempt(self, attempt: _LinkAttempt) -> None:
        with self._lock:
            if self._attempt is attempt:
                self._attempt = None
                self._pending_iface = None

    def _check_no_attempt(self) -> None:
        if self._attempt is not None:
            raise ConnectBusy("Another connection attempt is already in progress. Cancel it first.")

    @_guard_sdk_exit
    def connect(
        self,
        transport: str,
        port: Optional[str] = None,
        host: Optional[str] = None,
        tcp_port: int = 4403,
        ble_address: Optional[str] = None,
    ) -> Dict[str, Any]:
        if transport == "demo":
            target_label = "5-Radio Convoy Demo Simulator"
        elif transport == "serial":
            target_label = port or "auto-serial"
        elif transport == "tcp":
            target_label = f"{host}:{tcp_port}"
        else:
            target_label = ble_address or "auto-ble"
        attempt = _LinkAttempt(target_label)
        with self._lock:
            self._check_no_attempt()  # before the busy check, to keep the "Cancel it first" message
        with self.operation("Connecting"):
            with self._lock:
                self._check_no_attempt()
                self._attempt = attempt
                self._link_gen += 1
                if self._local.op.cancelled.is_set():
                    attempt.cancelled.set()
            try:
                return self._run_connect(attempt, transport, port, host, tcp_port, ble_address)
            finally:
                self._clear_attempt(attempt)
                attempt.finished.set()

    def _run_connect(
        self,
        attempt: _LinkAttempt,
        transport: str,
        port: Optional[str],
        host: Optional[str],
        tcp_port: int,
        ble_address: Optional[str],
    ) -> Dict[str, Any]:
        target_label = attempt.target
        self._release_link()  # must not cancel this attempt
        self._last_error = ""
        self._begin_op(
            "connect",
            f"Connecting via {transport.upper()} ({target_label})",
            [
                ("open", "Open Link"),
                ("handshake", "Handshake & NodeDB"),
                ("ready", "Ready"),
            ],
        )
        iface: Any = None
        simulator: Optional[SaharaSimulator] = None
        published = False
        try:
            self._emit({"type": "connection", "status": self.status()})
            if transport == "demo":
                self._step_start("open", "Starting 5-radio convoy demo simulator")
                simulator = SaharaSimulator(self._demo_database(), self.get_blueprint, self._emit)
                simulator.start()
                self._step_done("open", "done", "Simulator thread started")
                self._step_start("handshake", "Seeding convoy demo fleet")
                target = target_label
            elif transport in ("serial", "tcp", "ble"):
                self._ensure_pubsub()
                self._attach_sdk_logging()
                self._radio_debug_stream = _OpsLogStream(self.log_op)
                self._step_start("open", f"Opening {transport.upper()} target {target_label}")
                target = target_label
                if transport == "serial" and not port:
                    from meshtastic.util import findPorts

                    ports = findPorts(True)
                    if not ports:
                        raise RuntimeError(
                            "No Meshtastic radio found on any serial port. Plug it in with a data cable, press Scan and retry."
                        )
                    if len(ports) > 1:
                        raise RuntimeError(
                            f"Several serial ports detected ({', '.join(ports)}). Pick one in the port list and retry."
                        )
                    port = target = ports[0]
                if transport == "tcp" and not host:
                    raise ValueError("Host/IP required for TCP/Wi-Fi connection.")
                iface = self._open_link(
                    transport,
                    port=port,
                    host=host,
                    tcp_port=tcp_port,
                    ble_address=ble_address,
                    cancelled=attempt.cancelled.is_set,
                    timeout=_CONNECT_TIMEOUT_SECS,
                )
                self._step_done("open", "done", f"Opened {target}")
                self._step_start("handshake", "Syncing NodeDB & device config from radio")
            else:
                raise ValueError(f"Unsupported transport: {transport}")

            with self._lock:
                if attempt.cancelled.is_set():
                    raise ConnectCancelled(_CANCELLED_MESSAGE)
                self.iface = iface
                self.simulator = simulator
                self.transport = transport
                self.connection_target = target
                self.connected_at = utc_now_iso()
                published = True

            if transport == "demo":
                self._step_done("handshake", "done", "5 demo radios online")
                self._step_start("ready", "Reading local node metadata")
            else:
                self._sync_nodedb_from_iface()
                node_cnt = len(getattr(iface, "nodes", None) or {})
                self._step_done("handshake", "done", f"Synced {node_cnt} node(s)")
                self._step_start("ready", "Reading local node identity")
            if attempt.cancelled.is_set():
                raise ConnectCancelled(_CANCELLED_MESSAGE)
            self._clear_attempt(attempt)
            st = self.status()
            ln = st.get("local_node") or {}
            if transport == "demo":
                detail = f"Local node {ln.get('node_id') or ''}"
            else:
                detail = f"{ln.get('long_name') or ln.get('node_id') or 'connected'} • {ln.get('hw_model') or 'hw?'} • fw {ln.get('firmware') or '?'}"
            self._step_done("ready", "done", detail)
            self._finish_op("success", f"Connected to {target}")
            self._emit({"type": "connection", "status": st})
            return st
        except BaseException as exc:
            error: BaseException = RuntimeError(_SDK_EXIT_MESSAGE) if isinstance(exc, SystemExit) else exc
            if not published:
                if simulator:
                    simulator.stop()
                _close_iface(iface)
            if not self._abandoned():  # the current link may belong to a newer attempt
                self._release_link()
                self._last_error = str(error)
            hint = "" if isinstance(error, ConnectCancelled) else _connection_error_hint(transport, error)
            self._step_done(self._ops_state.get("stage") or "open", "error", str(error))
            if hint:
                self.log_op("warn", "connect", hint)
            self._finish_op("error", f"Connect failed: {error}")
            self._clear_attempt(attempt)
            self._emit({"type": "connection", "status": self.status()})
            raise

    def disconnect(self, silent: bool = False) -> None:
        with self._lock:
            self._link_gen += 1
            attempt = self._attempt
            if attempt is not None:
                attempt.cancelled.set()
            op = self._op
            if op is not None:
                op.cancelled.set()
        # Release the link first: this is what unblocks a stuck operation
        was_connected, old_target = self._release_link()
        if op is None or op.thread_id != threading.get_ident():
            deadline = time.monotonic() + _CANCEL_WAIT_SECS
            for pending in (attempt, op):
                if pending is not None:
                    pending.finished.wait(max(0.0, deadline - time.monotonic()))
            if op is not None and not op.finished.is_set() and self._op is op:
                self.log_op("warn", "disconnect", f"{op.name} did not stop in time and was abandoned")
                if self._ops_state.get("active"):
                    self._finish_op("error", str(op.cancelled_error()))
                with self._lock:
                    if self._op is op:
                        self._op = None
        if was_connected and not silent:
            self.log_op("info", "disconnect", f"Disconnected from {old_target or 'radio'}")
        self._emit({"type": "connection", "status": self.status()})

    # ---------- PubSub callbacks (hardware mode) ----------

    def _is_foreign(self, interface: Any) -> bool:
        """True for events from an abandoned or replaced link."""
        return interface is not None and interface is not self.iface and interface is not self._pending_iface

    def _on_conn_established(self, interface: Any = None, topic: Any = pub.AUTO_TOPIC) -> None:
        if self._is_foreign(interface):
            return
        if interface is not None and interface is self._dirty_iface:
            self._dirty_iface = None  # the SDK re-downloaded the config (radio rebooted)
        if self._last_error == "Radio connection lost":
            self._last_error = ""
        self.log_op("ok", "radio", "Meshtastic connection.established event received")
        self._sync_nodedb_from_iface()
        self._emit({"type": "connection", "status": self.status()})

    def _on_conn_lost(self, interface: Any = None, topic: Any = pub.AUTO_TOPIC) -> None:
        if self._is_foreign(interface):
            return
        self._last_error = "Radio connection lost"
        self.log_op("warn", "radio", "Meshtastic connection.lost event received (radio may be rebooting or unplugged)")
        self._emit({"type": "connection", "status": self.status()})

    def _record_packet_error(self, stage: str, exc: Exception, packet: Any) -> None:
        """Count and log a failure to process radio data. Never raises."""
        try:
            data = packet if isinstance(packet, dict) else {}
            decoded = data.get("decoded") if isinstance(data.get("decoded"), dict) else {}
            portnum = str(decoded.get("portnum") or "UNKNOWN")[:40]
            user = data.get("user") if isinstance(data.get("user"), dict) else {}
            sender = str(data.get("fromId") or data.get("from") or user.get("id") or data.get("num") or "?")[:40]
            error = type(exc).__name__
            # Admin messages carry keys, and an exception text can quote them
            if isinstance(packet, dict) and portnum != "ADMIN_APP" and "admin" not in decoded:
                error = f"{error}: {_scrub_inline_secrets(str(exc))}"[:200]
            message = _scrub_inline_secrets(
                f"Could not process radio data ({stage}, portnum={portnum}, from={sender})"
            )
            with self._packet_error_lock:
                self._packet_error_count += 1
                self._last_packet_error = {"ts": utc_now_iso(), "message": message, "error": error}
            _logger.warning("%s: %s", message, error)
            self.log_op("warn", "packet", message, detail=error)
        except Exception:
            _logger.warning("Could not record a packet processing error (%s).", type(exc).__name__)

    def _log_fallback_packet(self, packet: Any) -> None:
        """Keep a row for a packet that could not be processed, so that it does not vanish."""
        if not isinstance(packet, dict):
            return
        try:
            decoded = packet.get("decoded") if isinstance(packet.get("decoded"), dict) else {}
            portnum = "ADMIN_APP" if "admin" in decoded else str(decoded.get("portnum") or "UNKNOWN")

            def number(key: str) -> Any:
                value = packet.get(key)
                return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None

            def node_id(id_key: str, num_key: str) -> str:
                num = packet.get(num_key)
                return str(packet.get(id_key) or (f"!{num:08x}" if isinstance(num, int) else ""))

            try:
                json.dumps(decoded, default=str)
                payload = dict(decoded)
            except (TypeError, ValueError):
                payload = {}
            row = self.db.log_packet({
                "rx_time": number("rxTime"),
                "packet_id": number("id") or "",
                "from_id": node_id("fromId", "from"),
                "to_id": node_id("toId", "to"),
                "channel": number("channel"),
                "portnum": portnum,
                "snr": number("rxSnr"),
                "rssi": number("rxRssi"),
                "hop_start": number("hopStart"),
                "hop_limit": number("hopLimit"),
                "summary": "[processing error]",
                "payload": payload,
            })
            self._emit({"type": "packet", "packet": row})
        except Exception as exc:
            self._record_packet_error("store", exc, packet)

    def _on_node_updated(self, node: Dict[str, Any], interface: Any = None) -> None:
        if self._is_foreign(interface):
            return
        try:
            self._ingest_node_dict(node)
            self._emit({"type": "nodes_updated", "node_id": (node.get("user") or {}).get("id")})
        except Exception as exc:
            self._record_packet_error("node update", exc, node)

    def _on_receive(self, packet: Dict[str, Any], interface: Any = None) -> None:
        if self._is_foreign(interface):
            return
        log_attempted = False
        try:
            from_id =packet.get("fromId") or (f"!{packet['from']:08x}" if "from" in packet else "")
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
            elif portnum == "NODEINFO_APP" or "user" in decoded:
                user = decoded.get("user") or {}
                ni_role = user.get("role") or "CLIENT"
                self.db.upsert_node({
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

            log_attempted = True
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
        except Exception as exc:
            self._record_packet_error("store" if log_attempted else "receive", exc, packet)
            if not log_attempted:
                self._log_fallback_packet(packet)

    def _sync_nodedb_from_iface(self) -> None:
        if not self.iface or not getattr(self.iface, "nodes", None):
            return
        for _, node in list(self.iface.nodes.items()):
            try:
                self._ingest_node_dict(node)
            except Exception as exc:
                self._record_packet_error("node sync", exc, node)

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
        self.db.upsert_node({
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

    def _reopen_iface(self, settle_secs: float = 10.0, wait_secs: float = 60.0) -> bool:
        """Close and re-open the current serial/TCP link so the next read comes from the radio's flash.

        Writing config and then reading ``localNode.localConfig`` only echoes the values we just put into the
        SDK's own cache. After a commit the radio reboots; reconnecting forces a genuine re-read.
        Returns False when the transport cannot be re-opened automatically (BLE / demo).
        """
        with self._lock:
            self._check_op()
            transport, target, gen = self.transport, self.connection_target, self._link_gen
            if transport not in ("serial", "tcp") or not target:
                return False
            old, self.iface = self.iface, None
        _close_iface(old)
        self._op_sleep(settle_secs)  # let the radio finish rebooting / re-enumerating USB
        deadline = time.time() + wait_secs
        last_exc: Optional[BaseException] = None
        def user_changed_link() -> bool:
            return self._link_gen != gen

        cancelled = "Reconnect cancelled: the radio was disconnected or changed by the user."
        while time.time() < deadline:
            self._check_op()
            if user_changed_link():
                raise RuntimeError(cancelled)
            try:
                host, _, tcp_port = target.rpartition(":")
                new_iface = self._open_link(
                    transport,
                    port=target if transport == "serial" else None,
                    host=host if transport == "tcp" else None,
                    tcp_port=int(tcp_port or 4403) if transport == "tcp" else 4403,
                    cancelled=user_changed_link,
                    timeout=max(1.0, min(_CONNECT_TIMEOUT_SECS, deadline - time.time())),
                )
                with self._lock:
                    stale = user_changed_link()
                    if not stale:
                        self.iface = new_iface
                        self._last_error = ""
                        self.connected_at = utc_now_iso()
                    if self._pending_iface is new_iface:
                        self._pending_iface = None
                if not stale:
                    self._sync_nodedb_from_iface()
                    self._emit({"type": "connection", "status": self.status()})
                    return True
            except ConnectCancelled as exc:
                self._check_op()
                raise RuntimeError(cancelled) from exc
            except OperationCancelled:
                raise
            except (Exception, SystemExit) as exc:
                last_exc = exc
                self._op_sleep(2.0)
                continue
            # Outside the retry handling: close what we opened and do not try again
            _close_iface(new_iface)
            self._check_op()
            raise RuntimeError(cancelled)
        message = f"Could not re-open {target} after reboot within {int(wait_secs)}s: {last_exc}"
        with self._lock:
            gave_up = not user_changed_link()
            if gave_up:
                self.transport = "disconnected"
                self.connection_target = ""
                self.connected_at = None
                self._last_error = message
        if gave_up:
            self._emit({"type": "connection", "status": self.status()})
        raise RuntimeError(message)

    def _wait_for_local_pubkey(self, timeout: float = 25.0) -> bool:
        """A freshly flashed radio refuses early local admin writes (PKI_SEND_FAIL_PUBLIC_KEY) until its own
        key is in its NodeDB. Give it a moment to settle before the first write."""
        deadline = time.time() + timeout
        while time.time() < deadline:
            if (self._read_local_info_from_iface() or {}).get("public_key"):
                return True
            self._op_sleep(1.0)
        return False

    def _current_admin_keys(self) -> Optional[List[str]]:
        """Admin keys the radio holds now, or None when its security section was never received."""
        if self.transport == "demo" and self.simulator:
            return list((self.simulator.export_config().get("security") or {}).get("admin_keys") or [])
        lc = getattr(getattr(self.iface, "localNode", None), "localConfig", None)
        if lc is None or not lc.HasField("security"):
            return None
        return [_b64_bytes(k) for k in lc.security.admin_key if k]

    def _read_fixed_coordinates(self) -> Optional[Dict[str, Any]]:
        my_num = getattr(getattr(self.iface, "myInfo", None), "my_node_num", None)
        me = (getattr(self.iface, "nodesByNum", None) or {}).get(my_num) or {}
        pos = me.get("position") or {}
        lat, lon = pos.get("latitude"), pos.get("longitude")
        if lat is None and lon is None:
            return None
        lat, lon = float(lat or 0.0), float(lon or 0.0)
        if lat == 0 and lon == 0:
            return None
        return {"latitude": lat, "longitude": lon, "altitude": int(pos.get("altitude") or 0)}

    def _reread_and_heal(
        self, desired: Dict[str, Any], notes: List[str], max_passes: int = 3, full: bool = False
    ) -> List[str]:
        """Re-open the link, read the radio's real config, and re-write anything it did not keep.

        Returns the list of sections that had to be re-written (empty when the first write fully stuck).
        """
        self._check_op()
        healed: List[str] = []
        for attempt in range(1, max_passes + 1):
            if not self._reopen_iface():
                notes.append("Link cannot be re-opened automatically on this transport; reconnect and run Verify to confirm the write.")
                return healed
            actual = self.export_current_config()
            patch = diff_config_for_rewrite(desired, actual, full=full)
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
            self._op_sleep(3.0)  # back off (firmware rate-limits admin writes)
            node = self._require_link().localNode
            self._apply_config_to_node(node, patch, notes, emit_steps=False, simulated=False)
        return healed

    def export_current_config(self) -> Dict[str, Any]:
        with self._lock:
            self._check_op()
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
                # Only modules actually received; false/0 values are recorded explicitly
                if m_name in mc.DESCRIPTOR.fields_by_name and mc.HasField(m_name):
                    try:
                        modules[m_name] = MessageToDict(
                            getattr(mc, m_name),
                            preserving_proto_field_name=True,
                            always_print_fields_with_no_presence=True,
                        )
                    except Exception:
                        self.log_op("warn", "export", f"Could not export module {m_name}")

            out: Dict[str, Any] = {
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
            coords = self._read_fixed_coordinates() if lc.position.fixed_position else None
            if coords:
                out["fixed_coordinates"] = coords
            return out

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
        self._check_op()
        if not simulated:
            self._dirty_iface = self.iface  # the SDK cache now holds values the radio has not confirmed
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
            self._check_op()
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
                    if not present and not (step_key == "cfg_position" and cfg.get("fixed_coordinates")):
                        self._step_done(step_key, "skipped", "No changes")
                        continue
                    self._step_start(step_key, ", ".join(present) or "fixed coordinates")

                step_warn = ""
                written_secs: List[str] = []
                for section in present:
                    self._check_op()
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
                    for fk, fv in sec_data.items():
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

                coords = cfg.get("fixed_coordinates") if step_key == "cfg_position" else None
                self._check_op()
                if coords and (cfg.get("position") or {}).get("fixed_position", True):
                    if simulated:
                        self.log_op("debug", "position", "Fixed position coordinates set", verbose=True)
                    else:
                        try:
                            node.setFixedPosition(
                                round(float(coords["latitude"]) * 1e7),
                                round(float(coords["longitude"]) * 1e7),
                                int(coords.get("altitude") or 0),
                            )
                            written_secs.append("fixed coordinates")
                        except (Exception, SystemExit) as exc:
                            msg = f"Fixed position write note: {exc}"
                            notes.append(msg)
                            step_warn = step_warn or str(exc)
                            self.log_op("warn", "position", msg)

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
                self._check_op()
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
                self._check_op()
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
                            note = _AEAD_UNSUPPORTED_NOTE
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
                        self._check_op()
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
            op = getattr(self._local, "op", None)
            if op is not None and op.cancelled.is_set():
                if emit_steps:
                    self._step_done("tx_commit", "error", "Cancelled, nothing was committed")
            elif in_tx and not simulated and hasattr(node, "commitSettingsTransaction"):
                try:
                    self._ensure_live_link()  # a closed link would silently swallow the commit
                    node.commitSettingsTransaction()
                    if emit_steps:
                        self._step_done("tx_commit", "done", "Committed — radio may reboot briefly")
                except (Exception, SystemExit) as exc:
                    notes.append(f"Commit note: {exc}")
                    if emit_steps:
                        self._step_done("tx_commit", "warn", str(exc))
            elif emit_steps:
                self._step_done("tx_commit", "done", "Simulator settings committed" if simulated else "Writes committed individually")

    def _cache_unverified(self) -> bool:
        return self.iface is not None and self._dirty_iface is self.iface

    def _write_failures(self, notes: List[str], started: float) -> List[str]:
        """Write errors and refusals for writes that cannot be verified by re-reading."""
        self._op_sleep(2.0)  # NAKs arrive asynchronously
        failures = [n for n in notes if "write note" in n or "Commit note" in n]
        failures += [
            f"NAK {e['error']}"
            for e in list(self._nak_events)
            if e["ts"] >= started and e["error"] not in _UNCONFIRMED_NAKS
        ]
        return failures

    # ---------- High-Level Operations ----------

    @_guard_sdk_exit
    @_exclusive("Backup")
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

    def _prepare_restore_writes(self, cfg: Dict[str, Any], mode: str, notes: List[str]) -> None:
        """Adjust a restore snapshot for the connected radio before anything is written."""
        sec = cfg.get("security")
        if isinstance(sec, dict) and sec:
            current = self._current_admin_keys()
            if current is None and mode == "settings_only":
                cfg.pop("security")
                notes.append("Security settings were not restored: the radio has not reported its current keys.")
            else:
                wanted = [_admin_key_b64(k) for k in sec.get("admin_keys") or [] if k]
                merged, dropped = _merge_admin_keys(current or [], wanted)
                if merged:
                    sec["admin_keys"] = merged
                else:
                    sec.pop("admin_keys", None)
                if dropped:
                    notes.append(
                        f"{len(dropped)} admin key(s) from the backup did not fit; the radio's current keys were kept."
                    )

        if self.transport == "demo" or not self.iface:
            return
        lc = self._require_link().localNode.localConfig
        net = cfg.get("network")
        if self.transport == "tcp" and isinstance(net, dict) and lc.network.wifi_enabled:
            turns_off = "wifi_enabled" in net and not net["wifi_enabled"]
            changes = any(
                k in net and str(net[k] or "") != str(getattr(lc.network, k))
                for k in ("wifi_ssid", "wifi_psk")
            )
            if turns_off or changes:
                raise ValueError(
                    "Connected over Wi-Fi/TCP — this backup changes or disables Wi-Fi and would drop your session. "
                    "Connect by USB Serial to restore it."
                )
        if (cfg.get("position") or {}).get("fixed_position") and not cfg.get("fixed_coordinates"):
            if not self._read_fixed_coordinates():
                notes.append(
                    "Fixed Position restored, but neither the backup nor the radio has coordinates. "
                    "Enter latitude and longitude in the profile and provision."
                )

    @_guard_sdk_exit
    @_exclusive("Restore")
    def restore_backup(self, filename: str, mode: str, confirm_key_overwrite: bool) -> Dict[str, Any]:
        self._begin_op(
            "restore",
            f"Restoring backup {filename} ({mode})",
            [("guard", "Key-Guard Check"), ("apply", "Write Snapshot"), ("verify", "Verify")],
        )
        step = "guard"
        try:
            self._step_start("guard", "Checking public key SHA-256 fingerprint")
            info = self.status().get("local_node") or {}
            allowed, msg, cfg, guard = prepare_restore(
                filename=filename,
                target_node_info=info,
                restore_mode=mode,
                confirm_key_overwrite=confirm_key_overwrite,
                backups_dir=self.backups_dir,
            )
            if not allowed or cfg is None:
                self._step_done("guard", "warn", "Blocked by Key-Guard")
                self._finish_op("warn", msg)
                return {"ok": False, "blocked": True, "message": msg, "guard": guard}
            self._step_done("guard", "done", f"Match={guard.get('identity_match')} • mode={mode}")

            step = "apply"
            self._step_start("apply", "Applying snapshot to radio")
            demo = self.transport == "demo" and self.simulator is not None
            if not demo and not self.iface:
                self._step_done("apply", "error", "No radio connected")
                self._finish_op("error", "No radio connected.")
                return {"ok": False, "message": "No radio connected.", "guard": guard}
            if not demo:
                self._require_link()

            notes: List[str] = []
            verified = True
            self._prepare_restore_writes(cfg, mode, notes)
            rereadable = not demo and self.transport in ("serial", "tcp")
            started = time.time()
            if demo:
                self.simulator.apply_config(cfg)
            else:
                self._apply_config_to_node(self._require_link().localNode, cfg, notes)
                if not rereadable:
                    failures = self._write_failures(notes, started)
                    if failures:
                        raise RuntimeError("; ".join(failures))
            self._step_done("apply", "warn" if notes else "done", f"{len(notes)} note(s)" if notes else "Snapshot applied")

            step = "verify"
            if demo:
                self._step_done("verify", "skipped", "Simulator — nothing to re-read")
            elif not rereadable:
                verified = False
                msg = f"{msg} Not verified: reconnect and run Verify."
                self._step_done("verify", "warn", "Not re-read on this transport")
            else:
                self._step_start("verify", "Waiting for the radio to reboot, then re-reading its real config")
                self._reread_and_heal(cfg, notes, full=True)
                actual = self.export_current_config()
                missing = diff_config_for_rewrite(cfg, actual, full=True)
                if missing:
                    names: List[str] = []
                    for key, value in missing.items():
                        names.extend(f"modules.{m}" for m in value) if key == "modules" else names.append(key)
                    raise RuntimeError(f"Restore incomplete: radio did not keep {', '.join(sorted(names))}.")
                unread = sorted(m for m in (cfg.get("modules") or {}) if m not in (actual.get("modules") or {}))
                if unread:
                    notes.append(f"Sent but could not be read back to verify: {', '.join(unread)}.")
                self._step_done("verify", "warn" if unread else "done", "Config re-read from the radio matches")

            warned = bool(notes) or not verified
            self._finish_op("warn" if warned else "success", f"Restore completed: {filename}")
            return {"ok": True, "blocked": False, "message": msg, "guard": guard, "notes": notes, "verified": verified}
        except (Exception, SystemExit) as exc:
            self._step_done(step, "error", str(exc))
            self._finish_op("error", f"Restore failed: {exc}")
            raise

    @_guard_sdk_exit
    @_exclusive("Provision")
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
            if self.transport == "disconnected":
                self._check_op()
                raise RuntimeError("No radio connected.")
            if not (self.transport == "demo" and self.simulator):
                self._require_link()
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
            # Admin keys are only ever added to; without one to add, security is left alone entirely
            admin_keys = (desired.get("security") or {}).get("admin_keys")
            if not set_admin_key or not admin_keys:
                desired.pop("security", None)
            else:
                wanted = [_admin_key_b64(k) for k in admin_keys]
                current = self._current_admin_keys()
                if current is None:
                    raise RuntimeError(
                        "The radio has not reported its current admin keys, so nothing was written. "
                        "Reconnect and retry, or untick 'Write Admin Key'."
                    )
                merged, dropped = _merge_admin_keys(current, wanted)
                if dropped:
                    raise RuntimeError(
                        "The radio already holds 3 other admin keys, so nothing was written. "
                        "Remove one in the Meshtastic app and retry."
                    )
                desired["security"]["admin_keys"] = merged
                kept = len([k for k in merged if k not in wanted])
                if kept:
                    self.log_op("info", "provision", f"Keeping {kept} other admin key(s) already on the radio")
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
                except OperationCancelled:
                    raise
                except Exception as exc:
                    backup_meta = None
                    self._step_done("backup", "warn", f"Skipped after error: {exc}")
            else:
                self._step_done("backup", "skipped", "Auto-backup disabled")

            notes: List[str] = []
            verified = True
            started = time.time()
            if desired["position"].get("fixed_position") and not desired.get("fixed_coordinates"):
                if self.transport == "demo" and self.simulator:
                    has_location = bool(self.simulator.export_config().get("fixed_coordinates"))
                else:
                    has_location = self._read_fixed_coordinates() is not None
                if not has_location:
                    notes.append(
                        "Fixed Position is on but the radio has no location. "
                        "Enter latitude and longitude next to Fixed Position and provision again."
                    )
            if self.transport == "demo" and self.simulator:
                self._apply_config_to_node(None, desired, notes, favorite_ids=favorite_node_ids, emit_steps=True, simulated=True)
                self.simulator.apply_config(desired)
            else:
                node = self._require_link().localNode
                self._apply_config_to_node(node, desired, notes, favorite_ids=favorite_node_ids, emit_steps=True, simulated=False)

            if self.transport == "demo":
                self._step_done("reboot", "skipped", "Simulator — nothing to re-read")
            elif self.transport == "ble":
                verified = False
                self._step_start("reboot", "Checking for refused writes")
                failures = self._write_failures(notes, started)
                if failures:
                    self._step_done("reboot", "error", "; ".join(failures))
                    raise RuntimeError("; ".join(failures))
                self._step_done("reboot", "warn", "Not re-read over Bluetooth; reconnect and run Verify")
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
            if not verified:
                audit = _mark_unverified(audit)
            summary = f"{audit['passed']}/{audit['total']} PASS"
            if audit["warned"]:
                summary += f", {audit['warned']} WARN"
            if audit["failed"]:
                summary += f", {audit['failed']} FAIL"
            self._step_done("verify", "error" if audit["failed"] else ("warn" if audit["warned"] else "done"), summary)

            final_status = "error" if audit["failed"] else ("warn" if (audit["warned"] or notes) else "success")
            if not verified:
                final_status = "warn"
            self._finish_op(final_status, f"Provisioned {profile_key}: {summary}")
            return {
                "ok": True,
                "profile_key": profile_key,
                "mode": mode or bp.mode,
                "backup": backup_meta,
                "notes": notes,
                "audit": audit,
                "verified": verified,
            }
        except (Exception, SystemExit) as exc:
            self.log_op("error", "provision", f"Provisioning aborted: {exc}")
            self._finish_op("error", f"Provision failed: {exc}")
            raise

    @_guard_sdk_exit
    @_exclusive("Audit")
    def audit(self, profile_key: str, mode: Optional[OperatingMode] = None) -> Dict[str, Any]:
        bp = self.get_blueprint()
        self._begin_op("audit", f"Running 2.8 Audit ({profile_key})", [("read", "Read Live Config"), ("check", "Verify Checks")])
        try:
            self._step_start("read", "Exporting non-hanging config snapshot")
            actual = self.export_current_config()
            self._step_done("read", "done", f"Owner: {actual.get('owner') or '(unset)'}")
            self._step_start("check", "Evaluating Meshtastic 2.8 rules")
            audit = audit_node_config(actual, bp, profile_key, mode=mode)
            if self._cache_unverified():
                audit = _mark_unverified(audit)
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

    # ---------- Mode switch (acknowledged admin read-modify-write) ----------

    def _admin_request(
        self,
        iface: Any,
        node: Any,
        msg: Any,
        expect: Optional[str] = None,
        timeout: Optional[float] = None,
        attempts: Optional[int] = None,
    ) -> Any:
        """Send one admin message and wait for the destination node itself to answer.

        With ``expect`` set, returns the matching AdminMessage reply; otherwise requires a routing ACK from the
        node. Retries when delivery was not confirmed (timeout or e.g. MAX_RETRANSMIT), never on a refusal. Must not be called while holding ``self._lock``.
        """
        from meshtastic.util import to_node_num

        timeout = _OTA_ACK_TIMEOUT_SECS if timeout is None else timeout
        attempts = _OTA_ATTEMPTS if attempts is None else attempts
        node_num = to_node_num(node.nodeNum)
        what = msg.WhichOneof("payload_variant")

        def check_link() -> None:
            ev = iface.isConnected
            if self.iface is not iface or not ev.is_set():
                raise _AdminLinkDown(f"Radio link dropped during {what}")

        for attempt in range(1, attempts + 1):
            event = threading.Event()
            guard = threading.Lock()
            result: Dict[str, Any] = {}
            finished = [False]

            # The SDK only passes plain ACKs to a callback with this exact name
            def onAckNak(p: Dict[str, Any], event=event, guard=guard, result=result, finished=finished) -> None:
                decoded = p.get("decoded") or {}
                reason = str((decoded.get("routing") or {}).get("errorReason", "NONE"))
                from_dest = p.get("from") == node_num
                if reason != "NONE":
                    result["nak"] = reason
                elif expect is None and from_dest and "routing" in decoded:
                    result["reply"] = None
                else:
                    raw = (decoded.get("admin") or {}).get("raw")
                    if expect is not None and from_dest and raw is not None and raw.WhichOneof("payload_variant") == expect:
                        result["reply"] = raw
                    else:
                        # Implicit ACK, plain ACK while awaiting data, or unrelated reply: keep listening
                        with guard:
                            if not finished[0]:
                                iface._addResponseHandler(decoded["requestId"], onAckNak, ackPermitted=True)
                        return
                event.set()

            deadline = time.monotonic() + timeout
            packet = None
            try:
                check_link()
                # The SDK's own wait for TX queue space is unbounded, so wait here within the deadline
                while not iface._queueHasFreeSpace() and time.monotonic() < deadline:
                    time.sleep(0.25)
                    check_link()
                if iface._queueHasFreeSpace():
                    packet = node._sendAdmin(msg, wantResponse=True, onResponse=onAckNak)
                    while not event.is_set():
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            break
                        event.wait(min(0.25, remaining))
                        if not event.is_set():
                            check_link()
            finally:
                with guard:
                    finished[0] = True
                    if packet is not None:
                        iface.responseHandlers.pop(packet.id, None)

            if "nak" in result:
                if result["nak"] in _UNCONFIRMED_NAKS and attempt < attempts:
                    continue
                raise _AdminNak(result["nak"])
            if "reply" in result:
                return result["reply"]
        raise _AdminTimeout(f"No reply to {what} after {attempts} attempt(s) of {timeout:g}s")

    def _switch_remote_mode(self, iface: Any, dest: str, bp: FleetBlueprint, mode: OperatingMode) -> Dict[str, Any]:
        from meshtastic.protobuf import admin_pb2, channel_pb2, config_pb2

        # Never request channels here: the SDK can block for minutes and then exit
        node = iface.getNode(dest, requestChannels=False)

        def read(expect: str, **request: Any) -> Any:
            msg = admin_pb2.AdminMessage(**request)
            return getattr(self._admin_request(iface, node, msg, expect=expect), expect)

        def read_config(config_type: str, section: str) -> Any:
            reply = read("get_config_response", get_config_request=admin_pb2.AdminMessage.ConfigType.Value(config_type))
            if reply.WhichOneof("payload_variant") != section:
                raise RuntimeError(f"Node returned the wrong config section while reading {section}")
            return getattr(reply, section)

        def read_channel(index: int) -> Any:
            reply = read("get_channel_response", get_channel_request=index + 1)
            if reply.index != index:
                raise RuntimeError(f"Node returned the wrong channel while reading Ch {index}")
            channel = channel_pb2.Channel()
            channel.CopyFrom(reply)
            return channel

        aead = _aead_supported()
        lora = node.localConfig.lora
        device = node.localConfig.device
        try:
            lora.CopyFrom(read_config("LORA_CONFIG", "lora"))
            device.CopyFrom(read_config("DEVICE_CONFIG", "device"))
            ch1 = read_channel(1)
            ch0 = read_channel(0) if aead else None
        except (_AdminTimeout, _AdminNak, _AdminLinkDown) as exc:
            raise RuntimeError(f"Could not read current settings, nothing was written: {exc}") from exc
        if lora.region == config_pb2.Config.LoRaConfig.RegionCode.Value("UNSET"):
            raise RuntimeError("Node reports LoRa region UNSET, nothing was written")

        patch = _mode_patch(
            bp,
            mode,
            dest,
            _enum_name(config_pb2.Config.DeviceConfig.Role, device.role),
            _enum_name(config_pb2.Config.DeviceConfig.RebroadcastMode, device.rebroadcast_mode),
        )

        def apply(target_msg: Any, fields: Dict[str, Any]) -> None:
            for name, value in fields.items():
                if not _safe_set_proto_field(target_msg, name, value):
                    raise RuntimeError(f"Cannot set field '{name}', nothing was written")

        apply(lora, patch["lora"])
        apply(device, patch["device"])
        ch1_patch = patch["channels"][0]
        settings = dict(ch1_patch["settings"])
        module_settings = settings.pop("module_settings")
        ch1.role = channel_pb2.Channel.Role.Value(ch1_patch["role"])
        apply(ch1.settings, settings)
        apply(ch1.settings.module_settings, module_settings)
        if ch0 is not None:
            ch0.settings.use_aead = bool(bp.use_aead)

        def message(field: str, value: Any) -> Any:
            msg = admin_pb2.AdminMessage()
            if isinstance(value, bool):
                setattr(msg, field, value)
            else:
                getattr(msg, field).CopyFrom(value)
            return msg

        set_device = admin_pb2.AdminMessage()
        set_device.set_config.device.CopyFrom(device)
        set_device.set_config.device.SetInParent()  # an all-default section must still be sent
        set_lora = admin_pb2.AdminMessage()
        set_lora.set_config.lora.CopyFrom(lora)
        writes = [message("begin_edit_settings", True), set_device, message("set_channel", ch1)]
        if ch0 is not None:
            writes.append(message("set_channel", ch0))
        writes.append(set_lora)

        try:
            for msg in writes:
                self._admin_request(iface, node, msg)
        except (Exception, SystemExit) as exc:
            raise RuntimeError(
                f"Changes were not committed (the node may hold unsaved changes until it reboots): {exc}"
            ) from exc

        unknown = "Commit outcome unknown, the node may already have switched"
        try:
            self._admin_request(iface, node, message("commit_edit_settings", True), attempts=1)
        except (_AdminTimeout, _AdminLinkDown) as exc:
            raise _CommitUnknown(f"{unknown}: {exc}") from exc
        except _AdminNak as exc:
            if exc.reason in _UNCONFIRMED_NAKS:
                raise _CommitUnknown(f"{unknown}: {exc}") from exc
            raise RuntimeError(f"Changes were not committed: {exc}") from exc

        result: Dict[str, Any] = {"ok": True, "verified": True, "notes": []}
        if bp.use_aead and not aead:
            result["notes"].append(_AEAD_UNSUPPORTED_NOTE)
            result["aead_applied"] = False
        return result

    def _switch_local_mode(self, bp: FleetBlueprint, mode: OperatingMode) -> Dict[str, Any]:
        from meshtastic.protobuf import config_pb2

        node = getattr(self._require_link(), "localNode", None)
        lc = getattr(node, "localConfig", None)
        if lc is None or not lc.HasField("lora") or not lc.HasField("device") or len(node.channels or []) < 2:
            raise RuntimeError("Radio config is not fully loaded, nothing was written. Reconnect and retry.")

        patch = _mode_patch(
            bp,
            mode,
            self._read_local_info_from_iface().get("node_id") or "",
            _enum_name(config_pb2.Config.DeviceConfig.Role, lc.device.role),
            _enum_name(config_pb2.Config.DeviceConfig.RebroadcastMode, lc.device.rebroadcast_mode),
        )
        # export_current_config does not report use_aead, so the Ch 0 entry stays out of the heal/diff patch
        apply_patch = dict(patch)
        aead = _aead_supported()
        if aead:
            apply_patch["channels"] = patch["channels"] + [
                {"index": 0, "role": "PRIMARY", "settings": {"use_aead": bool(bp.use_aead)}}
            ]

        notes: List[str] = []
        started = time.time()
        self._apply_config_to_node(node, apply_patch, notes)
        verified = self.transport in ("serial", "tcp")
        if verified:
            self._reread_and_heal(patch, notes)
            missing = diff_config_for_rewrite(patch, self.export_current_config())
            if missing:
                raise RuntimeError(f"Radio did not keep: {', '.join(sorted(missing))}")
        else:
            failures = self._write_failures(notes, started)
            if failures:
                raise RuntimeError("; ".join(failures))
            notes.append("Write not verified on this transport; reconnect and run Verify to confirm it.")

        result: Dict[str, Any] = {"ok": True, "verified": verified, "notes": notes}
        if bp.use_aead and not aead:
            notes.append(_AEAD_UNSUPPORTED_NOTE)
            result["aead_applied"] = False
        return result

    @_guard_sdk_exit
    @_exclusive("Mode switch")
    def mode_switch(
        self,
        target: str,
        mode: OperatingMode,
        preset: Optional[str] = None,
        use_aead: Optional[bool] = None,
        node_ids: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        return self._run_mode_switch(target, mode, preset, use_aead, node_ids)

    def _run_mode_switch(
        self,
        target: str,
        mode: OperatingMode,
        preset: Optional[str],
        use_aead: Optional[bool],
        node_ids: Optional[List[str]],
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

        demo = self.transport == "demo" and self.simulator is not None
        iface: Any = None
        if not demo:
            try:
                iface = self._require_link()
            except RuntimeError as exc:
                self._step_done("apply", "error", str(exc))
                self._finish_op("error", str(exc))
                raise

        # The connected radio is addressed by its real id in the simulator and as ^local on hardware
        if demo:
            local_id = self.simulator.local_node_id
            local_key = local_id
        else:
            local_id = self._read_local_info_from_iface().get("node_id") or ""
            local_key = "^local"

        if target == "local":
            targets = [local_key]
        elif node_ids:
            targets = list(node_ids)
        elif demo:
            targets = self.simulator.list_fleet_ids()
        else:
            bound = [p.bound_node_id for p in bp.profiles.values() if p.bound_node_id]
            targets = bound or [n["node_id"] for n in self.db.get_nodes()]

        aliases = {"^local", local_id.lower()} - {""}
        targets = list(dict.fromkeys(local_key if t.lower() in aliases else t for t in targets if t))
        if local_key in targets:
            targets.remove(local_key)
            targets.append(local_key)
        if not targets:
            self._step_done("apply", "error", "No target nodes")
            self._finish_op("error", "Mode switch has no target nodes.")
            raise RuntimeError("Mode switch has no target nodes.")

        results: List[Dict[str, Any]] = []
        active_preset = temp_bp.secure_preset if mode == "offgrid_secure" else temp_bp.public_preset
        if demo:
            results = [self.simulator.switch_node_mode(nid, mode, temp_bp, preset=preset, use_aead=use_aead) for nid in targets]
        else:
            for dest in targets:
                if dest == "^local" and any(not r["ok"] for r in results):
                    error = "Skipped so this radio can still reach the nodes that failed"
                    self.log_op("warn", "mode_switch", f"{dest}: {error}")
                    results.append({"node_id": dest, "ok": False, "skipped": True, "error": error})
                    continue
                try:
                    self._check_op()
                    entry: Dict[str, Any] = {"node_id": dest, "ok": True, "mode": mode, "preset": active_preset}
                    if dest == "^local":
                        entry.update(self._switch_local_mode(temp_bp, mode))
                    else:
                        entry.update(self._switch_remote_mode(iface, dest, temp_bp, mode))
                        if not temp_bp.admin_public_key:
                            entry.setdefault("notes", []).append(
                                "No admin public key set in Blueprint — remote admin may fail without PKI admin key."
                            )
                    self.log_op("ok", "mode_switch", f"Switched {dest} → {mode} ({active_preset})")
                    results.append(entry)
                except (Exception, SystemExit) as exc:
                    self.log_op("error", "mode_switch", f"Failed switching {dest}: {exc}")
                    failure: Dict[str, Any] = {"node_id": dest, "ok": False, "error": str(exc)}
                    if getattr(exc, "uncertain", False):
                        failure["uncertain"] = True
                    results.append(failure)

        summary = _summarize_mode_results(target, mode, results)
        ok_cnt = sum(1 for r in results if r["ok"])
        if summary["ok"]:
            warned = not summary["aead_applied"] or any(r.get("verified") is False for r in results)
            status = "warn" if warned else "success"
        else:
            status = "warn" if summary["partial"] else "error"
        self._step_done("apply", "done" if status == "success" else status, f"{ok_cnt}/{len(results)} succeeded")
        self._finish_op(status, f"Mode switch complete ({ok_cnt}/{len(results)})")
        return summary

    @_guard_sdk_exit
    @_exclusive("Factory reset")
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
        try:
            iface = self._require_link()
        except RuntimeError as exc:
            self._step_done("send", "error", str(exc))
            self._finish_op("error", str(exc))
            raise
        try:
            iface.localNode.factoryReset(full=wipe_keys)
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

    @_guard_sdk_exit
    def send_text(self, text: str, channel: int = 0, destination: str = "^all", want_ack: bool = True) -> Dict[str, Any]:
        if self.transport == "demo" and self.simulator:
            return self.simulator.send_text(text, channel=channel, destination=destination)
        iface = self._require_link()
        pkt = iface.sendText(text, destinationId=destination, wantAck=want_ack, channelIndex=channel)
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

    @_guard_sdk_exit
    def send_traceroute(self, destination: str, hop_limit: int = 3) -> Dict[str, Any]:
        if self.transport == "demo" and self.simulator:
            return self.simulator.run_traceroute(destination)
        self._require_link().sendTraceRoute(dest=destination, hopLimit=hop_limit)
        return {"ok": True, "message": f"Traceroute dispatched to {destination}. Response will appear in Packet Log & Traceroute table."}

    @_guard_sdk_exit
    def request_telemetry(self, destination: str = "^local", telemetry_type: str = "device_metrics") -> Dict[str, Any]:
        if self.transport == "demo" and self.simulator:
            return {"ok": True, "message": f"Simulated {telemetry_type} telemetry polled from {destination}."}
        self._require_link().sendTelemetry(destinationId=destination, wantResponse=True, telemetryType=telemetry_type)
        return {"ok": True, "message": f"Telemetry request ({telemetry_type}) sent to {destination}."}

    @_guard_sdk_exit
    def request_nodeinfo(self, destination: str) -> Dict[str, Any]:
        if self.transport == "demo" and self.simulator:
            return {"ok": True, "message": f"Simulated NodeInfo requested from {destination}."}
        iface = self._require_link()
        from meshtastic.protobuf import portnums_pb2

        iface.sendData(
            b"",
            destinationId=destination,
            portNum=portnums_pb2.PortNum.NODEINFO_APP,
            wantResponse=True,
            channelIndex=0,
        )
        return {"ok": True, "message": f"NodeInfo request sent to {destination}."}

    def _poll_telemetry_nowait(self, destination: str, telemetry_type: str) -> None:
        """Request telemetry without the SDK's blocking wait; replies arrive through _on_receive."""
        from meshtastic.protobuf import portnums_pb2, telemetry_pb2

        request = telemetry_pb2.Telemetry()
        getattr(request, telemetry_type).SetInParent()
        self._require_link().sendData(
            request,
            destinationId=destination,
            portNum=portnums_pb2.PortNum.TELEMETRY_APP,
            wantResponse=True,
        )

    @_guard_sdk_exit
    @_exclusive("RF exercise")
    def run_convoy_exercise(self, node_ids: Optional[List[str]] = None) -> Dict[str, Any]:
        try:
            return self._run_convoy_exercise(node_ids)
        except (Exception, SystemExit) as exc:
            if self._ops_state.get("active"):
                self._finish_op("error", f"Convoy RF check failed: {exc}")
            raise

    def _run_convoy_exercise(self, node_ids: Optional[List[str]]) -> Dict[str, Any]:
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
            node_map = {n["node_id"]: n for n in self.active_db.get_nodes()}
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

        try:
            self._require_link()
        except RuntimeError as exc:
            self._step_done("local_stats", "error", str(exc))
            raise

        local_id = self._read_local_info_from_iface().get("node_id") or ""
        if node_ids:
            targets = [nid for nid in dict.fromkeys(node_ids) if nid and nid != local_id]
        else:
            targets = [p.bound_node_id for p in bp.profiles.values() if p.bound_node_id and p.bound_node_id != local_id]
            targets = list(dict.fromkeys(targets))

        self._step_start("local_stats", "Polling local_stats")
        try:
            self._poll_telemetry_nowait("^local", "local_stats")
            self._step_done("local_stats", "done", "Local stats requested")
        except OperationCancelled:
            raise
        except Exception as exc:
            self._step_done("local_stats", "warn", str(exc))

        self._step_start("ping", f"Pinging {len(targets)} bound convoy node(s)")
        sent_ids: Dict[str, str] = {}
        start_ts = time.time()
        for dest in targets:
            try:
                pkt = self.send_text("SC RF check", channel=0, destination=dest, want_ack=True)
                sent_ids[dest] = str(pkt.get("packet_id") or "")
            except OperationCancelled:
                raise
            except Exception as exc:
                self.log_op("warn", "exercise", f"DM ping failed for {dest}: {exc}")
            self._op_sleep(_EXERCISE_GAP_SECS)
            try:
                self._poll_telemetry_nowait(dest, "device_metrics")
            except OperationCancelled:
                raise
            except Exception as exc:
                self.log_op("warn", "exercise", f"Telemetry poll failed for {dest}: {exc}")
            self._op_sleep(_EXERCISE_GAP_SECS)
        self._step_done("ping", "done", f"Dispatched {len(sent_ids)}/{len(targets)}")

        self._step_start("collect", f"Waiting {_EXERCISE_COLLECT_SECS:g}s for ACKs and telemetry")
        self._op_sleep(_EXERCISE_COLLECT_SECS)
        import json as _json

        node_map = {n["node_id"]: n for n in self.db.get_nodes()}
        acks_by_req: Dict[str, List[Tuple[str, str, Optional[float], Optional[float]]]] = {}
        for p in self.db.get_packets(portnum="ROUTING_APP", limit=2000):
            try:
                pl = _json.loads(p.get("payload_json") or "{}")
            except Exception:
                pl = {}
            req_id = str(pl.get("requestId") or "")
            err = str((pl.get("routing") or {}).get("errorReason") or "NONE")
            if req_id:
                acks_by_req.setdefault(req_id, []).append(
                    (str(p.get("from_id") or "").lower(), err, p.get("snr"), p.get("rssi"))
                )

        results = []
        for dest in targets:
            n = node_map.get(dest) or {}
            pid = sent_ids.get(dest, "")
            acks = acks_by_req.get(pid, []) if pid else []
            own = [a for a in acks if a[0] == dest.lower()]
            # Only the destination's own ACK proves it was reached
            reply = next((a for a in own if a[1] == "NONE"), None)
            ack_ok = reply is not None
            if reply is None:
                reply = next((a for a in own if a[1] != "NONE"), None)
            nak = reply or next((a for a in acks if a[1] != "NONE"), None)
            if ack_ok:
                ack_err = "NONE"
            elif nak is not None:
                ack_err = nak[1]
            elif acks:
                ack_err = "RELAY_ONLY"
            else:
                ack_err = "TIMEOUT" if dest in sent_ids else "SEND_FAILED"
            if reply is not None:
                snr, rssi = reply[2], reply[3]
            else:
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

    @_guard_sdk_exit
    @_exclusive("Range test setup")
    def control_range_test(self, enabled: bool, save: bool, sender_interval: int, clear_on_reboot: bool) -> Dict[str, Any]:
        if self.transport == "demo" and self.simulator:
            return {"ok": True, "state": self.simulator.control_range_test(enabled, save, sender_interval, clear_on_reboot)}
        node = self._require_link().localNode
        notes: List[str] = []
        started = time.time()
        self._apply_config_to_node(node, {
            "modules": {
                "range_test": {
                    "enabled": enabled,
                    "save": save,
                    "sender": sender_interval,
                    "clear_on_reboot": clear_on_reboot,
                }
            }
        }, notes)
        failures = self._write_failures(notes, started)
        if failures:
            raise RuntimeError("; ".join(failures))
        return {"ok": True, "notes": notes}

    @_guard_sdk_exit
    def request_store_forward(self, server_node_id: Optional[str] = None, window_mins: int = 240) -> Dict[str, Any]:
        if self.transport == "demo" and self.simulator:
            pkt = self.active_db.log_packet({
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
        iface = self._require_link()
        try:
            from meshtastic.protobuf import portnums_pb2, storeforward_pb2

            sf = storeforward_pb2.StoreAndForward()
            sf.rr = storeforward_pb2.StoreAndForward.RequestResponse.CLIENT_HISTORY
            sf.history.window = int(window_mins)
            iface.sendData(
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
            try:
                csv_text = _fetch_radio_csv(host, scheme, timeout_secs)
            except Exception as exc:
                # The cause goes to the server log only
                _logger.warning("rangetest.csv pull from %r failed: %s: %s", host, type(exc).__name__, exc)
                raise RuntimeError(_CSV_PULL_ERROR) from None
            source = f"v4_wifi:{host}"

        db = self.active_db
        db.logs_dir.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
        out_path = db.logs_dir / f"v4_rangetest_{stamp}.csv"
        atomic_write_text(out_path, csv_text)

        reader = csv.DictReader(io.StringIO(csv_text))
        imported = 0
        skipped = 0
        for row in reader:
            try:
                if row.get("rx lat") is None or row.get("rx long") is None:
                    raise ValueError("Truncated row.")
                rx_lat =float(row.get("rx lat") or 0)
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
                skipped += 1

        if skipped:
            self.log_op("warn", "rangetest", f"Skipped {skipped} unreadable row(s) in {out_path.name}")
        self._emit({"type": "range_points_updated", "count": imported})
        return {"ok": True, "imported": imported, "skipped": skipped, "saved_file": out_path.name}
