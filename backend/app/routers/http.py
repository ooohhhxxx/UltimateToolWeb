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
from fastapi.responses import JSONResponse

from app.routers.common import read_body
from app.services import http_client

router = APIRouter()

# ---------------- HTTP 调试 ----------------
@router.post("/api/http/send")
async def http_send(request: Request):
    res = await asyncio.to_thread(http_client.request, await read_body(request))
    return JSONResponse(content=res, status_code=200)


@router.get("/api/http/templates")
def http_templates():
    return http_client.get_templates()


@router.get("/api/http/history")
def http_history(limit: int = 30):
    return http_client.history(limit)


@router.delete("/api/http/history")
def http_history_clear():
    return http_client.clear_history()


@router.get("/api/http/history/{hid}")
def http_history_detail(hid: str):
    return http_client.history_detail(hid)


@router.get("/api/http/settings")
def http_settings_get():
    return http_client.get_settings()


@router.post("/api/http/settings")
async def http_settings_save(request: Request):
    return http_client.save_settings(await read_body(request))


