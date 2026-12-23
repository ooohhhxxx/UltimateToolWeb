# -*- coding: utf-8 -*-
"""路由共享的小工具：请求体解析、时间文本、WebSocket 丢弃计数、打开外部链接。"""
from __future__ import annotations

import logging
import os
import subprocess
import sys
from datetime import datetime

from fastapi import APIRouter, Request

from app.contract import ApiError

WS_DROPPED = 0
router = APIRouter()
log = logging.getLogger("utw.common")


async def read_body(request: Request) -> dict:
    try:
        data = await request.json()
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def now_text() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


@router.post("/api/open-url")
async def open_url(request: Request):
    """用系统默认浏览器打开外部链接；失败时返回错误给前端提示（v1.1.15）。"""
    body = await read_body(request)
    url = str(body.get("url") or "").strip()
    if not url.lower().startswith(("http://", "https://")):
        raise ApiError("仅支持打开 http/https 链接")
    try:
        if sys.platform == "win32":
            os.startfile(url)  # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            subprocess.Popen(["open", url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        else:
            subprocess.Popen(["xdg-open", url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception as e:  # noqa: BLE001
        log.warning("打开外部链接失败：%s", e)
        raise ApiError(f"无法打开默认浏览器：{e}") from None
    return {"ok": True}


@router.post("/api/window/always-on-top")
async def window_always_on_top(request: Request):
    """运行时切换桌面窗口置顶（同进程回调到 desktop.py 注册的控制器，v1.1.16）。"""
    body = await read_body(request)
    enabled = bool(body.get("enabled"))
    try:
        from app import runtime
        runtime.set_always_on_top(enabled)
    except Exception as e:  # noqa: BLE001
        raise ApiError(f"设置窗口置顶失败：{e}") from None
    return {"ok": True, "enabled": enabled}
