# -*- coding: utf-8 -*-
"""Windows 桌面壳底层 Win32 封装（v1.1.19 从 desktop.py 拆分）。

纯 ctypes 调用 user32/kernel32，不依赖 pywebview 对象，可在任意线程安全使用：
窗口查找/几何/置顶/隐藏/关闭、进程名查询、命名互斥量。
非 Windows 平台所有查询返回空值/False，不会抛异常。
"""
from __future__ import annotations

import ctypes
import os
import sys
from ctypes import wintypes

ERROR_ALREADY_EXISTS = 183
WM_CLOSE = 0x0010
SW_HIDE = 0
SW_SHOW = 5
SW_RESTORE = 9


def find_own_window(app_title: str) -> int:
    """按标题 + 当前进程 PID 查找主窗口句柄（纯 Win32，避免跨线程访问 WinForms 属性）。"""
    if sys.platform != "win32":
        return 0
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        enum_proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        user32.EnumWindows.argtypes = [enum_proc, wintypes.LPARAM]
        user32.EnumWindows.restype = wintypes.BOOL
        user32.IsWindowVisible.argtypes = [wintypes.HWND]
        user32.IsWindowVisible.restype = wintypes.BOOL
        user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
        user32.GetWindowTextLengthW.restype = ctypes.c_int
        user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
        user32.GetWindowRect.restype = wintypes.BOOL
        found: list[int] = []
        my_pid = os.getpid()

        def _cb(hwnd, _lp):
            try:
                h = ctypes.c_void_p(int(hwnd)) if hwnd else None
                if not h or not user32.IsWindowVisible(h):
                    return True
                n = user32.GetWindowTextLengthW(h)
                if n <= 0:
                    return True
                buf = ctypes.create_unicode_buffer(n + 1)
                user32.GetWindowTextW(h, buf, n + 1)
                if buf.value != app_title:
                    return True
                pid = wintypes.DWORD(0)
                user32.GetWindowThreadProcessId(h, ctypes.byref(pid))
                if int(pid.value) != my_pid:
                    return True
                rect = wintypes.RECT()
                if user32.GetWindowRect(h, ctypes.byref(rect)) and rect.right - rect.left > 300:
                    found.append(int(hwnd))
                    return False
            except Exception:
                pass
            return True

        user32.EnumWindows(enum_proc(_cb), 0)
        return found[0] if found else 0
    except Exception:
        return 0


def get_window_geom(hwnd: int) -> dict | None:
    """读取窗口位置/大小并折算为逻辑像素（与 pywebview create_window 单位一致）。"""
    if sys.platform != "win32" or not hwnd:
        return None
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
        user32.GetWindowRect.restype = wintypes.BOOL
        r = wintypes.RECT()
        hptr = ctypes.c_void_p(int(hwnd))
        if not user32.GetWindowRect(hptr, ctypes.byref(r)):
            return None
        w, h = int(r.right - r.left), int(r.bottom - r.top)
        if w < 200 or h < 200:
            return None
        dpi = 96
        try:
            user32.GetDpiForWindow.argtypes = [wintypes.HWND]
            user32.GetDpiForWindow.restype = wintypes.UINT
            d = int(user32.GetDpiForWindow(hptr))
            if d > 0:
                dpi = d
        except Exception:
            pass
        scale = dpi / 96.0 if dpi else 1.0
        return {"x": int(round(r.left / scale)), "y": int(round(r.top / scale)),
                "width": int(round(w / scale)), "height": int(round(h / scale))}
    except Exception:
        return None


def set_window_topmost(hwnd: int, flag: bool) -> bool:
    if sys.platform != "win32" or not hwnd:
        return False
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                                        ctypes.c_int, ctypes.c_int, wintypes.UINT]
        user32.SetWindowPos.restype = wintypes.BOOL
        bits = ctypes.sizeof(ctypes.c_void_p) * 8
        insert = ctypes.c_void_p((-1 if flag else -2) & ((1 << bits) - 1))  # HWND_TOPMOST / HWND_NOTOPMOST
        flags = 0x0001 | 0x0002 | 0x0010  # SWP_NOSIZE | SWP_NOMOVE | SWP_NOACTIVATE
        return bool(user32.SetWindowPos(ctypes.c_void_p(int(hwnd)), insert, 0, 0, 0, 0, flags))
    except Exception:
        return False


def hide_window(hwnd: int) -> bool:
    if sys.platform != "win32" or not hwnd:
        return False
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.ShowWindow.restype = wintypes.BOOL
        return bool(user32.ShowWindow(ctypes.c_void_p(int(hwnd)), SW_HIDE))
    except Exception:
        return False


def post_close(hwnd: int) -> bool:
    if sys.platform != "win32" or not hwnd:
        return False
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        user32.PostMessageW.restype = wintypes.BOOL
        return bool(user32.PostMessageW(ctypes.c_void_p(int(hwnd)), WM_CLOSE, 0, 0))
    except Exception:
        return False


def create_named_mutex(name: str):
    """返回 (handle, created, err)。创建失败时 handle 为 None。"""
    if sys.platform != "win32":
        return None, True, 0
    try:
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateMutexW.restype = wintypes.HANDLE
        k32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
        handle = k32.CreateMutexW(None, False, name)
        err = ctypes.get_last_error()
        if not handle:
            return None, False, err
        return handle, err != ERROR_ALREADY_EXISTS, err
    except Exception:
        return None, False, 0


def close_handle(handle) -> None:
    try:
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CloseHandle.restype = wintypes.BOOL
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        k32.CloseHandle(handle)
    except Exception:
        pass


def process_exe_name(pid: int) -> str:
    if sys.platform != "win32" or pid <= 0:
        return ""
    try:
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k32.QueryFullProcessImageNameW.restype = wintypes.BOOL
        k32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                                   ctypes.POINTER(wintypes.DWORD)]
        k32.CloseHandle.restype = wintypes.BOOL
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        h = k32.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return ""
        try:
            size = wintypes.DWORD(1024)
            buf = ctypes.create_unicode_buffer(1024)
            if k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
                return os.path.basename(buf.value)
        finally:
            k32.CloseHandle(h)
    except Exception:
        pass
    return ""


def find_app_window(app_title: str, exe_name: str = ""):
    """查找标题为 app_title 且进程为 exe_name（默认当前 exe）的可见窗口（排除自身）。"""
    if sys.platform != "win32":
        return None
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        enum_proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        user32.EnumWindows.argtypes = [enum_proc, wintypes.LPARAM]
        user32.EnumWindows.restype = wintypes.BOOL
        user32.IsWindowVisible.argtypes = [wintypes.HWND]
        user32.IsWindowVisible.restype = wintypes.BOOL
        user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
        user32.GetWindowTextLengthW.restype = ctypes.c_int
        user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        user32.GetWindowTextW.restype = ctypes.c_int
        user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        found: list = []
        cur_name = (exe_name or os.path.basename(sys.executable)).lower()

        def _cb(hwnd, _lparam):
            try:
                h = ctypes.c_void_p(int(hwnd)) if hwnd else None
                if not h or not user32.IsWindowVisible(h):
                    return True
                n = user32.GetWindowTextLengthW(h)
                if n <= 0:
                    return True
                buf = ctypes.create_unicode_buffer(n + 1)
                user32.GetWindowTextW(h, buf, n + 1)
                if buf.value != app_title:
                    return True
                pid = wintypes.DWORD(0)
                user32.GetWindowThreadProcessId(h, ctypes.byref(pid))
                if int(pid.value) != os.getpid() and cur_name and process_exe_name(int(pid.value)).lower() == cur_name:
                    found.append(int(hwnd))
                    return False
            except Exception:
                pass
            return True

        user32.EnumWindows(enum_proc(_cb), 0)
        return found[0] if found else None
    except Exception:
        return None


def focus_window(hwnd) -> bool:
    if sys.platform != "win32" or not hwnd:
        return False
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.ShowWindow.restype = wintypes.BOOL
        user32.IsIconic.argtypes = [wintypes.HWND]
        user32.IsIconic.restype = wintypes.BOOL
        user32.SetForegroundWindow.argtypes = [wintypes.HWND]
        user32.SetForegroundWindow.restype = wintypes.BOOL
        h = ctypes.c_void_p(int(hwnd))
        user32.ShowWindow(h, SW_RESTORE if user32.IsIconic(h) else SW_SHOW)
        if not user32.SetForegroundWindow(h):
            try:
                user32.SwitchToThisWindow.argtypes = [wintypes.HWND, wintypes.BOOL]
                user32.SwitchToThisWindow(h, True)
            except Exception:
                pass
        return True
    except Exception:
        return False
