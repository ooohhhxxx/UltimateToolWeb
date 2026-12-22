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

from app.routers import common
from app.routers.common import read_body
from app.services.serial_service import manager as serial

router = APIRouter()

# ---------------- 串口 ----------------
@router.get("/api/serial/ports")
def serial_ports():
    return serial.ports()


@router.post("/api/serial/connect")
async def serial_connect(request: Request):
    return await asyncio.to_thread(serial.connect, await read_body(request))


@router.post("/api/serial/disconnect")
def serial_disconnect():
    return serial.disconnect()


@router.get("/api/serial/status")
def serial_status():
    return serial.status()


@router.post("/api/serial/send")
async def serial_send(request: Request):
    return await asyncio.to_thread(serial.send, await read_body(request))


@router.post("/api/serial/encoding")
async def serial_encoding(request: Request):
    return serial.set_encoding(await read_body(request))


@router.websocket("/api/serial/stream")
async def serial_stream(ws: WebSocket):
    await ws.accept()
    q = serial.subscribe()

    async def _sender():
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
                common.WS_DROPPED += 1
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


