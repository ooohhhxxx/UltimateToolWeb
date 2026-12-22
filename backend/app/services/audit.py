# -*- coding: utf-8 -*-
"""审计日志：记录写入类操作，字段结构与 v1.1.9 一致：

    {"id": 自增整数, "ts": 浮点时间戳, "proto": "modbus/s7/sftp/ssh/serial/http/system",
     "action": "write/save/mkdir/...", "target": ..., "old_value": ..., "new_value": ...,
     "ok": 1|0, "error": ..., "host": "ip:port"}

只读模式开启后，写入入口先调用 `block_if_readonly()`，命中即记录失败日志并抛 ApiError。

存储为 SQLite ``audit_logs`` 表（见 store.py）：写入单条 INSERT，过滤/分页/统计全部下推 SQL。
"""
from __future__ import annotations

import threading
import time

from .. import store
from ..contract import ApiError

MAX_LOGS = store.MAX_AUDIT_LOGS
_lock = threading.RLock()


def readonly() -> bool:
    return bool(store.settings().get("readonly"))


def set_readonly(flag: bool) -> bool:
    store.save_settings({"readonly": bool(flag)})
    return bool(flag)


def log(proto: str, action: str, target: str = "", old_value: str = "", new_value: str = "",
        ok: bool = True, error: str = "", host: str = "") -> dict:
    """插入一条审计日志并返回（含自增 id）。"""
    item = {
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
    with _lock:
        store.append_audit(item)
    return {"id": item["id"], **item}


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
    return store.audit_query(limit, proto, host, only_failed, minutes, keyword)


def logs_payload(limit: int = 300, proto: str = "", host: str = "", only_failed: bool = False,
                 minutes: int = 0, keyword: str = "") -> dict:
    """日志页一次请求的数据：SQL 过滤/分页 + 统计 + 主机列表。"""
    payload = store.audit_dashboard(limit, proto, host, only_failed, minutes, keyword)
    payload["stats"]["readonly"] = readonly()
    return payload


def stats() -> dict:
    s = store.audit_stats()
    s["readonly"] = readonly()
    return s


def hosts() -> list[str]:
    return store.audit_hosts()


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
