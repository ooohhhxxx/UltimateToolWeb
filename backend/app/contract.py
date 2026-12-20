# -*- coding: utf-8 -*-
"""统一错误契约：业务失败抛 ApiError，由 main.py 的异常处理器转成 {"error": "..."} + 状态码。

成功响应为普通 JSON 对象（不带统一的 ok 包装），字段结构与 v1.1.9 前端逐字段对齐。
"""
from __future__ import annotations

from typing import Any, NoReturn


class ApiError(Exception):
    def __init__(self, message: str, status: int = 400, **extra: Any):
        super().__init__(str(message))
        self.message = str(message)
        self.status = int(status)
        self.extra = extra


def bad(message: str, status: int = 400, **extra: Any) -> NoReturn:
    """抛业务错误（默认 HTTP 400）。"""
    raise ApiError(message, status, **extra)


def ensure(cond: Any, message: str, status: int = 400) -> None:
    if not cond:
        raise ApiError(message, status)
