# -*- coding: utf-8 -*-
"""审计日志：记录写入类操作，字段结构与 v1.1.9 一致：

    {"id": 自增整数, "ts": 浮点时间戳, "proto": "modbus/s7/sftp/ssh/serial/http/system",
     "action": "write/save/mkdir/...", "target": ..., "old_value": ..., "new_value": ...,
     "ok": 1|0, "error": ..., "host": "ip:port"}

只读模式开启后，写入入口先调用 `block_if_readonly()`，命中即记录失败日志并抛 ApiError。
"""
from __future__ import annotations

import threading
import time

from .. import store
from ..contract import ApiError

MAX_LOGS = 5000
_lock = threading.RLock()


def readonly() -> bool:
    return bool(store.settings().get("readonly"))


def set_readonly(flag: bool) -> bool:
    store.save_settings({"readonly": bool(flag)})
    return bool(flag)


def log(proto: str, action: str, target: str = "", old_value: str = "", new_value: str = "",
        ok: bool = True, error: str = "", host: str = "") -> dict:
    """追加一条审计日志并返回（就地修改+落盘，不再整表深拷贝）。"""
    item: dict = {}
    with _lock:
        def _append(rows) -> None:
            nonlocal item
            if not isinstance(rows, list):
                rows = []
                return
            last = rows[-1] if rows else None
            next_id = 1
            if isinstance(last, dict) and str(last.get("id", "")).isdigit():
                next_id = int(last["id"]) + 1  # 追加有序，取末条 id 即可，O(1)
            elif rows:
                try:
                    next_id = max(int(r.get("id") or 0) for r in rows if isinstance(r, dict)) + 1
                except Exception:
                    next_id = len(rows) + 1
            item = {
                "id": next_id,
                "ts": time.time(),
                "proto": str(proto or "system"),
                "action": str(action or ""),
                "target": str(target or "")[:1000],
                "old_value": str(old_value or "")[:2000],
                "new_value": str(new_value or "")[:2000],
                "ok": 1 if ok else 0,
                "error": str(error or "")[:2000],
                "host": str(host or ""),
            }
            rows.append(item)
            if len(rows) > MAX_LOGS:
                del rows[: len(rows) - MAX_LOGS]

        store.mutate_audit_logs(_append)
    return item


def _readonly_message(label: str) -> str:
    return f"只读模式已开启，{label}被拦截；可在「审计日志」页关闭只读模式"


def block_if_readonly(proto: str, action: str, label: str, target: str = "", host: str = "") -> None:
    """只读模式下记录失败审计并抛出 ApiError；未开启则直接返回。"""
    if readonly():
        msg = _readonly_message(label)
        log(proto, action, target=target, new_value="", ok=False, error=msg, host=host)
        raise ApiError(msg, 400)


def query(limit: int = 300, proto: str = "", host: str = "", only_failed: bool = False,
          minutes: int = 0, keyword: str = "") -> list[dict]:
    rows = list(reversed(store.audit_logs()))
    proto = str(proto or "").strip().lower()
    host = str(host or "").strip()
    keyword = str(keyword or "").strip().lower()
    if proto:
        rows = [r for r in rows if str(r.get("proto", "")).lower() == proto]
    if host:
        rows = [r for r in rows if host in str(r.get("host", ""))]
    if only_failed:
        rows = [r for r in rows if not r.get("ok")]
    if minutes and int(minutes) > 0:
        cutoff = time.time() - int(minutes) * 60
        rows = [r for r in rows if float(r.get("ts") or 0) >= cutoff]
    if keyword:
        def hit(r: dict) -> bool:
            hay = " ".join(str(r.get(k, "")) for k in ("proto", "target", "old_value", "new_value", "error", "host")).lower()
            return keyword in hay
        rows = [r for r in rows if hit(r)]
    try:
        limit = max(1, min(int(limit or 300), 5000))
    except (TypeError, ValueError):
        limit = 300
    return rows[:limit]


def stats() -> dict:
    rows = store.audit_logs()
    today = time.strftime("%Y-%m-%d", time.localtime())
    return {
        "total": len(rows),
        "today": sum(1 for r in rows if time.strftime("%Y-%m-%d", time.localtime(float(r.get("ts") or 0))) == today),
        "failed": sum(1 for r in rows if not r.get("ok")),
        "readonly": readonly(),
    }


def hosts() -> list[str]:
    out: list[str] = []
    for r in reversed(store.audit_logs()):
        h = str(r.get("host") or "")
        if h and h not in out:
            out.append(h)
    return out


def logs_payload(limit: int = 300, proto: str = "", host: str = "", only_failed: bool = False,
                 minutes: int = 0, keyword: str = "") -> dict:
    return {
        "logs": query(limit, proto, host, only_failed, minutes, keyword),
        "stats": stats(),
        "hosts": hosts(),
    }


def export_rows(host: str | None = None) -> list[list[str]]:
    """服务端 CSV 导出（保留给脚本调用；前端自身也会用日志数据本地导出 CSV）。"""
    headers = ["时间", "协议", "主机", "动作", "目标", "改前", "改后", "结果", "错误"]
    out = [headers]
    for r in store.audit_logs():
        if host and host not in str(r.get("host", "")):
            continue
        out.append([
            time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(float(r.get("ts") or 0))),
            r.get("proto", ""),
            r.get("host", ""),
            r.get("action", ""),
            r.get("target", ""),
            r.get("old_value", ""),
            r.get("new_value", ""),
            "成功" if r.get("ok") else "失败",
            r.get("error", ""),
        ])
    return out
