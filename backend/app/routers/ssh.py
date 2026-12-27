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

from fastapi import APIRouter, Request, WebSocket
from fastapi.responses import Response
from starlette.websockets import WebSocketDisconnect
from urllib.parse import quote

from app.contract import ApiError
from app.routers import common
from app.routers.common import read_body
from app.services.ssh import manager as ssh

router = APIRouter()

# ---------------- SSH ----------------
@router.post("/api/ssh/connect")
async def ssh_connect(request: Request):
    return await asyncio.to_thread(ssh.connect, await read_body(request))


@router.post("/api/ssh/connect-cancel")
async def ssh_connect_cancel(request: Request):
    return ssh.cancel_connect((await read_body(request)).get("connect_id", ""))


@router.post("/api/ssh/reconnect")
async def ssh_reconnect(request: Request):
    return await asyncio.to_thread(ssh.reconnect, (await read_body(request)).get("session_id", ""))


@router.get("/api/ssh/sessions")
def ssh_sessions():
    return ssh.sessions()


@router.post("/api/ssh/activate")
async def ssh_activate(request: Request):
    return ssh.activate((await read_body(request)).get("session_id", ""))


@router.post("/api/ssh/disconnect")
async def ssh_disconnect(request: Request):
    return await asyncio.to_thread(ssh.disconnect, (await read_body(request)).get("session_id", ""))


@router.post("/api/ssh/exec")
async def ssh_exec(request: Request):
    b = await read_body(request)
    return await asyncio.to_thread(ssh.exec, b.get("session_id", ""), b.get("cmd", ""), b.get("timeout", 15))


@router.post("/api/ssh/exec-download")
async def ssh_exec_download(request: Request):
    """命令通道下载（v1.1.23）：SFTP / ZMODEM 不可用时的纯读取兜底，返回二进制文件流。"""
    b = await read_body(request)
    timeout = b.get("timeout", 60)
    try:
        timeout = float(timeout or 60)
    except (TypeError, ValueError):
        timeout = 60.0
    fname, data = await asyncio.to_thread(
        ssh.exec_download, str(b.get("session_id") or ""), str(b.get("path") or ""), timeout
    )
    encoded = quote(fname, safe="")
    headers = {
        "Content-Disposition": f"attachment; filename=\"download.bin\"; filename*=UTF-8''{encoded}",
        "Content-Length": str(len(data)),
        "X-Filename": encoded,
    }
    return Response(content=data, media_type="application/octet-stream", headers=headers)


@router.post("/api/ssh/download")
async def ssh_download(request: Request):
    """命令通道下载并保存到本机（v1.1.24，终端 `sz` 使用）。

    保存位置：设置 downloadDir 非空 → 写入该目录（同名自动改名）；为空 → 弹出系统另存为对话框自选；
    无对话框环境返回 fallback 由前端回退浏览器下载。返回 JSON（含保存路径 / 取消 / 回退标记）。
    """
    b = await read_body(request)
    timeout = b.get("timeout", 60)
    try:
        timeout = float(timeout or 60)
    except (TypeError, ValueError):
        timeout = 60.0
    from app.services import downloads
    return await asyncio.to_thread(
        downloads.save_ssh_download, ssh, str(b.get("session_id") or ""), str(b.get("path") or ""), timeout
    )


@router.post("/api/ssh/encoding")
async def ssh_encoding(request: Request):
    b = await read_body(request)
    return ssh.set_encoding(b.get("session_id", ""), b.get("encoding", "utf-8"))


@router.websocket("/api/ssh/terminal")
async def ssh_terminal(ws: WebSocket, session_id: str = ""):
    """终端 WS：服务端发二进制帧（远端原始字节），文本 JSON 仅作控制消息。"""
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
                common.WS_DROPPED += 1
            try:
                await ws.close()
            except Exception:
                pass
            return
        except Exception as e:  # noqa: BLE001
            try:
                await ws.send_text(json.dumps({"type": "error", "message": str(e)}, ensure_ascii=False))
            except Exception:
                common.WS_DROPPED += 1
            try:
                await ws.close()
            except Exception:
                pass
            return
    stop = asyncio.Event()

    async def pump():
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
            common.WS_DROPPED += 1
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
                    common.WS_DROPPED += 1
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


