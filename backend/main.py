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

from app import secret, store
from app.routers import common
from app.contract import ApiError
from app.paths import APP_NAME, APP_VERSION, data_dir, static_dir
from app.services import audit, http_client, kb, update
from app.services.modbus import manager as modbus
from app.services.s7 import manager as s7
from app.services.scenario import manager as scenario
from app.services.serial_service import manager as serial
from app.services.ssh import manager as ssh

app = FastAPI(title=APP_NAME, version=APP_VERSION, docs_url="/api/docs", openapi_url="/api/openapi.json")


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
            "serial": sc, "ws_dropped": common.WS_DROPPED}


@app.get("/api/settings")
def get_settings():
    return store.settings()


@app.post("/api/settings")
async def save_settings(request: Request):
    body = await _body(request)
    patch = body.get("settings") if isinstance(body.get("settings"), dict) else body
    store.save_settings(patch if isinstance(patch, dict) else {})
    return {"ok": True}



# ---------------- 业务路由（按领域拆分在 app/routers/） ----------------
from app.routers import audit as r_audit, http as r_http, kb as r_kb, modbus as r_modbus, records as r_records, scenario as r_scenario, serial as r_serial, sftp as r_sftp, ssh as r_ssh, s7 as r_s7, update as r_update  # noqa: E402

for _r in (r_ssh.router, r_sftp.router, r_modbus.router, r_s7.router, r_serial.router,
           r_scenario.router, r_kb.router, r_http.router, r_update.router, r_audit.router, r_records.router):
    app.include_router(_r)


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
