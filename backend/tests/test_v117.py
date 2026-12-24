# -*- coding: utf-8 -*-
"""v1.1.19 新增能力测试：系统托盘与「关闭窗口时」行为。"""
import ctypes
import sys
import time
from ctypes import wintypes

import pytest

import desktop


def test_should_minimize_to_tray():
    assert desktop._should_minimize_to_tray({"closeAction": "最小化到托盘"}) is True
    assert desktop._should_minimize_to_tray({"closeAction": " 最小化到托盘 "}) is True
    assert desktop._should_minimize_to_tray({"closeAction": "直接退出"}) is False
    assert desktop._should_minimize_to_tray({}) is False
    assert desktop._should_minimize_to_tray(None) is False


def test_hide_and_close_helpers_ignore_invalid_handle():
    assert desktop._hide_window(0) is False
    assert desktop._post_close(0) is False


@pytest.mark.skipif(sys.platform != "win32", reason="Windows 系统托盘")
def test_tray_icon_click_broadcast_and_stop():
    from app import tray as tray_mod

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.PostMessageW.restype = wintypes.BOOL

    events: list[str] = []
    t = tray_mod.TrayIcon("调试工具", None)
    try:
        assert t.start(lambda: events.append("show"), lambda: events.append("exit")) is True
        assert t.hwnd and t.visible is False
        assert t.show_icon(balloon=False) is True and t.visible is True

        # 模拟托盘图标左键单击：恢复窗口并移除图标
        assert user32.PostMessageW(ctypes.c_void_p(t.hwnd), tray_mod.WM_TRAYICON, 0, tray_mod.WM_LBUTTONUP)
        deadline = time.time() + 2.0
        while time.time() < deadline and not events:
            time.sleep(0.03)
        assert events == ["show"] and t.visible is False

        # 再次显示图标，通过广播消息唤醒（模拟重复启动单实例时激活隐藏窗口）
        assert t.show_icon(balloon=False) is True
        tray_mod.broadcast_restore()
        deadline = time.time() + 2.0
        while time.time() < deadline and len(events) < 2:
            time.sleep(0.03)
        assert events == ["show", "show"] and t.visible is False

        # 再次显示后模拟右键菜单选择「退出程序」(WM_COMMAND id=2)
        assert t.show_icon(balloon=False) is True
        assert user32.PostMessageW(ctypes.c_void_p(t.hwnd), tray_mod.WM_COMMAND, 2, 0)
        deadline = time.time() + 2.0
        while time.time() < deadline and len(events) < 3:
            time.sleep(0.03)
        assert events == ["show", "show", "exit"]
    finally:
        t.stop()
    assert t.hwnd == 0
    assert tray_mod.restore_message_id() > 0
