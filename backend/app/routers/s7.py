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
from app.services.s7 import manager as s7

router = APIRouter()

# ---------------- S7 ----------------
@router.post("/api/s7/connect")
async def s7_connect(request: Request):
    return await asyncio.to_thread(s7.connect, await read_body(request))


@router.post("/api/s7/disconnect")
def s7_disconnect():
    return s7.disconnect()


@router.get("/api/s7/status")
def s7_status():
    return s7.status()


@router.post("/api/s7/read")
async def s7_read(request: Request):
    b = await read_body(request)
    return await asyncio.to_thread(s7.read, b.get("address", ""), b.get("count", 1),
                                   b.get("value_type", b.get("type", "AUTO")))


@router.post("/api/s7/write")
async def s7_write(request: Request):
    b = await read_body(request)
    return await asyncio.to_thread(s7.write, b.get("address", ""), b.get("value"),
                                   b.get("value_type", b.get("type", "AUTO")), b.get("count", 1))


@router.post("/api/s7/read-many")
async def s7_read_many(request: Request):
    return await asyncio.to_thread(s7.read_many, (await read_body(request)).get("items"))


@router.post("/api/s7/read-bytes")
async def s7_read_bytes(request: Request):
    b = await read_body(request)
    return await asyncio.to_thread(s7.read_bytes, b.get("address", ""), b.get("length", 32))


@router.get("/api/s7/points")
def s7_points():
    return s7.points()


@router.post("/api/s7/points")
async def s7_points_save(request: Request):
    return await asyncio.to_thread(s7.save_points, await read_body(request))


