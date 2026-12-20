# -*- coding: utf-8 -*-
"""FastAPI 入口：所有 /api/* 接口 + 前端静态资源托管。

接口字段、错误结构与 v1.1.9 前端逐项对齐：
- 成功响应为业务 JSON 对象（不统一包 ok）；业务错误抛 ApiError → {"error": "..."} + 状态码
- 未知 /api/* 路径 → 404 {"error": "未知接口"}；其余路径回退到 index.html（hash 路由）
"""
from __future__ import annotations

import asyncio
import csv
import io
import json
import os
import time
import uuid
from datetime import datetime
from pathlib import Path
from urllib.parse import quote, urlencode
from urllib.parse import urlsplit

from fastapi import FastAPI, File, Form, Request, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from app import store
from app.contract import ApiError
from app.paths import APP_NAME, APP_VERSION, data_dir, static_dir
from app.services import audit, http_client, kb, update
from app.services.modbus import manager as modbus
from app.services.s7 import manager as s7
from app.services.scenario import manager as scenario
from app.services.serial_service import manager as serial
from app.services.ssh import manager as ssh

app = FastAPI(title=APP_NAME, version=APP_VERSION, docs_url="/api/docs", openapi_url="/api/openapi.json")
WS_DROPPED = 0


# ---------------- 异常处理 ----------------
@app.exception_handler(ApiError)
async def _api_error_handler(_request: Request, exc: ApiError):
    return JSONResponse(content={"error": exc.message}, status_code=exc.status)


@app.exception_handler(RequestValidationError)
async def _validation_handler(_request: Request, exc: RequestValidationError):
    return JSONResponse(content={"error": "请求参数不正确"}, status_code=400)


@app.exception_handler(StarletteHTTPException)
async def _http_error_handler(request: Request, exc: StarletteHTTPException):
    if exc.status_code == 404 or request.url.path.startswith("/api/"):
        if request.url.path.startswith("/api/"):
            return JSONResponse(content={"error": "未知接口"}, status_code=exc.status_code)
    if exc.status_code == 404:
        return _serve_index() or JSONResponse(content={"error": "未知接口"}, status_code=404)
    return JSONResponse(content={"error": str(exc.detail)}, status_code=exc.status_code)


async def _body(request: Request) -> dict:
    try:
        data = await request.json()
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def _now_text() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


# ---------------- 基础 ----------------
@app.get("/api/health")
def health():
    try:
        ssh_n = len([s for s in (ssh.sessions().get("sessions") or []) if s.get("connected")])
    except Exception:
        ssh_n = 0
    try:
        mb = bool(modbus.status().get("connected"))
    except Exception:
        mb = False
    try:
        s7c = bool(s7.status().get("connected"))
    except Exception:
        s7c = False
    try:
        sc = bool(serial.status().get("connected"))
    except Exception:
        sc = False
    return {"ok": True, "version": APP_VERSION, "ssh_sessions": ssh_n, "modbus": mb, "s7": s7c,
            "serial": sc, "ws_dropped": WS_DROPPED}


@app.get("/api/settings")
def get_settings():
    return store.settings()


@app.post("/api/settings")
async def save_settings(request: Request):
    body = await _body(request)
    patch = body.get("settings") if isinstance(body.get("settings"), dict) else body
    store.save_settings(patch if isinstance(patch, dict) else {})
    return {"ok": True}


# ---------------- SSH ----------------
@app.post("/api/ssh/connect")
async def ssh_connect(request: Request):
    return await asyncio.to_thread(ssh.connect, await _body(request))


@app.post("/api/ssh/connect-cancel")
async def ssh_connect_cancel(request: Request):
    return ssh.cancel_connect((await _body(request)).get("connect_id", ""))


@app.post("/api/ssh/reconnect")
async def ssh_reconnect(request: Request):
    return await asyncio.to_thread(ssh.reconnect, (await _body(request)).get("session_id", ""))


@app.get("/api/ssh/sessions")
def ssh_sessions():
    return ssh.sessions()


@app.post("/api/ssh/activate")
async def ssh_activate(request: Request):
    return ssh.activate((await _body(request)).get("session_id", ""))


@app.post("/api/ssh/disconnect")
async def ssh_disconnect(request: Request):
    return await asyncio.to_thread(ssh.disconnect, (await _body(request)).get("session_id", ""))


@app.post("/api/ssh/exec")
async def ssh_exec(request: Request):
    b = await _body(request)
    return await asyncio.to_thread(ssh.exec, b.get("session_id", ""), b.get("cmd", ""), b.get("timeout", 15))


@app.post("/api/ssh/encoding")
async def ssh_encoding(request: Request):
    b = await _body(request)
    return ssh.set_encoding(b.get("session_id", ""), b.get("encoding", "utf-8"))


@app.websocket("/api/ssh/terminal")
async def ssh_terminal(ws: WebSocket, session_id: str = ""):
    """终端 WS：服务端发二进制帧（远端原始字节），文本 JSON 仅作控制消息。"""
    global WS_DROPPED
    sess = ssh.shell_channel(session_id)
    if sess is None:
        await ws.close(code=4404)
        return
    await ws.accept()
    try:
        cols = int(ws.query_params.get("cols") or 80)
        rows = int(ws.query_params.get("rows") or 24)
    except ValueError:
        cols, rows = 80, 24
    chan = sess.chan
    if chan is None or getattr(chan, "closed", False):
        try:
            sess, chan = await asyncio.to_thread(ssh.open_shell, session_id, cols, rows)
        except ApiError as e:
            try:
                await ws.send_text(json.dumps({"type": "error", "message": e.message}, ensure_ascii=False))
            except Exception:
                WS_DROPPED += 1
            try:
                await ws.close()
            except Exception:
                pass
            return
        except Exception as e:  # noqa: BLE001
            try:
                await ws.send_text(json.dumps({"type": "error", "message": str(e)}, ensure_ascii=False))
            except Exception:
                WS_DROPPED += 1
            try:
                await ws.close()
            except Exception:
                pass
            return
    stop = asyncio.Event()

    async def pump():
        global WS_DROPPED
        reason = "remote_closed"
        try:
            while not stop.is_set():
                if chan is None or getattr(chan, "closed", False):
                    break
                got = False
                while chan.recv_ready():
                    raw = await asyncio.to_thread(chan.recv, 65536)
                    if not raw:
                        break
                    got = True
                    await ws.send_bytes(raw)
                if getattr(chan, "recv_stderr_ready", lambda: False)():
                    raw = await asyncio.to_thread(chan.recv_stderr, 65536)
                    if raw:
                        got = True
                        await ws.send_bytes(raw)
                if getattr(chan, "exit_status_ready", lambda: False)() and not got and not chan.recv_ready():
                    break
                await asyncio.sleep(0.01 if got else 0.02)
        except asyncio.CancelledError:
            raise
        except Exception:
            reason = "transport_dead"
            WS_DROPPED += 1
        finally:
            # 远端关闭后清理通道引用，下次打开终端会重新开 shell
            if getattr(chan, "closed", False):
                with sess.io_lock:
                    if sess.chan is chan:
                        sess.chan = None
            if not stop.is_set():
                try:
                    await ws.send_text(json.dumps({"type": "closed", "reason": reason}, ensure_ascii=False))
                except Exception:
                    WS_DROPPED += 1
            stop.set()

    pump_task = asyncio.create_task(pump())
    try:
        while not stop.is_set():
            msg = await ws.receive()
            if msg.get("type") == "websocket.disconnect":
                break
            text = msg.get("text")
            if text is None and msg.get("bytes") is not None:
                text = msg["bytes"].decode("utf-8", errors="replace")
            if text is None:
                continue
            if text.startswith("{"):
                try:
                    data = json.loads(text)
                except Exception:
                    data = None
                if isinstance(data, dict):
                    typ = data.get("type")
                    if typ == "resize":
                        try:
                            ch = sess.chan or chan
                            ch.resize_pty(width=int(data.get("cols") or 80), height=int(data.get("rows") or 24))
                        except Exception:
                            pass
                        continue
                    if typ == "input":
                        text = str(data.get("data") or "")
            enc = sess.encoding or "utf-8"
            try:
                (sess.chan or chan).send(text.encode(enc, errors="replace"))
            except Exception:
                pass
    except WebSocketDisconnect:
        pass
    except Exception:
        pass
    finally:
        stop.set()
        pump_task.cancel()
        try:
            await ws.close()
        except Exception:
            pass


# ---------------- SFTP ----------------
@app.post("/api/sftp/list")
async def sftp_list(request: Request):
    b = await _body(request)
    return await asyncio.to_thread(ssh.sftp_list, b.get("session_id", ""), b.get("path", "/"))


@app.post("/api/sftp/mkdir")
async def sftp_mkdir(request: Request):
    b = await _body(request)
    return await asyncio.to_thread(ssh.sftp_mkdir, b.get("session_id", ""), b.get("path", ""))


@app.post("/api/sftp/rename")
async def sftp_rename(request: Request):
    b = await _body(request)
    return await asyncio.to_thread(ssh.sftp_rename, b.get("session_id", ""), b.get("src", ""), b.get("dst", ""))


@app.post("/api/sftp/chmod")
async def sftp_chmod(request: Request):
    b = await _body(request)
    return await asyncio.to_thread(ssh.sftp_chmod, b.get("session_id", ""), b.get("path", ""), b.get("mode", "644"))


@app.post("/api/sftp/delete")
async def sftp_delete(request: Request):
    b = await _body(request)
    return await asyncio.to_thread(ssh.sftp_delete, b.get("session_id", ""), b.get("path", ""), bool(b.get("is_dir")))


@app.get("/api/sftp/read-text")
def sftp_read_text(session_id: str = "", path: str = "", encoding: str | None = None):
    return ssh.sftp_read_text(session_id, path, encoding)


@app.post("/api/sftp/write-text")
async def sftp_write_text(request: Request):
    b = await _body(request)
    return await asyncio.to_thread(ssh.sftp_write_text, b.get("session_id", ""), b.get("path", ""),
                                   b.get("text", ""), b.get("encoding"), b.get("expected_sha256"))


@app.get("/api/sftp/download")
def sftp_download(session_id: str = "", path: str = ""):
    sess, size, gen, name = ssh.sftp_download_iter(session_id, path)
    headers = {
        "Content-Disposition": f"attachment; filename*=UTF-8''{quote(name)}",
        "Cache-Control": "no-store",
        "X-Remote-Size": str(size),
        "Access-Control-Expose-Headers": "X-Remote-Size, Content-Disposition",
    }
    return StreamingResponse(gen, media_type="application/octet-stream", headers=headers)


@app.post("/api/sftp/upload")
async def sftp_upload(session_id: str = Form(""), remote: str = Form("."),
                      upload_id: str | None = Form(None), files: list[UploadFile] = File(default=[])):
    packed: list[tuple[str, bytes]] = []
    for f in files:
        packed.append((f.filename or "upload.bin", await f.read()))
    return await asyncio.to_thread(ssh.sftp_upload, session_id, remote, packed, upload_id)


@app.post("/api/sftp/upload-cancel")
async def sftp_upload_cancel(request: Request):
    return ssh.upload_cancel((await _body(request)).get("upload_id", ""))


@app.get("/api/sftp/upload-progress")
def sftp_upload_progress(upload_id: str = ""):
    return ssh.upload_progress(upload_id)


@app.post("/api/sftp/zip")
async def sftp_zip(request: Request):
    b = await _body(request)
    data, count = await asyncio.to_thread(ssh.sftp_zip, b.get("session_id", ""),
                                          b.get("paths", []), b.get("archive_name", "download"))
    name = str(b.get("archive_name") or "download")
    if not name.lower().endswith(".zip"):
        name += ".zip"
    headers = {
        "Content-Disposition": f"attachment; filename*=UTF-8''{quote(name)}",
        "Cache-Control": "no-store",
        "X-Zip-Files": str(count),
    }
    return Response(content=data, media_type="application/zip", headers=headers)


# ---------------- Modbus ----------------
@app.post("/api/modbus/connect")
async def modbus_connect(request: Request):
    return await asyncio.to_thread(modbus.connect, await _body(request))


@app.post("/api/modbus/disconnect")
def modbus_disconnect():
    return modbus.disconnect()


@app.get("/api/modbus/status")
def modbus_status():
    return modbus.status()


@app.post("/api/modbus/read")
async def modbus_read(request: Request):
    b = await _body(request)
    return await asyncio.to_thread(modbus.read, b.get("kind", ""), b.get("addr"), b.get("count", 1),
                                   b.get("unit_id", b.get("unit", 1)))


@app.post("/api/modbus/write")
async def modbus_write(request: Request):
    b = await _body(request)
    return await asyncio.to_thread(modbus.write, b.get("kind", ""), b.get("addr"), b.get("value"),
                                   b.get("unit_id", b.get("unit", 1)))


@app.get("/api/modbus/points")
def modbus_points():
    return modbus.points()


@app.post("/api/modbus/points")
async def modbus_points_save(request: Request):
    return modbus.save_points(await _body(request))


# ---------------- S7 ----------------
@app.post("/api/s7/connect")
async def s7_connect(request: Request):
    return await asyncio.to_thread(s7.connect, await _body(request))


@app.post("/api/s7/disconnect")
def s7_disconnect():
    return s7.disconnect()


@app.get("/api/s7/status")
def s7_status():
    return s7.status()


@app.post("/api/s7/read")
async def s7_read(request: Request):
    b = await _body(request)
    return await asyncio.to_thread(s7.read, b.get("address", ""), b.get("count", 1),
                                   b.get("value_type", b.get("type", "AUTO")))


@app.post("/api/s7/write")
async def s7_write(request: Request):
    b = await _body(request)
    return await asyncio.to_thread(s7.write, b.get("address", ""), b.get("value"),
                                   b.get("value_type", b.get("type", "AUTO")), b.get("count", 1))


@app.post("/api/s7/read-many")
async def s7_read_many(request: Request):
    return await asyncio.to_thread(s7.read_many, (await _body(request)).get("items"))


@app.post("/api/s7/read-bytes")
async def s7_read_bytes(request: Request):
    b = await _body(request)
    return await asyncio.to_thread(s7.read_bytes, b.get("address", ""), b.get("length", 32))


@app.get("/api/s7/points")
def s7_points():
    return s7.points()


@app.post("/api/s7/points")
async def s7_points_save(request: Request):
    return s7.save_points(await _body(request))


# ---------------- 串口 ----------------
@app.get("/api/serial/ports")
def serial_ports():
    return serial.ports()


@app.post("/api/serial/connect")
async def serial_connect(request: Request):
    return await asyncio.to_thread(serial.connect, await _body(request))


@app.post("/api/serial/disconnect")
def serial_disconnect():
    return serial.disconnect()


@app.get("/api/serial/status")
def serial_status():
    return serial.status()


@app.post("/api/serial/send")
async def serial_send(request: Request):
    return await asyncio.to_thread(serial.send, await _body(request))


@app.post("/api/serial/encoding")
async def serial_encoding(request: Request):
    return serial.set_encoding(await _body(request))


@app.websocket("/api/serial/stream")
async def serial_stream(ws: WebSocket):
    global WS_DROPPED
    await ws.accept()
    q = serial.subscribe()

    async def _sender():
        global WS_DROPPED
        while True:
            try:
                item = await asyncio.to_thread(q.get, True, 0.5)
            except Exception:
                continue
            try:
                if isinstance(item, (bytes, bytearray)):
                    await ws.send_bytes(bytes(item))
                else:
                    await ws.send_text(json.dumps(item, ensure_ascii=False))
            except Exception:
                WS_DROPPED += 1
                return

    async def _receiver():
        while True:
            msg = await ws.receive()
            if msg.get("type") == "websocket.disconnect":
                return

    send_task = asyncio.create_task(_sender())
    recv_task = asyncio.create_task(_receiver())
    try:
        await asyncio.wait({send_task, recv_task}, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for t in (send_task, recv_task):
            if not t.done():
                t.cancel()
        serial.unsubscribe(q)
        try:
            await ws.close()
        except Exception:
            pass


# ---------------- 场景编排 ----------------
@app.get("/api/scenario/types")
def scenario_types():
    return scenario.types()


@app.get("/api/scenario/list")
def scenario_list():
    return scenario.list_scenarios()


@app.post("/api/scenario/save")
async def scenario_save(request: Request):
    return scenario.save_scenario(await _body(request))


@app.post("/api/scenario/run")
async def scenario_run(request: Request):
    return scenario.run(await _body(request))


@app.post("/api/scenario/stop")
def scenario_stop():
    return scenario.stop()


@app.get("/api/scenario/status")
def scenario_status():
    return scenario.status()


@app.get("/api/scenario/runs")
def scenario_runs_list(limit: int = 30):
    return scenario.runs(limit)


@app.get("/api/scenario/runs/{rid}/report")
def scenario_runs_report(rid: str):
    return scenario.report(rid)


@app.get("/api/scenario/runs/{rid}")
def scenario_runs_detail(rid: str):
    return scenario.run_detail(rid)


@app.get("/api/scenario/{sid}")
def scenario_get(sid: str):
    return scenario.get_scenario(sid)


@app.delete("/api/scenario/{sid}")
def scenario_delete(sid: str):
    return scenario.delete_scenario(sid)


# ---------------- 诊断知识库 ----------------
@app.get("/api/kb/list")
def kb_list(q: str = "", protocol: str = "", limit: int = 200):
    return kb.list_entries(q, protocol, limit)


@app.get("/api/kb/match")
def kb_match(protocol: str = "", text: str = "", q: str = "", limit: int = 3):
    return kb.match_payload(protocol, text or q, limit)


@app.post("/api/kb/save")
async def kb_save(request: Request):
    return kb.save_entry(await _body(request))


@app.get("/api/kb/{kid}")
def kb_get(kid: str):
    return kb.get_entry(kid)


@app.delete("/api/kb/{kid}")
def kb_delete(kid: str):
    return kb.remove_entry(kid)


# ---------------- HTTP 调试 ----------------
@app.post("/api/http/send")
async def http_send(request: Request):
    res = await asyncio.to_thread(http_client.request, await _body(request))
    return JSONResponse(content=res, status_code=200)


@app.get("/api/http/templates")
def http_templates():
    return http_client.get_templates()


@app.get("/api/http/history")
def http_history(limit: int = 30):
    return http_client.history(limit)


@app.delete("/api/http/history")
def http_history_clear():
    return http_client.clear_history()


@app.get("/api/http/history/{hid}")
def http_history_detail(hid: str):
    return http_client.history_detail(hid)


@app.get("/api/http/settings")
def http_settings_get():
    return http_client.get_settings()


@app.post("/api/http/settings")
async def http_settings_save(request: Request):
    return http_client.save_settings(await _body(request))


# ---------------- 在线更新 ----------------
@app.get("/api/update/status")
def update_status():
    return update.status()


@app.post("/api/update/check")
def update_check():
    return update.check()


@app.post("/api/update/download")
def update_download():
    return update.download()


@app.post("/api/update/install")
def update_install():
    return update.install()


# ---------------- 审计 ----------------
@app.get("/api/audit/logs")
def audit_logs(limit: int = 300, proto: str = "", host: str = "", only_failed: bool = False,
               minutes: int = 0, keyword: str = ""):
    return audit.logs_payload(limit, proto, host, only_failed, minutes, keyword)


@app.get("/api/audit/stats")
def audit_stats():
    return audit.stats()


@app.post("/api/audit/readonly")
async def audit_readonly(request: Request):
    flag = bool((await _body(request)).get("readonly"))
    audit.set_readonly(flag)
    return {"ok": True, "readonly": flag}


@app.get("/api/audit/export")
def audit_export(host: str | None = None):
    rows = audit.export_rows(host)
    buf = io.StringIO()
    w = csv.writer(buf)
    for row in rows:
        w.writerow([("'" + c if c and c[0] in "=+@\t\r" else c) for c in row])
    data = ("\ufeff" + buf.getvalue()).encode("utf-8")
    fname = f"audit-{time.strftime('%Y%m%d-%H%M')}.csv"
    return Response(content=data, media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(fname)}"})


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
    password = (old or {}).get("password") or ""
    key_passphrase = (old or {}).get("key_passphrase") or ""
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
        "label": label, "key_path": key_path, "password": password, "key_passphrase": key_passphrase,
    }


@app.get("/api/records")
def records_list():
    return {"records": [_record_public(r) for r in store.records()]}


@app.post("/api/records")
async def records_save(request: Request):
    body = await _body(request)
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


@app.delete("/api/records/{rid}")
def records_delete(rid: str):
    rows = store.records()
    left = [r for r in rows if r.get("id") != rid]
    if len(left) == len(rows):
        return {"ok": False}
    store.save_records(left)
    return {"ok": True}


@app.post("/api/records/clear")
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
            "password": str(r.get("password") or ""), "key_passphrase": str(r.get("key_passphrase") or ""),
        })
        added += 1
    store.save_records(rows)
    return added, skipped


@app.post("/api/records/{rid}/connect")
async def records_connect(rid: str, request: Request, connect_id: str | None = None):
    rows = store.records()
    rec = next((r for r in rows if r.get("id") == rid), None)
    if rec is None:
        raise ApiError("'连接记录不存在'")
    body = await _body(request)
    password = body.get("password") or rec.get("password") or ""
    key_path = body.get("key_path") if body.get("key_path") not in (None, "") else rec.get("key_path")
    key_passphrase = body.get("key_passphrase") or rec.get("key_passphrase") or ""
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
        "exported_at": _now_text(),
        "records": [_record_public(r) for r in store.records()],
    }


@app.get("/api/records/export")
def records_export():
    return _export_records_payload()


@app.post("/api/records/import")
async def records_import(request: Request):
    body = await _body(request)
    incoming = body.get("records") if isinstance(body, dict) else body
    if not isinstance(incoming, list):
        raise ApiError("导入内容缺少 records 列表")
    added, skipped = _import_records(incoming)
    return {"imported": added, "skipped": skipped, "total": len(incoming)}


# ---------------- 备份 ----------------
@app.get("/api/backup/export")
def backup_export():
    return {
        "app": "调试工具",
        "version": APP_VERSION,
        "exported_at": _now_text(),
        "settings": store.settings(),
        "records": [_record_public(r) for r in store.records()],
    }


@app.post("/api/backup/import")
async def backup_import(request: Request):
    body = await _body(request)
    settings_in = body.get("settings") if isinstance(body.get("settings"), dict) else None
    if settings_in:
        store.save_settings(settings_in)
    records_in = body.get("records") if isinstance(body.get("records"), list) else None
    added = skipped = 0
    if records_in is not None:
        added, skipped = _import_records(records_in)
    return {"ok": True, "settings_applied": bool(settings_in),
            "records_imported": added, "records_skipped": skipped}


# ---------------- 日志 ----------------
@app.post("/api/logs/open")
def logs_open():
    path = data_dir() / "ultimatetool_web.log"
    try:
        if not path.exists() or path.stat().st_size == 0:
            path.write_text(f"{_now_text()} UltimateToolWeb v{APP_VERSION} 运行日志已创建\n", encoding="utf-8")
    except Exception:
        pass
    try:
        if os.name == "nt" and not os.environ.get("UTW_NO_OPEN_LOG"):
            os.startfile(str(path))  # type: ignore[attr-defined]
        elif os.name != "nt":
            import subprocess

            subprocess.Popen(["xdg-open", str(path)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception:
        pass
    return {"ok": True, "path": str(path)}


# ---------------- 静态资源 ----------------
_STATIC = static_dir()


def _serve_index():
    f = _STATIC / "index.html"
    if f.is_file():
        return Response(content=f.read_bytes(), media_type="text/html; charset=utf-8")
    return None


if _STATIC.is_dir():
    if (_STATIC / "assets").is_dir():
        app.mount("/assets", StaticFiles(directory=str(_STATIC / "assets")), name="assets")


@app.get("/")
def index():
    resp = _serve_index()
    if resp is not None:
        return resp
    return JSONResponse({"error": "前端尚未构建"}, status_code=503)


@app.get("/{full_path:path}")
def spa_fallback(full_path: str):
    if full_path.startswith("api/") or full_path == "api":
        return JSONResponse({"error": "未知接口"}, status_code=404)
    resp = _serve_index()
    if resp is not None:
        return resp
    return JSONResponse({"error": "未知接口"}, status_code=404)
