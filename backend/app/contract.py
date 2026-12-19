# -*- coding: utf-8 -*-
"""统一响应封装：所有业务接口返回 {"ok": bool, ...}，失败带 error 文本。"""
from __future__ import annotations

from typing import Any

from fastapi.responses import JSONResponse


def ok(**kw: Any) -> dict:
    d = {"ok": True}
    d.update(kw)
    return d


def fail(error: str, **kw: Any) -> dict:
    d = {"ok": False, "error": str(error)}
    d.update(kw)
    return d


def respond(data: dict) -> JSONResponse:
    """dict → HTTP 响应；失败统一 400，前端 axios 拦截器读 .error。"""
    status = 200 if data.get("ok", True) else 400
    return JSONResponse(content=data, status_code=status)
