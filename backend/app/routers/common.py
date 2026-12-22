# -*- coding: utf-8 -*-
"""路由共享的小工具：请求体解析、时间文本、WebSocket 丢弃计数。"""
from __future__ import annotations

from datetime import datetime

from fastapi import Request

WS_DROPPED = 0


async def read_body(request: Request) -> dict:
    try:
        data = await request.json()
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def now_text() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")
