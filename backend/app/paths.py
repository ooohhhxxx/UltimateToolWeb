# -*- coding: utf-8 -*-
"""路径约定：源码态与 PyInstaller 冻结态都能找到资源目录与数据目录。"""
from __future__ import annotations

import os
import pathlib
import sys

APP_NAME = "UltimateToolWeb"
APP_VERSION = "1.1.17"

FROZEN = bool(getattr(sys, "frozen", False))


def resource_dir() -> pathlib.Path:
    """只读资源根：冻结态是 _MEIPASS（含 static/），源码态是 backend/。"""
    if FROZEN:
        return pathlib.Path(getattr(sys, "_MEIPASS", pathlib.Path(sys.executable).parent))
    return pathlib.Path(__file__).resolve().parent.parent


def static_dir() -> pathlib.Path:
    """前端构建产物目录：冻结态 _MEIPASS/static，源码态 backend/static。"""
    return resource_dir() / "static"


def data_dir() -> pathlib.Path:
    """可写数据目录：%APPDATA%/UltimateToolWeb，可用 UTW_DATA_DIR 覆盖（测试用）。"""
    env = os.environ.get("UTW_DATA_DIR")
    if env:
        p = pathlib.Path(env)
    elif sys.platform == "win32":
        p = pathlib.Path(os.environ.get("APPDATA") or pathlib.Path.home() / "AppData" / "Roaming") / APP_NAME
    else:
        p = pathlib.Path.home() / f".{APP_NAME.lower()}"
    p.mkdir(parents=True, exist_ok=True)
    return p


def log_dir() -> pathlib.Path:
    p = data_dir() / "logs"
    p.mkdir(parents=True, exist_ok=True)
    return p
