# -*- coding: utf-8 -*-
"""桌面壳与后端之间的进程内控制回调注册（v1.1.16）。

后端路由（如 /api/window/always-on-top）通过这里调用桌面壳注册的窗口控制函数，
避免依赖 pywebview 的 js_api 桥梁（实测 js_api 会拖慢/阻塞窗口关闭流程）。
"""
from __future__ import annotations

import threading
from typing import Callable

_lock = threading.RLock()
_window_ctl: Callable[[bool], None] | None = None


def set_window_control(fn: Callable[[bool], None] | None) -> None:
    global _window_ctl
    with _lock:
        _window_ctl = fn


def set_always_on_top(enabled: bool) -> bool:
    with _lock:
        ctl = _window_ctl
    if ctl is None:
        raise RuntimeError("桌面窗口未就绪")
    ctl(bool(enabled))
    return bool(enabled)
