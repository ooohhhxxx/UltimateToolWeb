# -*- coding: utf-8 -*-
from __future__ import annotations

import asyncio
import copy
import csv
import io
import json
import logging
import os
import sqlite3
import time
import uuid
from datetime import datetime
from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse

from app import db as dbmod
from app import secret, store
from app.contract import ApiError
from app.paths import APP_VERSION, data_dir
from app.routers.common import now_text, read_body
from app.services.ssh import manager as ssh

router = APIRouter()
log = logging.getLogger("utw.backup")
BACKUP_KEEP = 5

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
        raise ApiError("连接记录不存在")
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
def _prune_backups(out_dir: Path, keep: int = BACKUP_KEEP) -> None:
    try:
        files = sorted(out_dir.glob("UltimateToolWeb-backup-*.sqlite3"),
                       key=lambda p: p.stat().st_mtime, reverse=True)
        for old in files[keep:]:
            try:
                old.unlink()
            except OSError:
                pass
    except OSError:
        pass


def _create_db_snapshot() -> Path:
    """用 SQLite 在线备份 API 生成一致性快照（WAL 中已提交的数据也会包含，不阻塞正常读写）。"""
    src_path = dbmod.database().path
    out_dir = data_dir() / "backups"
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    final = out_dir / f"UltimateToolWeb-backup-{stamp}.sqlite3"
    if final.exists():
        final = out_dir / f"UltimateToolWeb-backup-{stamp}-{uuid.uuid4().hex[:4]}.sqlite3"
    tmp = out_dir / f".snapshot-{uuid.uuid4().hex}.tmp"
    src = sqlite3.connect(str(src_path), timeout=10.0)
    try:
        src.execute("PRAGMA busy_timeout=5000")
        dst = sqlite3.connect(str(tmp))
        try:
            src.backup(dst)
        finally:
            dst.close()
    except Exception:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass
        raise
    finally:
        src.close()
    os.replace(tmp, final)
    _prune_backups(out_dir)
    return final


@router.get("/api/backup/export")
def backup_export():
    """完整 JSON 备份：设置 + 连接记录（不含明文密码）+ HTTP 表单 + 知识库/场景/历史/运行记录/审计日志。"""
    return {
        "app": "调试工具",
        "version": APP_VERSION,
        "exported_at": now_text(),
        "settings": store.settings(),
        "records": [_record_public(r) for r in store.records()],
        "http_form": store.http_form(),
        "kb_custom": store.kb_custom(),
        "scenarios": store.scenarios(),
        "http_history": store.http_history_rows(),
        "scenario_runs": store.scenario_runs(),
        "audit_logs": store.audit_logs(),
    }


@router.post("/api/backup/import")
async def backup_import(request: Request):
    body = await read_body(request)
    settings_in = body.get("settings") if isinstance(body.get("settings"), dict) else None
    records_in = body.get("records") if isinstance(body.get("records"), list) else None
    added = skipped = 0
    restored: dict = {}
    try:
        # 整次导入放进一个外层事务：任一环节失败全部回滚（v1.1.18）
        with dbmod.database().transaction():
            if settings_in:
                store.save_settings(settings_in)
            if records_in is not None:
                added, skipped = _import_records(records_in)
            if isinstance(body.get("http_form"), dict):
                store.set_http_form(body["http_form"])
                restored["http_form"] = len(store.http_form())
            if isinstance(body.get("kb_custom"), list):
                restored["kb_custom"] = len(store.save_kb_custom(body["kb_custom"]))
            if isinstance(body.get("scenarios"), list):
                restored["scenarios"] = len(store.save_scenarios(body["scenarios"]))
            if isinstance(body.get("http_history"), list):
                restored["http_history"] = len(store.save_http_history(body["http_history"]))
            if isinstance(body.get("scenario_runs"), list):
                restored["scenario_runs"] = len(store.save_scenario_runs(body["scenario_runs"]) or [])
            if isinstance(body.get("audit_logs"), list):
                restored["audit_logs"] = len(store.save_audit_logs(body["audit_logs"]) or [])
    except Exception as e:  # noqa: BLE001
        log.warning("备份导入失败，已回滚：%s", e)
        raise ApiError(f"导入失败：{e}") from None
    res: dict = {"ok": True, "settings_applied": bool(settings_in),
                 "records_imported": added, "records_skipped": skipped}
    if restored:
        res["restored"] = restored
    return res


@router.get("/api/backup/database")
def backup_database():
    """下载整库 SQLite 快照（含 DPAPI 密文密码，换机/换 Windows 用户后需重新录入密码）。"""
    try:
        path = _create_db_snapshot()
    except Exception as e:  # noqa: BLE001
        log.warning("生成数据库快照失败：%s", e)
        raise ApiError(f"生成备份失败：{e}") from None
    size = path.stat().st_size
    log.info("数据库快照已生成：%s（%d 字节）", path, size)
    return FileResponse(str(path), media_type="application/vnd.sqlite3", filename=path.name,
                        headers={"X-Backup-Size": str(size)})


