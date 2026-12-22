# -*- coding: utf-8 -*-
"""JSON 文件存储：线程安全、原子写入（先写临时文件再 replace）。

存储结构对齐 v1.1.9：
- settings.json 保存设置（仅存覆盖项，读取时与默认值合并）；Modbus/S7 点位表、表单、显示模式都存设置里
- records.json 连接记录（内部含密码，公开视图脱敏）
- kb_custom.json 自定义知识库条目；http.json 保存 HTTP 表单与历史
- scenarios.json / scenario_runs.json 场景与运行记录；audit_logs.json 审计日志
"""
from __future__ import annotations

import copy
import json
import os
import threading
import uuid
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
            self._data = json.loads(self.path.read_text(encoding="utf-8-sig"))
        except Exception:
            self._data = copy.deepcopy(self._default)
            if not self.path.exists():
                self._flush()

    def _flush(self) -> None:
        tmp = self.path.with_name(f"{self.path.name}.{uuid.uuid4().hex[:8]}.tmp")
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                f.write(json.dumps(self._data, ensure_ascii=False, indent=2))
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.path)
        except Exception:
            try:
                if tmp.exists():
                    tmp.unlink()
            except OSError:
                pass
            raise

    def read(self) -> Any:
        with self._lock:
            return copy.deepcopy(self._data)

    def write(self, value: Any) -> Any:
        with self._lock:
            self._data = copy.deepcopy(value)
            self._flush()
            return copy.deepcopy(self._data)

    def mutate(self, fn: Callable[[Any], Any]) -> None:
        """fn 就地修改数据（不额外深拷贝整份数据），持锁并落盘。"""
        with self._lock:
            fn(self._data)
            self._flush()

    def update(self, fn: Callable[[Any], Any]) -> Any:
        """fn 就地修改数据，返回值忽略；整个过程持锁。"""
        self.mutate(fn)
        return self.read()


# ---------- 默认设置（与 v1.1.9 完全一致） ----------

DEFAULT_MODBUS_FORM = {
    "host": "127.0.0.1", "port": 1502, "timeout": 3, "mode": "tcp",
    "serial_port": "", "baudrate": 9600, "bytesize": 8, "parity": "N",
    "stopbits": 1, "pollInterval": 1000,
}
DEFAULT_MODBUS_POINTS = [{"addr": i, "kind": "holding", "note": f"点位 {i}"} for i in [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 20, 21]]
DEFAULT_S7_FORM = {"host": "127.0.0.1", "port": 1102, "rack": 0, "slot": 1, "timeout": 3}
DEFAULT_S7_POINTS = [
    {"address": "DB1.DBW0", "type": "AUTO", "count": 1, "note": ""},
    {"address": "M0.0", "type": "AUTO", "count": 8, "note": "前 8 个位"},
]

DEFAULT_SETTINGS: dict = {
    "encoding": "UTF-8",
    "autoSftp": True,
    "reconnect": True,
    "logKeep": "7 天",
    "scale": "100%",
    "closeAction": "直接退出",
    "checkUpdate": True,
    "modbusForm": DEFAULT_MODBUS_FORM,
    "modbusPoints": DEFAULT_MODBUS_POINTS,
    "modbusDisplay": "hex",
    "s7Points": DEFAULT_S7_POINTS,
    "s7Form": DEFAULT_S7_FORM,
    "s7Display": "hex",
    "s7Interval": 1000,
    "readonly": False,
    "rememberWindow": True,
    "alwaysOnTop": False,
    "darkTheme": False,
}

_settings = JsonStore("settings.json", {})
_records = JsonStore("records.json", [])
_kb_custom = JsonStore("kb_custom.json", [])
_http = JsonStore("http.json", {"form": {}, "history": []})
_scenarios = JsonStore("scenarios.json", [])
_scenario_runs = JsonStore("scenario_runs.json", [])
_audit_logs = JsonStore("audit_logs.json", [])


def settings() -> dict:
    """默认设置 + 已保存覆盖项（支持前端自行追加的 serialForm/serialHistory/sshSnippets 等键）。"""
    d = copy.deepcopy(DEFAULT_SETTINGS)
    stored = _settings.read() or {}  # read() 已返回独立副本，无需再逐项深拷贝
    if isinstance(stored, dict):
        for k, v in stored.items():
            d[k] = v
    return d


def save_settings(patch: dict) -> dict:
    """合并写入设置：允许任意自定义键。"""
    def _upd(d):
        for k, v in (patch or {}).items():
            if isinstance(k, str) and k not in ("ok", "error"):
                d[k] = v
    _settings.update(_upd)
    return settings()


def records() -> list:
    return _records.read() or []


def save_records(rows: list) -> list:
    return _records.write(rows)


def kb_custom() -> list:
    return _kb_custom.read() or []


def save_kb_custom(rows: list) -> list:
    return _kb_custom.write(rows)


def http_data() -> dict:
    d = _http.read() or {}
    if not isinstance(d, dict):
        d = {}
    d.setdefault("form", {})
    d.setdefault("history", [])
    return d


def save_http_data(data: dict) -> dict:
    return _http.write(data)


def scenarios() -> list:
    return _scenarios.read() or []


def save_scenarios(rows: list) -> list:
    return _scenarios.write(rows)


def scenario_runs() -> list:
    return _scenario_runs.read() or []


def save_scenario_runs(rows: list) -> list:
    return _scenario_runs.write(rows)


def audit_logs() -> list:
    return _audit_logs.read() or []


def save_audit_logs(rows: list) -> list:
    return _audit_logs.write(rows)


def mutate_audit_logs(fn: Callable[[list], Any]) -> None:
    """就地追加/裁剪审计日志，避免每次全量读+深拷贝+回写。"""
    _audit_logs.mutate(fn)


def mutate_http_data(fn: Callable[[dict], Any]) -> None:
    _http.mutate(fn)


def mutate_scenario_runs(fn: Callable[[list], Any]) -> None:
    _scenario_runs.mutate(fn)


def reset_all_for_tests() -> None:
    """测试辅助：重置内存缓存路径（通常在更换 UTW_DATA_DIR 后调用）。"""
    global _settings, _records, _kb_custom, _http, _scenarios, _scenario_runs, _audit_logs
    _settings = JsonStore("settings.json", {})
    _records = JsonStore("records.json", [])
    _kb_custom = JsonStore("kb_custom.json", [])
    _http = JsonStore("http.json", {"form": {}, "history": []})
    _scenarios = JsonStore("scenarios.json", [])
    _scenario_runs = JsonStore("scenario_runs.json", [])
    _audit_logs = JsonStore("audit_logs.json", [])
