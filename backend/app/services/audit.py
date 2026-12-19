# -*- coding: utf-8 -*-
"""审计日志：记录所有写入类操作（Modbus/S7 写入、串口发送、HTTP 发送、场景执行等）。

只读模式开启后，所有写入入口先调用 `ensure_writable()`，不通过直接拒绝。
"""
from __future__ import annotations

import threading
import time
import uuid
from collections import Counter

from ..contract import fail
from ..store import JsonStore, save_settings, settings

# 审计日志体积上限，超出丢最旧
MAX_LOGS = 5000

_logs = JsonStore("audit_logs.json", [])
_lock = threading.Lock()


def readonly() -> bool:
    return bool(settings().get("audit_readonly"))


def set_readonly(flag: bool) -> dict:
    save_settings({"audit_readonly": bool(flag)})
    log("system", "只读模式", "开启" if flag else "关闭")
    return readonly()


def ensure_writable(target: str = "") -> dict | None:
    """只读模式开启时返回 fail(...)，否则 None。"""
    if readonly():
        return fail("当前为只读模式，已拦截写入操作" + (f"（{target}）" if target else ""))
    return None


def log(host: str, action: str, detail: str = "") -> dict:
    item = {
        "id": uuid.uuid4().hex[:12],
        "ts": int(time.time()),
        "host": str(host or "-"),
        "action": str(action or ""),
        "detail": str(detail or "")[:2000],
    }
    with _lock:
        def _upd(rows):
            rows.append(item)
            if len(rows) > MAX_LOGS:
                del rows[: len(rows) - MAX_LOGS]
        _logs.update(_upd)
    return item


def query(host: str | None = None, action: str | None = None, limit: int = 200) -> dict:
    rows = _logs.read()
    if host:
        rows = [r for r in rows if r.get("host") == host]
    if action:
        rows = [r for r in rows if r.get("action") == action]
    rows = list(reversed(rows))
    try:
        limit = max(1, min(int(limit or 200), 2000))
    except (TypeError, ValueError):
        limit = 200
    return rows[:limit]


def stats() -> dict:
    rows = _logs.read()
    hosts = Counter(r.get("host", "-") for r in rows)
    actions = Counter(r.get("action", "") for r in rows)
    by_day = Counter(time.strftime("%Y-%m-%d", time.localtime(r.get("ts", 0))) for r in rows)
    return {
        "total": len(rows),
        "readonly": readonly(),
        "hosts": [{"name": k, "count": v} for k, v in hosts.most_common()],
        "actions": [{"name": k, "count": v} for k, v in actions.most_common()],
        "days": [{"date": k, "count": v} for k, v in sorted(by_day.items())][-30:],
    }


def export_rows(host: str | None = None) -> list[list[str]]:
    headers = ["时间", "主机", "操作", "详情"]
    out = [headers]
    for r in reversed(_logs.read()):
        if host and r.get("host") != host:
            continue
        out.append([
            time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(r.get("ts", 0))),
            r.get("host", "-"),
            r.get("action", ""),
            r.get("detail", ""),
        ])
    return out
