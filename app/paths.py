"""Path resolution supporting both source checkout and PyInstaller frozen executables."""
from __future__ import annotations

import os
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Optional


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def get_bundle_root() -> Path:
    if is_frozen():
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).resolve().parent))
    return Path(__file__).resolve().parent.parent


def get_runtime_root() -> Path:
    if is_frozen():
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


BUNDLE_ROOT = get_bundle_root()
RUNTIME_ROOT = get_runtime_root()
DATA_DIR = RUNTIME_ROOT / "data"


def replace_file(source: Any, target: Any) -> None:
    """os.replace with a short retry."""
    for attempt in range(5):
        try:
            os.replace(source, target)
            return
        except PermissionError:
            # Windows: antivirus or a concurrent reader can briefly hold the target open
            if attempt == 4:
                raise
            time.sleep(0.1)


def atomic_write_text(path: Path, text: str) -> None:
    """Write UTF-8 text so that a crash leaves either the old file or the new one, never a partial file."""
    _atomic_write(path, text, "w", "utf-8")


def atomic_write_bytes(path: Path, data: bytes) -> None:
    """Binary counterpart of atomic_write_text."""
    _atomic_write(path, data, "wb", None)


def _atomic_write(path: Path, content: Any, mode: str, encoding: Optional[str]) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, mode, encoding=encoding) as fh:
            fh.write(content)
            fh.flush()
            os.fsync(fh.fileno())
        replace_file(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    if os.name == "posix":
        try:
            dir_fd = os.open(str(path.parent), os.O_RDONLY)
            try:
                os.fsync(dir_fd)
            finally:
                os.close(dir_fd)
        except OSError:
            pass
