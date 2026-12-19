# -*- coding: utf-8 -*-
"""FastAPI 入口：所有 /api/* 接口 + 前端静态资源托管。"""
from __future__ import annotations

import asyncio
import csv
import io
import json
import time
import uuid
from pathlib import Path
from urllib.parse import quote

from fastapi import FastAPI, File, Form, Request, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

from app import store
from app.contract import fail, ok, respond
from app.paths import APP_NAME, APP_VERSION, static_dir
from app.services import audit, http_client, kb, update
from app.services.modbus import manager as modbus
from app.services.s7 import manager as s7
from app.services.scenario import manager as scenario
from app.services.serial_service import manager as serial
from app.services.ssh import guess_mime, manager as ssh

app = FastAPI(title=APP_NAME, version=APP_VERSION, docs_url="/api/docs", openapi_url="/api/openapi.json")


# ---------------- 基础 ----------------
@app.get("/api/health")
def health():
    try:
        ssh_n = len([s for s in (ssh.sessions().get("sessions") or []) if s.get("connected")])
    except Exception:
        ssh_n = 0
    return ok(name=APP_NAME, version=APP_VERSION, time=int(time.time()), ssh_sessions=ssh_n)


@app.get("/api/settings")
def get_settings():
    # v1.1.9 前端直接读顶层字段（encoding / reconnect / modbusForm ...）
    return ok(**store.settings())


@app.post("/api/settings")
async def save_settings(request: Request):
    body = await request.json()
    patch = body.get("settings") if isinstance(body, dict) and "settings" in body else body
    if not isinstance(patch, dict):
        return respond(fail("参数格式不正确"))
    return respond(ok(**store.save_settings(patch)))


# ---------------- SSH ----------------
@app.post("/api/ssh/connect")
async def ssh_connect(request: Request):
    body = await request.json()
    return respond(await asyncio.to_thread(ssh.connect, body or {}))


@app.post("/api/ssh/connect-cancel")
async def ssh_connect_cancel(request: Request):
    body = await request.json()
    return respond(ssh.cancel_connect((body or {}).get("connect_id", "")))


@app.post("/api/ssh/reconnect")
async def ssh_reconnect(request: Request):
    body = await request.json()
    return respond(await asyncio.to_thread(ssh.reconnect, (body or {}).get("session_id", "")))


@app.get("/api/ssh/sessions")
def ssh_sessions():
    return respond(ssh.sessions())


@app.post("/api/ssh/activate")
async def ssh_activate(request: Request):
    body = await request.json()
    return respond(ssh.activate((body or {}).get("session_id", "")))


@app.post("/api/ssh/disconnect")
async def ssh_disconnect(request: Request):
    body = await request.json()
    return respond(await asyncio.to_thread(ssh.disconnect, (body or {}).get("session_id", "")))


@app.post("/api/ssh/exec")
async def ssh_exec(request: Request):
    body = await request.json() or {}
    return respond(await asyncio.to_thread(ssh.exec, body.get("session_id", ""), body.get("cmd", ""),
                                            body.get("timeout", 15)))


@app.post("/api/ssh/encoding")
async def ssh_encoding(request: Request):
    body = await request.json() or {}
    return respond(ssh.set_encoding(body.get("session_id", ""), body.get("encoding", "utf-8")))


@app.websocket("/api/ssh/terminal")
async def ssh_terminal(ws: WebSocket, session_id: str = ""):
    sess = ssh.shell_channel(session_id)
    if sess is None:
        await ws.close(code=4404)
        return
    await ws.accept()
    if sess.chan is None or getattr(sess.chan, "closed", False):
        r = ssh.open_shell(session_id, ws.query_params.get("cols", 80), ws.query_params.get("rows", 24))
        if not r.get("ok"):
            await ws.send_text(json.dumps({"type": "error", "data": r.get("error", "")}, ensure_ascii=False))
            await ws.close()
            return
    chan = sess.chan
    stop = asyncio.Event()

    async def pump():
        while not stop.is_set():
            try:
                if chan is None or getattr(chan, "closed", False):
                    break
                got = False
                while chan.recv_ready():
                    raw = chan.recv(65536)
                    if not raw:
                        break
                    got = True
                    await ws.send_text(json.dumps(
                        {"type": "output", "data": ssh.decode_chunk(sess, raw)}, ensure_ascii=False))
                while chan.recv_stderr_ready():
                    raw = chan.recv_stderr(65536)
                    if raw:
                        await ws.send_text(json.dumps(
                            {"type": "output", "data": ssh.decode_chunk(sess, raw)}, ensure_ascii=False))
                if getattr(chan, "exit_status_ready", lambda: False)() and not got:
                    break
                await asyncio.sleep(0.01 if got else 0.03)
            except Exception:
                break
        try:
            await ws.send_text(json.dumps({"type": "exit"}))
        except Exception:
            pass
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
            try:
                data = json.loads(text)
            except Exception:
                data = {"type": "input", "data": text}
            typ = data.get("type")
            if typ == "input":
                payload = str(data.get("data", ""))
                if payload and chan is not None and not getattr(chan, "closed", False):
                    try:
                        chan.send(payload.encode(sess.encoding, errors="replace"))
                    except Exception:
                        pass
            elif typ == "resize":
                try:
                    chan.resize_pty(width=int(data.get("cols", 80)), height=int(data.get("rows", 24)))
                except Exception:
                    pass
    except WebSocketDisconnect:
        pass
    except Exception:
        pass
    finally:
        stop.set()
        pump_task.cancel()


# ---------------- SFTP ----------------
@app.post("/api/sftp/list")
async def sftp_list(request: Request):
    body = await request.json() or {}
    return respond(await asyncio.to_thread(ssh.sftp_list, body.get("session_id", ""), body.get("path", "/")))


@app.post("/api/sftp/mkdir")
async def sftp_mkdir(request: Request):
    body = await request.json() or {}
    return respond(await asyncio.to_thread(ssh.sftp_mkdir, body.get("session_id", ""), body.get("path", "")))


@app.post("/api/sftp/rename")
async def sftp_rename(request: Request):
    body = await request.json() or {}
    return respond(await asyncio.to_thread(ssh.sftp_rename, body.get("session_id", ""),
                                            body.get("src", ""), body.get("dst", "")))


@app.post("/api/sftp/chmod")
async def sftp_chmod(request: Request):
    body = await request.json() or {}
    return respond(await asyncio.to_thread(ssh.sftp_chmod, body.get("session_id", ""),
                                            body.get("path", ""), body.get("mode", "644")))


@app.post("/api/sftp/delete")
async def sftp_delete(request: Request):
    body = await request.json() or {}
    return respond(await asyncio.to_thread(ssh.sftp_delete, body.get("session_id", ""),
                                            body.get("path", ""), bool(body.get("is_dir"))))


@app.get("/api/sftp/read-text")
def sftp_read_text(session_id: str = "", path: str = "", encoding: str | None = None):
    return respond(ssh.sftp_read_text(session_id, path, encoding))


@app.post("/api/sftp/write-text")
async def sftp_write_text(request: Request):
    body = await request.json() or {}
    return respond(await asyncio.to_thread(ssh.sftp_write_text, body.get("session_id", ""),
                                           body.get("path", ""), body.get("text", ""),
                                           body.get("encoding"), body.get("expected_sha256")))


@app.get("/api/sftp/download")
def sftp_download(session_id: str = "", path: str = ""):
    got, err = ssh.sftp_download_iter(session_id, path)
    if err:
        return respond(err)
    sess, size, gen, name = got
    headers = {
        "Content-Disposition": f"attachment; filename*=UTF-8''{quote(name)}",
        "X-Remote-Size": str(size),
        "Access-Control-Expose-Headers": "X-Remote-Size, Content-Disposition",
    }
    return StreamingResponse(gen, media_type=guess_mime(name), headers=headers)


@app.post("/api/sftp/upload")
async def sftp_upload(session_id: str = Form(""), remote: str = Form("."),
                      upload_id: str | None = Form(None), files: list[UploadFile] = File(default=[])):
    packed: list[tuple[str, bytes]] = []
    for f in files:
        packed.append((f.filename or "upload.bin", await f.read()))
    return respond(await asyncio.to_thread(ssh.sftp_upload, session_id, remote, packed, upload_id))


@app.post("/api/sftp/upload-cancel")
async def sftp_upload_cancel(request: Request):
    body = await request.json() or {}
    return respond(ssh.upload_cancel(body.get("upload_id", "")))


@app.get("/api/sftp/upload-progress")
def sftp_upload_progress(upload_id: str = ""):
    return respond(ssh.upload_progress(upload_id))


@app.post("/api/sftp/zip")
async def sftp_zip(request: Request):
    body = await request.json() or {}
    data, err = await asyncio.to_thread(ssh.sftp_zip, body.get("session_id", ""),
                                        body.get("paths", []), body.get("archive_name", "download"))
    if err:
        return respond(err)
    name = str(body.get("archive_name") or "download")
    if not name.lower().endswith(".zip"):
        name += ".zip"
    return Response(content=data, media_type="application/zip",
                    headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(name)}"})


# ---------------- Modbus ----------------
async def _body(request: Request) -> dict:
    try:
        body = await request.json()
    except Exception:
        return {}
    return body if isinstance(body, dict) else {}


@app.post("/api/modbus/connect")
async def modbus_connect(request: Request):
    return respond(await asyncio.to_thread(modbus.connect, await _body(request)))


@app.post("/api/modbus/disconnect")
def modbus_disconnect():
    return respond(modbus.disconnect())


@app.get("/api/modbus/status")
def modbus_status():
    return respond(modbus.status())


@app.post("/api/modbus/read")
async def modbus_read(request: Request):
    b = await _body(request)
    return respond(await asyncio.to_thread(
        modbus.read, b.get("kind", ""), b.get("addr"), b.get("count", 1), b.get("unit_id", 1)
    ))


@app.post("/api/modbus/write")
async def modbus_write(request: Request):
    b = await _body(request)
    return respond(await asyncio.to_thread(
        modbus.write, b.get("kind", ""), b.get("addr"), b.get("value"), b.get("unit_id", 1)
    ))


@app.get("/api/modbus/points")
def modbus_points():
    return respond(modbus.points())


@app.post("/api/modbus/points")
async def modbus_points_save(request: Request):
    return respond(modbus.save_points(await _body(request)))


# ---------------- S7 ----------------
@app.post("/api/s7/connect")
async def s7_connect(request: Request):
    return respond(await asyncio.to_thread(s7.connect, await _body(request)))


@app.post("/api/s7/disconnect")
def s7_disconnect():
    return respond(s7.disconnect())


@app.get("/api/s7/status")
def s7_status():
    return respond(s7.status())


@app.post("/api/s7/read")
async def s7_read(request: Request):
    b = await _body(request)
    return respond(await asyncio.to_thread(
        s7.read, b.get("address", ""), b.get("count", 1), b.get("value_type", "AUTO")
    ))


@app.post("/api/s7/write")
async def s7_write(request: Request):
    b = await _body(request)
    return respond(await asyncio.to_thread(
        s7.write, b.get("address", ""), b.get("value"), b.get("value_type", "AUTO"), b.get("count", 1)
    ))


@app.post("/api/s7/read-many")
async def s7_read_many(request: Request):
    b = await _body(request)
    return respond(await asyncio.to_thread(s7.read_many, b.get("items")))


@app.post("/api/s7/read-bytes")
async def s7_read_bytes(request: Request):
    b = await _body(request)
    return respond(await asyncio.to_thread(s7.read_bytes, b.get("address", ""), b.get("length", 32)))


@app.get("/api/s7/points")
def s7_points():
    return respond(s7.points())


@app.post("/api/s7/points")
async def s7_points_save(request: Request):
    return respond(s7.save_points(await _body(request)))


# ---------------- 串口 ----------------
@app.get("/api/serial/ports")
def serial_ports():
    return respond(serial.ports())


@app.post("/api/serial/connect")
async def serial_connect(request: Request):
    return respond(await asyncio.to_thread(serial.connect, await _body(request)))


@app.post("/api/serial/disconnect")
def serial_disconnect():
    return respond(serial.disconnect())


@app.get("/api/serial/status")
def serial_status():
    return respond(serial.status())


@app.post("/api/serial/send")
async def serial_send(request: Request):
    return respond(await asyncio.to_thread(serial.send, await _body(request)))


@app.post("/api/serial/encoding")
async def serial_encoding(request: Request):
    return respond(serial.set_encoding(await _body(request)))


@app.websocket("/api/serial/stream")
async def serial_stream(ws: WebSocket):
    await ws.accept()
    q = serial.subscribe()

    async def _sender():
        while True:
            try:
                item = await asyncio.to_thread(q.get, True, 0.5)
            except Exception:
                continue
            if isinstance(item, (bytes, bytearray)):
                await ws.send_bytes(bytes(item))
            else:
                await ws.send_json(item)

    async def _receiver():
        while True:
            msg = await ws.receive()
            if msg.get("type") == "websocket.disconnect":
                return

    send_task = asyncio.create_task(_sender())
    recv_task = asyncio.create_task(_receiver())
    try:
        done, pending = await asyncio.wait({send_task, recv_task}, return_when=asyncio.FIRST_COMPLETED)
        for t in pending:
            t.cancel()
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
    return respond(scenario.types())


@app.get("/api/scenario/list")
def scenario_list():
    return respond(scenario.list_scenarios())


@app.post("/api/scenario/save")
async def scenario_save(request: Request):
    return respond(scenario.save_scenario(await _body(request)))


@app.post("/api/scenario/run")
async def scenario_run(request: Request):
    return respond(scenario.run(await _body(request)))


@app.post("/api/scenario/stop")
def scenario_stop():
    return respond(scenario.stop())


@app.get("/api/scenario/status")
def scenario_status():
    return respond(scenario.status())


@app.get("/api/scenario/runs")
def scenario_runs_list(limit: int = 30):
    return respond(scenario.runs(limit))


@app.get("/api/scenario/runs/{rid}/report")
def scenario_runs_report(rid: str):
    return respond(scenario.report(rid))


@app.get("/api/scenario/runs/{rid}")
def scenario_runs_detail(rid: str):
    return respond(scenario.run_detail(rid))


@app.get("/api/scenario/{sid}")
def scenario_get(sid: str):
    return respond(scenario.get_scenario(sid))


@app.delete("/api/scenario/{sid}")
def scenario_delete(sid: str):
    return respond(scenario.delete_scenario(sid))


# ---------------- 诊断知识库 ----------------
@app.get("/api/kb/list")
def kb_list(q: str = "", protocol: str = "", limit: int = 200):
    return respond(kb.list_entries(q, protocol, limit))


@app.get("/api/kb/match")
def kb_match(protocol: str = "", text: str = "", q: str = "", limit: int = 3):
    items = kb.match(protocol, text or q, limit)
    return ok(matches=items, entries=items)


@app.post("/api/kb/save")
async def kb_save(request: Request):
    return respond(kb.save_entry(await _body(request)))


@app.get("/api/kb/{kid}")
def kb_get(kid: str):
    return respond(kb.get_entry(kid))


@app.delete("/api/kb/{kid}")
def kb_delete(kid: str):
    return respond(kb.remove_entry(kid))


# ---------------- HTTP 调试 ----------------
@app.post("/api/http/send")
async def http_send(request: Request):
    # 网络层失败也是「请求结果」，统一 200 返回；输入校验类错误仍走 400
    res = http_client.request(await _body(request))
    if res.get("validation"):
        res.pop("validation", None)
        return JSONResponse(content=res, status_code=400)
    return JSONResponse(content=res, status_code=200)


@app.get("/api/http/templates")
def http_templates():
    return respond(http_client.get_templates())


@app.get("/api/http/history")
def http_history(limit: int = 30):
    return respond(http_client.history(limit))


@app.delete("/api/http/history")
def http_history_clear():
    return respond(http_client.clear_history())


@app.get("/api/http/history/{hid}")
def http_history_detail(hid: str):
    return respond(http_client.history_detail(hid))


@app.get("/api/http/settings")
def http_settings_get():
    return respond(http_client.get_settings())


@app.post("/api/http/settings")
async def http_settings_save(request: Request):
    return respond(http_client.save_settings(await _body(request)))


# ---------------- 在线更新 ----------------
@app.get("/api/update/status")
def update_status():
    return respond(update.status())


@app.post("/api/update/check")
def update_check():
    return respond(update.check())


@app.post("/api/update/download")
def update_download():
    return respond(update.download())


@app.post("/api/update/install")
def update_install():
    return respond(update.install())


# ---------------- 审计 ----------------
@app.get("/api/audit/logs")
def audit_logs(host: str | None = None, action: str | None = None, limit: int = 200):
    return ok(logs=audit.query(host, action, limit), readonly=audit.readonly())


@app.get("/api/audit/stats")
def audit_stats():
    return ok(stats=audit.stats())


@app.post("/api/audit/readonly")
async def audit_readonly(request: Request):
    body = await request.json() or {}
    return ok(readonly=audit.set_readonly(bool(body.get("readonly"))))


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
    # 本地单用户应用：列表接口不回传明文密码，编辑时单独取
    out = {k: v for k, v in r.items() if k not in ("password", "passphrase")}
    out["has_password"] = bool(r.get("password"))
    return out


@app.get("/api/records")
def records_list():
    return ok(records=[_record_public(r) for r in store.records()])


@app.post("/api/records")
async def records_save(request: Request):
    body = await request.json() or {}
    rec = dict(body.get("record") if isinstance(body.get("record"), dict) else body)
    rows = store.records()
    name = str(rec.get("name") or "").strip()
    if not name:
        return respond(fail("名称不能为空"))
    if "password" not in rec:
        # 编辑时未改密码：沿用旧值
        old = next((r for r in rows if r.get("id") == rec.get("id")), None)
        if old:
            for key in ("password", "passphrase"):
                if old.get(key):
                    rec[key] = old[key]
    if rec.get("id"):
        idx = next((i for i, r in enumerate(rows) if r.get("id") == rec["id"]), None)
        if idx is None:
            return respond(fail("记录不存在"))
        rows[idx] = {**rows[idx], **rec}
    else:
        rec["id"] = uuid.uuid4().hex[:10]
        rows.append(rec)
    store.save_records(rows)
    saved = next(r for r in rows if r.get("id") == rec["id"])
    return respond(ok(record=_record_public(saved), records=[_record_public(r) for r in rows]))


@app.delete("/api/records/{rid}")
def records_delete(rid: str):
    rows = store.records()
    left = [r for r in rows if r.get("id") != rid]
    if len(left) == len(rows):
        return respond(fail("记录不存在"))
    store.save_records(left)
    return ok(records=[_record_public(r) for r in left])


@app.post("/api/records/clear")
def records_clear():
    store.save_records([])
    return ok(records=[])


@app.post("/api/records/{rid}/connect")
async def records_connect(rid: str, request: Request):
    rows = store.records()
    rec = next((r for r in rows if r.get("id") == rid), None)
    if rec is None:
        return respond(fail("记录不存在"))
    body = await request.json() if await request.body() else {}
    payload = {
        "host": rec.get("host"), "port": rec.get("port", 22), "user": rec.get("user"),
        "password": rec.get("password"), "key_path": rec.get("key_path"),
        "passphrase": rec.get("passphrase"), "encoding": rec.get("encoding", "utf-8"),
        "name": rec.get("name"), "timeout": rec.get("timeout", 10),
    }
    payload.update({k: v for k, v in (body or {}).items() if v is not None})
    return respond(await asyncio.to_thread(ssh.connect, payload))


@app.get("/api/records/export")
def records_export():
    data = json.dumps({"type": "utw-records", "version": 1, "records": store.records()},
                      ensure_ascii=False, indent=2).encode("utf-8")
    fname = f"records-{time.strftime('%Y%m%d-%H%M')}.json"
    return Response(content=data, media_type="application/json",
                    headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(fname)}"})


@app.post("/api/records/import")
async def records_import(request: Request):
    try:
        body = await request.json()
    except Exception:
        return respond(fail("导入文件不是合法 JSON"))
    incoming = body.get("records") if isinstance(body, dict) else body
    if not isinstance(incoming, list):
        return respond(fail("导入内容缺少 records 列表"))
    rows = store.records()
    known = {r.get("id") for r in rows}
    added = 0
    for r in incoming:
        if not isinstance(r, dict) or not r.get("name"):
            continue
        rec = dict(r)
        if not rec.get("id") or rec["id"] in known:
            rec["id"] = uuid.uuid4().hex[:10]
        known.add(rec["id"])
        rows.append(rec)
        added += 1
    store.save_records(rows)
    return ok(imported=added, records=[_record_public(r) for r in rows])


# ---------------- 备份 ----------------
@app.get("/api/backup/export")
def backup_export():
    from app.paths import data_dir
    payload = {
        "type": "utw-backup", "version": 1, "exported_at": int(time.time()),
        "settings": store.settings(),
        "records": store.records(),
        "modbus_points": store.modbus_points(),
        "s7_points": store.s7_points(),
        "scenarios": store.scenarios(),
        "kb": store.kb_items(),
    }
    data = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
    fname = f"utw-backup-{time.strftime('%Y%m%d-%H%M')}.json"
    return Response(content=data, media_type="application/json",
                    headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(fname)}"})


@app.post("/api/backup/import")
async def backup_import(request: Request):
    try:
        body = await request.json()
    except Exception:
        return respond(fail("备份文件不是合法 JSON"))
    if not isinstance(body, dict) or body.get("type") != "utw-backup":
        return respond(fail("不是有效的调试工具备份文件"))
    if isinstance(body.get("settings"), dict):
        store.save_settings(body["settings"])
    if isinstance(body.get("records"), list):
        store.save_records(body["records"])
    if isinstance(body.get("modbus_points"), list):
        store.save_modbus_points(body["modbus_points"])
    if isinstance(body.get("s7_points"), list):
        store.save_s7_points(body["s7_points"])
    if isinstance(body.get("scenarios"), list):
        store.save_scenarios(body["scenarios"])
    if isinstance(body.get("kb"), list):
        store.save_kb_items(body["kb"])
    return ok(imported=True)


# ---------------- 日志目录 ----------------
@app.post("/api/logs/open")
def logs_open():
    from app.paths import log_dir
    return ok(path=str(log_dir()))


# ---------------- 静态资源 ----------------
_STATIC = static_dir()
if _STATIC.is_dir():
    app.mount("/assets", StaticFiles(directory=str(_STATIC / "assets")), name="assets")

    @app.get("/")
    def index():
        f = _STATIC / "index.html"
        if f.is_file():
            return Response(content=f.read_bytes(), media_type="text/html; charset=utf-8")
        return JSONResponse({"ok": False, "error": "前端尚未构建"}, status_code=503)
