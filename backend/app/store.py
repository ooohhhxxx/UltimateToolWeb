# -*- coding: utf-8 -*-
"""JSON 文件存储：线程安全、原子写入（先写临时文件再 replace）。

存储结构对齐 v1.1.9：
- settings.json 保存设置（仅存覆盖项，读取时与默认值合并）；Modbus/S7 点位表、表单、显示模式都存设置里
- records.json 连接记录（内部含密码，公开视图脱敏）
- kb_custom.json 自定义知识库条目；http.json 保存 HTTP 表单与历史
- scenarios.json / scenario_runs.json 场景与运行记录；audit_logs.jsonl 审计日志（追加式，兼容旧 audit_logs.json 自动迁移）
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



class JsonlLogStore:
    """追加式日志存储（JSONL，每行一条 JSON）：O(1) 追加，读取走内存快照。

    - append: 直接向文件末尾追加一行并 fsync，不再每次重写整个 JSON 数组
    - 文件行数超过 max_rows + slack 时整体压缩为最近 max_rows 条
    - 兼容旧版 JSON 数组文件：首次启动导入并保留 *.pre-jsonl.bak 备份
    """

    def __init__(self, name: str, legacy_name: str, max_rows: int = 5000, slack: int = 300):
        self.path = data_dir() / name
        self.legacy_path = data_dir() / legacy_name
        self._max = max_rows
        self._slack = slack
        self._lock = threading.RLock()
        self._rows: list = []
        self._file_rows = 0
        self._last_id = 0
        self._load()

    def _load(self) -> None:
        if self.path.exists():
            rows: list = []
            file_rows = 0
            try:
                for line in self.path.read_text(encoding="utf-8", errors="replace").splitlines():
                    line = line.strip()
                    if not line:
                        continue
                    file_rows += 1
                    try:
                        obj = json.loads(line)
                    except Exception:
                        continue  # 容忍断电造成的半行
                    if isinstance(obj, dict):
                        rows.append(obj)
            except OSError:
                pass
            self._file_rows = file_rows
            self._rows = rows[-self._max:]
            self._recalc_last_id()
            if self._file_rows > len(self._rows):
                self._compact()
            return
        rows = []
        if self.legacy_path.exists():
            try:
                data = json.loads(self.legacy_path.read_text(encoding="utf-8-sig"))
                if isinstance(data, list):
                    rows = [r for r in data if isinstance(r, dict)]
            except Exception:
                rows = []
            try:
                os.replace(self.legacy_path, self.legacy_path.with_name(self.legacy_path.name + ".pre-jsonl.bak"))
            except OSError:
                pass
        self._rows = rows[-self._max:]
        self._recalc_last_id()
        self._compact()

    def _recalc_last_id(self) -> None:
        last = 0
        for r in self._rows:
            try:
                last = max(last, int(r.get("id") or 0))
            except (TypeError, ValueError):
                pass
        self._last_id = last

    def _compact(self) -> None:
        tmp = self.path.with_name(f"{self.path.name}.{uuid.uuid4().hex[:8]}.tmp")
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                for r in self._rows:
                    f.write(json.dumps(r, ensure_ascii=False, separators=(",", ":")) + "\n")
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.path)
            self._file_rows = len(self._rows)
        except Exception:
            try:
                if tmp.exists():
                    tmp.unlink()
            except OSError:
                pass
            raise

    def next_id(self) -> int:
        with self._lock:
            self._last_id += 1
            return self._last_id

    def append(self, item: dict) -> None:
        with self._lock:
            self._rows.append(item)
            if len(self._rows) > self._max:
                del self._rows[: len(self._rows) - self._max]
            line = json.dumps(item, ensure_ascii=False, separators=(",", ":")) + "\n"
            with open(self.path, "a", encoding="utf-8") as f:
                f.write(line)
                f.flush()
                os.fsync(f.fileno())
            self._file_rows += 1
            if self._file_rows > self._max + self._slack:
                self._compact()

    def snapshot(self, fn: Callable[[list], Any]) -> Any:
        """在锁内直接读内存列表（fn 不得修改列表）。"""
        with self._lock:
            return fn(self._rows)

    def read(self) -> list:
        with self._lock:
            return copy.deepcopy(self._rows)

    def replace(self, rows: list) -> list:
        with self._lock:
            self._rows = [copy.deepcopy(r) for r in (rows or []) if isinstance(r, dict)][-self._max:]
            self._recalc_last_id()
            self._compact()
            return copy.deepcopy(self._rows)

    def write(self, rows: list) -> list:
        """与 JsonStore.write 同名的整表替换（兼容旧调用）。"""
        return self.replace(rows)

    def write(self, rows: list) -> list:
        """与 JsonStore.write 同名的整表替换（兼容旧调用）。"""
        return self.replace(rows)

    def mutate(self, fn: Callable[[list], Any]) -> None:
        with self._lock:
            fn(self._rows)
            del self._rows[: max(0, len(self._rows) - self._max)]
            self._recalc_last_id()
            self._compact()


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
_audit_logs = JsonlLogStore("audit_logs.jsonl", "audit_logs.json", max_rows=5000)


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
    """就地修改审计日志并重写压缩文件（低频，兼容旧调用）。"""
    _audit_logs.mutate(fn)


def audit_next_id() -> int:
    return _audit_logs.next_id()


def append_audit(item: dict) -> None:
    _audit_logs.append(item)


def audit_snapshot(fn: Callable[[list], Any]) -> Any:
    return _audit_logs.snapshot(fn)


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
    _audit_logs = JsonlLogStore("audit_logs.jsonl", "audit_logs.json", max_rows=5000)
