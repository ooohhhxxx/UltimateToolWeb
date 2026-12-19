# -*- coding: utf-8 -*-
"""JSON 文件存储：线程安全、原子写入（先写临时文件再 replace）。"""
from __future__ import annotations

import json
import os
import threading
import uuid
from pathlib import Path
from typing import Any, Callable

from .paths import data_dir


class JsonStore:
    def __init__(self, name: str, default: Any):
        self.path = data_dir() / name
        self._default = default
        self._lock = threading.RLock()
        self._data: Any = None
        self._load()

    def _load(self) -> None:
        try:
            self._data = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception:
            self._data = json.loads(json.dumps(self._default))
            if not self.path.exists():
                self._flush()

    def _flush(self) -> None:
        tmp = self.path.with_name(f"{self.path.name}.{uuid.uuid4().hex[:8]}.tmp")
        tmp.write_text(json.dumps(self._data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self.path)

    def read(self) -> Any:
        with self._lock:
            return json.loads(json.dumps(self._data))

    def write(self, value: Any) -> Any:
        with self._lock:
            self._data = value
            self._flush()
            return self.read()

    def update(self, fn: Callable[[Any], Any]) -> Any:
        """fn 就地修改数据，返回值忽略；整个过程持锁。"""
        with self._lock:
            fn(self._data)
            self._flush()
            return self.read()


# ---------- 具体存储 ----------

DEFAULT_SETTINGS: dict = {
    "theme": "dark",
    "ssh_encoding": "utf-8",
    "serial_encoding": "utf-8",
    "terminal_font_size": 14,
    "terminal_timestamps": False,
    "audit_readonly": False,
    "http_insecure": False,
    "update_auto_check": True,
}

_settings = JsonStore("settings.json", DEFAULT_SETTINGS)
_records = JsonStore("records.json", [])
_modbus_points = JsonStore("modbus_points.json", [])
_s7_points = JsonStore("s7_points.json", [])
_scenarios = JsonStore("scenarios.json", [])
_scenario_runs = JsonStore("scenario_runs.json", [])
_kb = JsonStore("kb.json", [])


def settings() -> dict:
    d = dict(DEFAULT_SETTINGS)
    d.update(_settings.read() or {})
    return d


def save_settings(patch: dict) -> dict:
    def _upd(d):
        for k, v in (patch or {}).items():
            if k in DEFAULT_SETTINGS:
                d[k] = v
    _settings.update(_upd)
    return settings()


def records() -> list:
    return _records.read()


def save_records(rows: list) -> list:
    return _records.write(rows)


def modbus_points() -> list:
    return _modbus_points.read()


def save_modbus_points(rows: list) -> list:
    return _modbus_points.write(rows)


def s7_points() -> list:
    return _s7_points.read()


def save_s7_points(rows: list) -> list:
    return _s7_points.write(rows)


def scenarios() -> list:
    return _scenarios.read()


def save_scenarios(rows: list) -> list:
    return _scenarios.write(rows)


def scenario_runs() -> list:
    return _scenario_runs.read()


def save_scenario_runs(rows: list) -> list:
    return _scenario_runs.write(rows)


def kb_items() -> list:
    return _kb.read()


def save_kb_items(rows: list) -> list:
    return _kb.write(rows)


def reset_all_for_tests() -> None:
    """测试辅助：重置内存缓存路径（通常在更换 UTW_DATA_DIR 后调用）。"""
    global _settings, _records, _modbus_points, _s7_points, _scenarios, _scenario_runs, _kb
    _settings = JsonStore("settings.json", DEFAULT_SETTINGS)
    _records = JsonStore("records.json", [])
    _modbus_points = JsonStore("modbus_points.json", [])
    _s7_points = JsonStore("s7_points.json", [])
    _scenarios = JsonStore("scenarios.json", [])
    _scenario_runs = JsonStore("scenario_runs.json", [])
    _kb = JsonStore("kb.json", [])
