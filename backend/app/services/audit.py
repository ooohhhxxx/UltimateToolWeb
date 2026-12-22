# -*- coding: utf-8 -*-
"""审计日志：记录写入类操作，字段结构与 v1.1.9 一致：

    {"id": 自增整数, "ts": 浮点时间戳, "proto": "modbus/s7/sftp/ssh/serial/http/system",
     "action": "write/save/mkdir/...", "target": ..., "old_value": ..., "new_value": ...,
     "ok": 1|0, "error": ..., "host": "ip:port"}

只读模式开启后，写入入口先调用 `block_if_readonly()`，命中即记录失败日志并抛 ApiError。

存储为追加式 JSONL（store.JsonlLogStore）：写入 O(1)，查询在内存快照上单趟完成。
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
    """追加一条审计日志并返回（追加式 JSONL 落盘，O(1)）。"""
    with _lock:
        item = {
            "id": store.audit_next_id(),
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
        store.append_audit(item)
    return item


def _readonly_message(label: str) -> str:
    return f"只读模式已开启，{label}被拦截；可在「审计日志」页关闭只读模式"


def block_if_readonly(proto: str, action: str, label: str, target: str = "", host: str = "") -> None:
    """只读模式下记录失败审计并抛出 ApiError；未开启则直接返回。"""
    if readonly():
        msg = _readonly_message(label)
        log(proto, action, target=target, new_value="", ok=False, error=msg, host=host)
        raise ApiError(msg, 400)


def _today_start() -> float:
    t = time.localtime()
    return time.mktime((t.tm_year, t.tm_mon, t.tm_mday, 0, 0, 0, 0, 0, -1))


def _build_matcher(proto: str, host: str, only_failed: bool, minutes: int, keyword: str):
    """把过滤条件编译成单条记录判定函数，避免对整表多次复制/过滤。"""
    proto_l = str(proto or "").strip().lower()
    host_s = str(host or "").strip()
    kw = str(keyword or "").strip().lower()
    cutoff = time.time() - int(minutes) * 60 if (minutes and int(minutes) > 0) else 0.0

    def match(r: dict) -> bool:
        if proto_l and str(r.get("proto", "")).lower() != proto_l:
            return False
        if host_s and host_s not in str(r.get("host", "")):
            return False
        if only_failed and r.get("ok"):
            return False
        if cutoff and float(r.get("ts") or 0) < cutoff:
            return False
        if kw:
            hay = " ".join(str(r.get(k, "")) for k in
                           ("proto", "target", "old_value", "new_value", "error", "host")).lower()
            if kw not in hay:
                return False
        return True

    return match


def query(limit: int = 300, proto: str = "", host: str = "", only_failed: bool = False,
          minutes: int = 0, keyword: str = "") -> list[dict]:
    try:
        limit = max(1, min(int(limit or 300), 5000))
    except (TypeError, ValueError):
        limit = 300
    match = _build_matcher(proto, host, only_failed, minutes, keyword)
    out: list[dict] = []

    def _work(rows: list) -> None:
        for r in reversed(rows):
            if len(out) >= limit:
                break
            if match(r):
                out.append(dict(r))

    store.audit_snapshot(_work)
    return out


def logs_payload(limit: int = 300, proto: str = "", host: str = "", only_failed: bool = False,
                 minutes: int = 0, keyword: str = "") -> dict:
    """日志页一次请求返回 {logs, stats, hosts}：单次加锁、单趟统计，不再整表深拷贝三次。"""
    try:
        limit = max(1, min(int(limit or 300), 5000))
    except (TypeError, ValueError):
        limit = 300
    match = _build_matcher(proto, host, only_failed, minutes, keyword)
    today_start = _today_start()
    logs: list[dict] = []
    hosts_out: list[str] = []
    seen: set[str] = set()
    counters = {"total": 0, "today": 0, "failed": 0}

    def _work(rows: list) -> None:
        counters["total"] = len(rows)
        failed = 0
        today = 0
        for r in rows:
            if not r.get("ok"):
                failed += 1
            if float(r.get("ts") or 0) >= today_start:
                today += 1
        counters["failed"] = failed
        counters["today"] = today
        for r in reversed(rows):
            if len(logs) < limit and match(r):
                logs.append(dict(r))
            h = str(r.get("host") or "")
            if h and h not in seen:
                seen.add(h)
                hosts_out.append(h)

    store.audit_snapshot(_work)
    return {
        "logs": logs,
        "stats": {"total": counters["total"], "today": counters["today"],
                  "failed": counters["failed"], "readonly": readonly()},
        "hosts": hosts_out,
    }


def stats() -> dict:
    today_start = _today_start()

    def _work(rows: list) -> dict:
        return {
            "total": len(rows),
            "today": sum(1 for r in rows if float(r.get("ts") or 0) >= today_start),
            "failed": sum(1 for r in rows if not r.get("ok")),
            "readonly": readonly(),
        }

    return store.audit_snapshot(_work)


def hosts() -> list[str]:
    out: list[str] = []
    seen: set[str] = set()

    def _work(rows: list) -> None:
        for r in reversed(rows):
            h = str(r.get("host") or "")
            if h and h not in seen:
                seen.add(h)
                out.append(h)

    store.audit_snapshot(_work)
    return out


def export_rows(host: str | None = None) -> list[list[str]]:
    """服务端 CSV 导出（保留给脚本调用；前端自身也会用日志数据本地导出 CSV）。"""
    headers = ["时间", "协议", "主机", "动作", "目标", "改前", "改后", "结果", "错误"]
    out = [headers]

    def _work(rows: list) -> None:
        for r in rows:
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

    store.audit_snapshot(_work)
    return out
