"""Per-node YAML backup vault with Key-Guard identity mismatch protection and diffs."""
from __future__ import annotations

import copy
import difflib
import hashlib
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import yaml
from google.protobuf import message_factory
from google.protobuf.json_format import MessageToDict
from meshtastic.protobuf import localonly_pb2

from .paths import DATA_DIR, atomic_write_text

DEFAULT_BACKUPS_DIR = DATA_DIR / "backups"
_SAFE_NAME_RE = re.compile(r"[^A-Za-z0-9._-]+")


def _sanitize_token(text: str) -> str:
    cleaned = _SAFE_NAME_RE.sub("_", (text or "node").strip()).strip("_")
    return cleaned[:32] or "node"


def sha256_short(value: str) -> str:
    if not value:
        return ""
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:16]


def _extract_meta_header(text: str) -> Dict[str, str]:
    meta: Dict[str, str] = {}
    for line in text.splitlines():
        if not line.startswith("# "):
            break
        raw = line[2:].strip()
        if ":" in raw:
            k, v = raw.split(":", 1)
            meta[k.strip()] = v.strip()
    return meta


def _resolve_safe_path(backups_dir: Path, filename: str) -> Path:
    if "/" in filename or "\\" in filename or ".." in filename:
        raise ValueError("Invalid backup filename.")
    path = (backups_dir / filename).resolve()
    if path.parent != backups_dir.resolve() or not path.exists():
        raise FileNotFoundError(f"Backup not found: {filename}")
    return path


def save_backup(
    config_data: Dict[str, Any],
    node_info: Dict[str, Any],
    label: str = "manual",
    backups_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    target_dir = Path(backups_dir) if backups_dir else DEFAULT_BACKUPS_DIR
    target_dir.mkdir(parents=True, exist_ok=True)

    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    node_id = str(node_info.get("node_id") or "unknown")
    node_clean = _sanitize_token(node_id.lstrip("!"))
    short_name = _sanitize_token(str(node_info.get("short_name") or config_data.get("owner_short") or "NODE"))
    lbl = _sanitize_token(label)
    pub_key = str(((config_data.get("security") or {}).get("public_key")) or node_info.get("public_key") or "")
    pub_hash = sha256_short(pub_key)

    filename = f"{ts}_{short_name}_{node_clean}_{lbl}.yaml"
    path = target_dir / filename

    header = [
        f"# sahara_mesh_ops_backup: 1",
        f"# created_at: {ts}",
        f"# node_id: {node_id}",
        f"# short_name: {short_name}",
        f"# long_name: {node_info.get('long_name') or config_data.get('owner') or ''}",
        f"# hw_model: {node_info.get('hw_model') or ''}",
        f"# firmware: {node_info.get('firmware') or ''}",
        f"# label: {label}",
        f"# public_key_sha256: {pub_hash}",
        "",
    ]
    body = yaml.safe_dump(config_data, sort_keys=False, allow_unicode=True)
    atomic_write_text(path, "\n".join(header) + body)

    return {
        "filename": filename,
        "created_at": ts,
        "node_id": node_id,
        "short_name": short_name,
        "long_name": node_info.get("long_name") or config_data.get("owner") or "",
        "hw_model": node_info.get("hw_model") or "",
        "firmware": node_info.get("firmware") or "",
        "label": label,
        "public_key_sha256": pub_hash,
        "size_bytes": path.stat().st_size,
    }


def list_backups(backups_dir: Optional[Path] = None) -> List[Dict[str, Any]]:
    target_dir = Path(backups_dir) if backups_dir else DEFAULT_BACKUPS_DIR
    if not target_dir.exists():
        return []
    items: List[Dict[str, Any]] = []
    for p in sorted(target_dir.glob("*.y*ml"), reverse=True):
        try:
            text = p.read_text(encoding="utf-8")
            meta = _extract_meta_header(text)
            items.append(
                {
                    "filename": p.name,
                    "created_at": meta.get("created_at", ""),
                    "node_id": meta.get("node_id", ""),
                    "short_name": meta.get("short_name", ""),
                    "long_name": meta.get("long_name", ""),
                    "hw_model": meta.get("hw_model", ""),
                    "firmware": meta.get("firmware", ""),
                    "label": meta.get("label", ""),
                    "public_key_sha256": meta.get("public_key_sha256", ""),
                    "size_bytes": p.stat().st_size,
                }
            )
        except OSError:
            continue
    return items


def read_backup(filename: str, backups_dir: Optional[Path] = None) -> Dict[str, Any]:
    target_dir = Path(backups_dir) if backups_dir else DEFAULT_BACKUPS_DIR
    path = _resolve_safe_path(target_dir, filename)
    text = path.read_text(encoding="utf-8")
    meta = _extract_meta_header(text)
    parsed = yaml.safe_load(text) or {}
    return {"filename": filename, "meta": meta, "yaml_text": text, "config": parsed}


def diff_backups(
    file_a: str,
    file_b: str,
    backups_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    a = read_backup(file_a, backups_dir)
    b = read_backup(file_b, backups_dir)
    # Strip volatile header comment timestamps for cleaner diffs
    lines_a = [ln for ln in a["yaml_text"].splitlines() if not ln.startswith("# created_at:")]
    lines_b = [ln for ln in b["yaml_text"].splitlines() if not ln.startswith("# created_at:")]
    diff_lines = list(
        difflib.unified_diff(lines_a, lines_b, fromfile=file_a, tofile=file_b, lineterm="")
    )
    return {
        "file_a": file_a,
        "file_b": file_b,
        "has_changes": len(diff_lines) > 0,
        "diff": "\n".join(diff_lines),
    }


def _fill_module_defaults(modules: Dict[str, Any]) -> Dict[str, Any]:
    """Older backups omit false/zero module values; expand them so a restore can switch things off."""
    known = localonly_pb2.LocalModuleConfig.DESCRIPTOR.fields_by_name

    def overlay(descriptor: Any, values: Dict[str, Any]) -> Dict[str, Any]:
        msg = message_factory.GetMessageClass(descriptor)()
        out = MessageToDict(msg, preserving_proto_field_name=True, always_print_fields_with_no_presence=True)
        for key, value in values.items():
            fd = descriptor.fields_by_name.get(key)
            if fd is not None and fd.message_type is not None and isinstance(value, dict):
                out[key] = overlay(fd.message_type, value)
            else:
                out[key] = value
        return out

    filled: Dict[str, Any] = {}
    for name, values in modules.items():
        if name == "tak" and not values:
            continue  # the SDK never reads TAK back, so an empty entry means "never read"
        fd = known.get(name)
        if fd is None or fd.message_type is None or not isinstance(values, dict):
            filled[name] = values
        else:
            filled[name] = overlay(fd.message_type, values)
    return filled


def prepare_restore(
    filename: str,
    target_node_info: Dict[str, Any],
    restore_mode: str = "settings_only",
    confirm_key_overwrite: bool = False,
    backups_dir: Optional[Path] = None,
) -> Tuple[bool, str, Optional[Dict[str, Any]], Dict[str, Any]]:
    """Apply Key-Guard checks and return sanitized config dict ready to write.

    Returns (allowed, message, config_to_apply, guard_details).
    """
    bk = read_backup(filename, backups_dir)
    meta = bk["meta"]
    if not isinstance(bk["config"], dict):
        raise ValueError("Backup is not a YAML mapping of radio settings.")
    cfg: Dict[str, Any] = copy.deepcopy(bk["config"])
    if isinstance(cfg.get("modules"), dict):
        cfg["modules"] = _fill_module_defaults(cfg["modules"])

    backup_pub_hash = meta.get("public_key_sha256") or sha256_short(
        str(((cfg.get("security") or {}).get("public_key")) or "")
    )
    target_pub = str(target_node_info.get("public_key") or "")
    target_pub_hash = sha256_short(target_pub)
    identity_match = bool(backup_pub_hash and target_pub_hash and backup_pub_hash == target_pub_hash)

    guard = {
        "backup_node_id": meta.get("node_id", ""),
        "target_node_id": target_node_info.get("node_id", ""),
        "backup_key_sha256": backup_pub_hash,
        "target_key_sha256": target_pub_hash,
        "identity_match": identity_match,
        "restore_mode": restore_mode,
    }

    if restore_mode == "settings_only":
        # Strip unique device identity & owner so a backup can never clone Node IDs
        cfg.pop("owner", None)
        cfg.pop("owner_short", None)
        sec = dict(cfg.get("security") or {})
        sec.pop("private_key", None)
        sec.pop("public_key", None)
        cfg["security"] = sec
        return (
            True,
            "Settings-only restore prepared: private/public keys and owner names stripped for safety.",
            cfg,
            guard,
        )

    if restore_mode == "full_with_keys":
        if not identity_match and not confirm_key_overwrite:
            return (
                False,
                (
                    f"Key-Guard BLOCKED: Backup key fingerprint ({backup_pub_hash or 'unknown'}) "
                    f"does not match connected radio ({target_pub_hash or 'unknown'}). "
                    "Restoring another radio's private key clones its Meshtastic 2.8 Node ID and breaks DMs. "
                    "Choose 'Settings Only' or explicitly confirm full identity overwrite."
                ),
                None,
                guard,
            )
        if isinstance(cfg.get("security"), dict):
            # Empty values must not blank the radio's identity
            cfg["security"] = {
                k: v for k, v in cfg["security"].items() if v or k not in ("private_key", "public_key")
            }
        return (
            True,
            "Full identity recovery authorized (keys + owner + settings).",
            cfg,
            guard,
        )

    return (False, f"Unsupported restore mode: {restore_mode}", None, guard)
