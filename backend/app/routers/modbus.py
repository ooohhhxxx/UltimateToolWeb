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

from app.routers.common import read_body
from app.services.modbus import manager as modbus

router = APIRouter()

# ---------------- Modbus ----------------
@router.post("/api/modbus/connect")
async def modbus_connect(request: Request):
    return await asyncio.to_thread(modbus.connect, await read_body(request))


@router.post("/api/modbus/disconnect")
def modbus_disconnect():
    return modbus.disconnect()


@router.get("/api/modbus/status")
def modbus_status():
    return modbus.status()


@router.post("/api/modbus/read")
async def modbus_read(request: Request):
    b = await read_body(request)
    return await asyncio.to_thread(modbus.read, b.get("kind", ""), b.get("addr"), b.get("count", 1),
                                   b.get("unit_id", b.get("unit", 1)))


@router.post("/api/modbus/write")
async def modbus_write(request: Request):
    b = await read_body(request)
    return await asyncio.to_thread(modbus.write, b.get("kind", ""), b.get("addr"), b.get("value"),
                                   b.get("unit_id", b.get("unit", 1)))


@router.get("/api/modbus/points")
def modbus_points():
    return modbus.points()


@router.post("/api/modbus/points")
async def modbus_points_save(request: Request):
    return await asyncio.to_thread(modbus.save_points, await read_body(request))


