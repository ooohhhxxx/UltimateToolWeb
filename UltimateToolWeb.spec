# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller 打包配置：生成 onedir 版 UltimateToolWeb（含前端静态资源与后端依赖）。

使用前先把 frontend/v1.1.9-dist 复制到 backend/static（scripts/build_release.bat 已自动完成）；
backend/app/data 下的内置知识库与 HTTP 模板会一并打包。
    .venv\\Scripts\\python.exe -m PyInstaller --noconfirm UltimateToolWeb.spec
产物：dist/UltimateToolWeb/UltimateToolWeb.exe
"""
import os
from pathlib import Path

ROOT = Path(SPECPATH).resolve()
STATIC = ROOT / "backend" / "static"
APP_DATA = ROOT / "backend" / "app" / "data"
APP_ICON = ROOT / "assets" / "app.ico"

datas = []
if STATIC.is_dir():
    datas.append((str(STATIC), "static"))
if APP_DATA.is_dir():
    datas.append((str(APP_DATA), "app/data"))
if APP_ICON.is_file():
    datas.append((str(APP_ICON), "assets"))

hiddenimports = [
    "app", "app.contract", "app.paths", "app.store",
    "app.services", "app.services.audit", "app.services.ssh", "app.services.modbus",
    "app.services.s7", "app.services.serial_service", "app.services.kb",
    "app.services.http_client", "app.services.scenario", "app.services.update",
    "app.data",
    "uvicorn.logging", "uvicorn.loops", "uvicorn.loops.auto",
    "uvicorn.protocols", "uvicorn.protocols.http", "uvicorn.protocols.http.auto",
    "uvicorn.protocols.websockets", "uvicorn.protocols.websockets.auto",
    "uvicorn.lifespan", "uvicorn.lifespan.on",
    "paramiko", "serial.tools.list_ports", "pymodbus", "snap7",
    "multipart", "python_multipart",
]

excludes = ["tkinter", "matplotlib", "numpy", "pandas", "pytest", "IPython"]

a = Analysis(
    [str(ROOT / "backend" / "desktop.py")],
    pathex=[str(ROOT / "backend")],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="UltimateToolWeb",
    icon=str(APP_ICON) if APP_ICON.is_file() else None,
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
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
    name="UltimateToolWeb",
)
