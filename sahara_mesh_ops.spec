# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for portable zero-venv Sahara Mesh Ops Windows bundle."""

from PyInstaller.utils.hooks import collect_data_files, collect_submodules


def _safe_collect(pkg_name: str):
    try:
        return collect_submodules(pkg_name)
    except Exception:
        return []


def _safe_data(pkg_name: str):
    try:
        return collect_data_files(pkg_name)
    except Exception:
        return []


datas = [
    ("app/static", "app/static"),
    ("docs", "docs"),
    ("routes", "routes"),
    ("assets", "assets"),
]
datas += _safe_data("meshtastic")

hiddenimports = [
    "uvicorn.logging",
    "uvicorn.loops.auto",
    "uvicorn.protocols.http.auto",
    "uvicorn.protocols.websockets.auto",
    "uvicorn.lifespan.on",
]
for pkg in ("uvicorn", "pubsub", "meshtastic", "serial.tools", "bleak", "winrt"):
    hiddenimports += _safe_collect(pkg)

a = Analysis(
    ["run_console.py"],
    pathex=["."],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["pytest", "_pytest"],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="SaharaMeshOps",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="SaharaMeshOps",
)
