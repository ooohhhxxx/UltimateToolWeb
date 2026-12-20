# -*- coding: utf-8 -*-
"""诊断知识库：内置 13 条常见故障条目（与原版内容一致）+ 用户自建条目。

契约对齐 v1.1.9：
- list → {"entries": [...], "protocols": ["ssh","modbus","s7","serial","http","any"]}
- get  → 条目对象（不存在 404 {"error": "条目不存在：id"}）
- save → 条目对象；内置条目不可修改（另存为新条目）；标题不能为空
- delete → {"ok": true}；不存在 {"ok": false}；内置 {"error": "内置条目不可删除"}
条目字段：id(整数), slug, title, protocol, symptoms, cause, remedy, tags, builtin(1|0), updated(浮点)
"""
from __future__ import annotations

import json
import re
import threading
import time
from pathlib import Path

from .. import store
from ..contract import ApiError

PROTOCOLS = ("ssh", "modbus", "s7", "serial", "http", "any")
_DATA = Path(__file__).resolve().parent.parent / "data" / "kb_builtin.json"
_BOOT_TS = time.time()
_lock = threading.RLock()


def _load_builtin() -> list[dict]:
    try:
        rows = json.loads(_DATA.read_text(encoding="utf-8"))
    except Exception:
        rows = []
    out = []
    for r in rows:
        out.append({
            "id": int(r.get("id") or 0),
            "slug": r.get("slug"),
            "title": str(r.get("title") or ""),
            "protocol": str(r.get("protocol") or "any"),
            "symptoms": str(r.get("symptoms") or ""),
            "cause": str(r.get("cause") or ""),
            "remedy": str(r.get("remedy") or ""),
            "tags": str(r.get("tags") or ""),
            "builtin": 1,
            "updated": _BOOT_TS,
        })
    return out


_BUILTIN: list[dict] = _load_builtin()
_BUILTIN_IDS = {b["id"] for b in _BUILTIN}


def _public(e: dict) -> dict:
    return {
        "id": e.get("id"),
        "slug": e.get("slug"),
        "title": e.get("title", ""),
        "protocol": e.get("protocol", "any"),
        "symptoms": e.get("symptoms", ""),
        "cause": e.get("cause", ""),
        "remedy": e.get("remedy", ""),
        "tags": e.get("tags", ""),
        "builtin": int(e.get("builtin") or 0),
        "updated": float(e.get("updated") or 0),
    }


def _custom_public(e: dict) -> dict:
    return {
        "id": int(e.get("id") or 0),
        "slug": e.get("slug") if e.get("slug") else None,
        "title": str(e.get("title") or ""),
        "protocol": str(e.get("protocol") or "any"),
        "symptoms": str(e.get("symptoms") or ""),
        "cause": str(e.get("cause") or ""),
        "remedy": str(e.get("remedy") or ""),
        "tags": str(e.get("tags") or ""),
        "builtin": 0,
        "updated": float(e.get("updated") or 0),
    }


def _all_public() -> list[dict]:
    items = [_public(b) for b in _BUILTIN]
    for e in store.kb_custom():
        if isinstance(e, dict):
            items.append(_custom_public(e))
    items.sort(key=lambda e: (0 if e["builtin"] else 1, int(e["id"] or 0)))
    return items


def list_entries(q: str = "", protocol: str = "", limit: int = 200) -> dict:
    items = _all_public()
    proto = str(protocol or "").strip().lower()
    if proto and proto not in ("all", "*"):
        items = [e for e in items if str(e.get("protocol", "")).lower() == proto]
    kw = str(q or "").strip().lower()
    if kw:
        terms = [t for t in re.split(r"\s+", kw) if t]

        def hit(e: dict) -> bool:
            hay = " ".join(str(e.get(k, "")) for k in ("title", "symptoms", "cause", "remedy", "tags")).lower()
            return all(t in hay for t in terms)

        items = [e for e in items if hit(e)]
    try:
        limit = max(1, min(int(limit or 200), 1000))
    except (TypeError, ValueError):
        limit = 200
    return {"entries": items[:limit], "protocols": list(PROTOCOLS)}


def _parse_id(kid):
    s = str(kid if kid is not None else "").strip()
    if s.isdigit():
        return int(s)
    return None


def get_entry(kid) -> dict:
    n = _parse_id(kid)
    if n is None:
        raise ApiError(f"条目不存在：{kid}", 404)
    for b in _BUILTIN:
        if b["id"] == n:
            return _public(b)
    for e in store.kb_custom():
        if isinstance(e, dict) and int(e.get("id") or 0) == n:
            return _custom_public(e)
    raise ApiError(f"条目不存在：{kid}", 404)


def save_entry(body: dict) -> dict:
    if not isinstance(body, dict):
        raise ApiError("参数格式不正确")
    title = str(body.get("title") or "").strip()
    if not title:
        raise ApiError("标题不能为空")
    if len(title) > 200:
        raise ApiError("标题过长（最多 200 字）")
    eid = _parse_id(body.get("id")) if body.get("id") not in (None, "", 0) else None
    if eid is not None and eid in _BUILTIN_IDS:
        raise ApiError("内置条目不可修改，请「另存为」一条自己的")
    protocol = str(body.get("protocol") or "any").lower()
    if protocol not in PROTOCOLS:
        protocol = "any"
    fields = {
        "title": title,
        "protocol": protocol,
        "symptoms": str(body.get("symptoms") or "")[:4000],
        "cause": str(body.get("cause") or "")[:4000],
        "remedy": str(body.get("remedy") or "")[:8000],
        "tags": str(body.get("tags") or "")[:400],
    }
    now = time.time()
    with _lock:
        rows = store.kb_custom()
        if eid is not None:
            idx = next((i for i, e in enumerate(rows) if isinstance(e, dict) and int(e.get("id") or 0) == eid), None)
            if idx is not None:
                rows[idx] = {**rows[idx], **fields, "updated": now}
                store.save_kb_custom(rows)
                return _custom_public(rows[idx])
        max_id = max([0] + list(_BUILTIN_IDS) + [int(e.get("id") or 0) for e in rows if isinstance(e, dict)])
        rec = {"id": max_id + 1, "slug": None, "builtin": 0, "updated": now, **fields}
        rows.append(rec)
        store.save_kb_custom(rows)
        return _custom_public(rec)


def remove_entry(kid) -> dict:
    n = _parse_id(kid)
    if n is not None and n in _BUILTIN_IDS:
        raise ApiError("内置条目不可删除")
    with _lock:
        rows = store.kb_custom()
        left = [e for e in rows if not (isinstance(e, dict) and int(e.get("id") or 0) == n)]
        if len(left) == len(rows):
            return {"ok": False}
        store.save_kb_custom(left)
        return {"ok": True}


def match(protocol: str, text: str, limit: int = 3) -> list[dict]:
    """按协议 + 文本匹配条目（场景失败自动提示用）。"""
    text = str(text or "").lower()
    proto = str(protocol or "").lower()
    if not text:
        return []
    scored: list[tuple[int, dict]] = []
    for e in _all_public():
        ep = str(e.get("protocol") or "any").lower()
        if proto and ep not in (proto, "any"):
            continue
        score = 0
        hay = " ".join(str(e.get(k, "")) for k in ("title", "symptoms", "cause", "remedy", "tags")).lower()
        for tok in re.findall(r"[a-z0-9_.-]{3,}|[\u4e00-\u9fa5]{2,}", text):
            if tok in hay:
                score += 3 if len(tok) >= 4 else 1
        if score > 0:
            scored.append((score, e))
    scored.sort(key=lambda x: -x[0])
    try:
        limit = max(1, min(int(limit or 3), 10))
    except (TypeError, ValueError):
        limit = 3
    out = []
    for s, e in scored[:limit]:
        d = dict(e)
        d["score"] = s
        out.append(d)
    return out


def match_payload(protocol: str, text: str, limit: int = 3) -> dict:
    return {"entries": match(protocol, text, limit)}
