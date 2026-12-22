# -*- coding: utf-8 -*-
from __future__ import annotations

import asyncio
import copy
import csv
import io
import json
import os
import time
import uuid

from fastapi import APIRouter, Request

from app import secret, store
from app.contract import ApiError
from app.paths import APP_VERSION
from app.routers.common import now_text, read_body
from app.services.ssh import manager as ssh

router = APIRouter()

# ---------------- 连接记录 ----------------
def _record_public(r: dict) -> dict:
    return {
        "id": r.get("id"),
        "host": r.get("host", ""),
        "port": int(r.get("port") or 22),
        "username": r.get("username") or r.get("user") or "",
        "encoding": r.get("encoding") or "UTF-8",
        "label": r.get("label") or "手动新建",
        "key_path": r.get("key_path") or "",
        "has_password": bool(r.get("password")),
        "has_passphrase": bool(r.get("key_passphrase")),
    }


def _migrate_records() -> int:
    """把历史版本留在 records.json 里的明文密码/口令就地升级为 DPAPI 密文。"""
    try:
        rows = store.records()
        changed = 0
        for r in rows:
            if not isinstance(r, dict):
                continue
            for k in ("password", "key_passphrase"):
                v = r.get(k) or ""
                if v and not secret.is_protected(v):
                    r[k] = secret.encrypt(v)
                    changed += 1
        if changed:
            store.save_records(rows)
        return changed
    except Exception:
        return 0


def _norm_record(body: dict, old: dict | None = None) -> dict:
    host = str(body.get("host") if "host" in body else (old or {}).get("host") or "").strip()
    username = str(body.get("username") if "username" in body else (old or {}).get("username") or "").strip()
    if not host:
        raise ApiError("主机不能为空")
    if not username:
        raise ApiError("用户名不能为空")
    try:
        port = int(body.get("port") if body.get("port") not in (None, "") else (old or {}).get("port") or 22)
    except (TypeError, ValueError):
        raise ApiError("端口必须是数字") from None
    if not (1 <= port <= 65535):
        raise ApiError("端口超出范围（1~65535）")
    encoding = str(body.get("encoding") if body.get("encoding") not in (None, "") else (old or {}).get("encoding") or "UTF-8")
    label = str(body.get("label") if body.get("label") not in (None, "") else (old or {}).get("label") or "手动新建").strip() or "手动新建"
    key_path = str(body.get("key_path") if "key_path" in body else (old or {}).get("key_path") or "").strip()
    password = secret.decrypt((old or {}).get("password") or "")
    key_passphrase = secret.decrypt((old or {}).get("key_passphrase") or "")
    if body.get("clear_password"):
        password = ""
    elif body.get("password"):
        password = str(body.get("password"))
    if body.get("clear_passphrase"):
        key_passphrase = ""
    elif body.get("key_passphrase"):
        key_passphrase = str(body.get("key_passphrase"))
    return {
        "id": (old or {}).get("id") or uuid.uuid4().hex,
        "host": host, "port": port, "username": username, "encoding": encoding,
        "label": label, "key_path": key_path,
        "password": secret.encrypt(password), "key_passphrase": secret.encrypt(key_passphrase),
    }


@router.get("/api/records")
def records_list():
    return {"records": [_record_public(r) for r in store.records()]}


@router.post("/api/records")
async def records_save(request: Request):
    body = await read_body(request)
    rows = store.records()
    old = None
    if body.get("id"):
        old = next((r for r in rows if r.get("id") == body.get("id")), None)
    if old is None:
        # 同一 主机+端口+用户名 视为同一条记录（保存时更新）
        try:
            p = int(body.get("port") or 22)
        except (TypeError, ValueError):
            p = 22
        cand = next((r for r in rows if r.get("host") == str(body.get("host") or "").strip()
                     and int(r.get("port") or 0) == p
                     and (r.get("username") or "") == str(body.get("username") or "").strip()), None)
        old = cand
    rec = _norm_record(body, old)
    if old is not None:
        idx = rows.index(old)
        rows[idx] = rec
    else:
        rows.append(rec)
    store.save_records(rows)
    return {"record": _record_public(rec)}


@router.delete("/api/records/{rid}")
def records_delete(rid: str):
    rows = store.records()
    left = [r for r in rows if r.get("id") != rid]
    if len(left) == len(rows):
        return {"ok": False}
    store.save_records(left)
    return {"ok": True}


@router.post("/api/records/clear")
def records_clear():
    store.save_records([])
    return {"ok": True}


def _import_records(incoming: list) -> tuple[int, int]:
    rows = store.records()
    added = skipped = 0
    for r in incoming:
        if not isinstance(r, dict):
            skipped += 1
            continue
        host = str(r.get("host") or "").strip()
        username = str(r.get("username") or r.get("user") or "").strip()
        if not host or not username:
            skipped += 1
            continue
        try:
            port = int(r.get("port") or 22)
        except (TypeError, ValueError):
            port = 22
        dup = any(x.get("host") == host and int(x.get("port") or 0) == port
                  and (x.get("username") or "") == username for x in rows)
        if dup:
            skipped += 1
            continue
        rows.append({
            "id": uuid.uuid4().hex, "host": host, "port": port, "username": username,
            "encoding": str(r.get("encoding") or "UTF-8"), "label": str(r.get("label") or "导入"),
            "key_path": str(r.get("key_path") or ""),
            "password": secret.encrypt(r.get("password") or ""),
            "key_passphrase": secret.encrypt(r.get("key_passphrase") or ""),
        })
        added += 1
    store.save_records(rows)
    return added, skipped


@router.post("/api/records/{rid}/connect")
async def records_connect(rid: str, request: Request, connect_id: str | None = None):
    rows = store.records()
    rec = next((r for r in rows if r.get("id") == rid), None)
    if rec is None:
        raise ApiError("'连接记录不存在'")
    body = await read_body(request)
    password = body.get("password") or secret.decrypt(rec.get("password") or "")
    key_path = body.get("key_path") if body.get("key_path") not in (None, "") else rec.get("key_path")
    key_passphrase = body.get("key_passphrase") or secret.decrypt(rec.get("key_passphrase") or "")
    payload = {
        "host": rec.get("host"), "port": rec.get("port", 22), "username": rec.get("username"),
        "password": password, "key_path": key_path or None, "key_passphrase": key_passphrase or None,
        "encoding": body.get("encoding") or rec.get("encoding") or "UTF-8",
        "label": f"{rec.get('host')}:{rec.get('port', 22)}",
        "connect_id": connect_id or body.get("connect_id"),
    }
    return await asyncio.to_thread(ssh.connect, payload)


def _export_records_payload() -> dict:
    return {
        "app": "调试工具",
        "version": APP_VERSION,
        "exported_at": now_text(),
        "records": [_record_public(r) for r in store.records()],
    }


@router.get("/api/records/export")
def records_export():
    return _export_records_payload()


@router.post("/api/records/import")
async def records_import(request: Request):
    body = await read_body(request)
    incoming = body.get("records") if isinstance(body, dict) else body
    if not isinstance(incoming, list):
        raise ApiError("导入内容缺少 records 列表")
    added, skipped = _import_records(incoming)
    return {"imported": added, "skipped": skipped, "total": len(incoming)}


_migrate_records()


# ---------------- 备份 ----------------
@router.get("/api/backup/export")
def backup_export():
    return {
        "app": "调试工具",
        "version": APP_VERSION,
        "exported_at": now_text(),
        "settings": store.settings(),
        "records": [_record_public(r) for r in store.records()],
    }


@router.post("/api/backup/import")
async def backup_import(request: Request):
    body = await read_body(request)
    settings_in = body.get("settings") if isinstance(body.get("settings"), dict) else None
    if settings_in:
        store.save_settings(settings_in)
    records_in = body.get("records") if isinstance(body.get("records"), list) else None
    added = skipped = 0
    if records_in is not None:
        added, skipped = _import_records(records_in)
    return {"ok": True, "settings_applied": bool(settings_in),
            "records_imported": added, "records_skipped": skipped}


