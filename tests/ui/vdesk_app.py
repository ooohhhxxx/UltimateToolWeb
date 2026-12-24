# -*- coding: utf-8 -*-
"""在独立的 Windows 虚拟桌面（CreateDesktop）中启动调试工具，避免占用用户当前桌面。

用法：
    python vdesk_app.py <exe> <data_dir> <debug_port>

子进程（含 WebView2）全部运行在新建的桌面 "UTWVDesk_<pid>" 上；脚本常驻直到应用退出。
虚拟桌面不是活动桌面，WebView2 下载时 pywebview 弹出的「另存为」对话框无法被人工点击，
会阻塞 WebView2 线程。这里用后台线程附着到同一虚拟桌面，自动对「另存为」对话框按确定
（使用默认文件名 + 默认下载目录），使下载流程能自动完成。
"""
from __future__ import annotations

import ctypes
import os
import sys
import threading
import time
from ctypes import wintypes

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

DESKTOP_ALL_ACCESS = 0x000F01FF

user32.CreateDesktopW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR, ctypes.c_void_p,
                                  wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p]
user32.CreateDesktopW.restype = wintypes.HANDLE
user32.CloseDesktop.argtypes = [wintypes.HANDLE]
user32.CloseDesktop.restype = wintypes.BOOL
user32.SetThreadDesktop.argtypes = [wintypes.HANDLE]
user32.SetThreadDesktop.restype = wintypes.BOOL
user32.IsWindowVisible.argtypes = [wintypes.HWND]
user32.IsWindowVisible.restype = wintypes.BOOL
user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
user32.GetWindowTextLengthW.restype = ctypes.c_int
user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.PostMessageW.restype = wintypes.BOOL
kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
kernel32.CloseHandle.restype = wintypes.BOOL

WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)


class STARTUPINFOW(ctypes.Structure):
    _fields_ = [
        ("cb", wintypes.DWORD), ("lpReserved", wintypes.LPWSTR), ("lpDesktop", wintypes.LPWSTR),
        ("lpTitle", wintypes.LPWSTR), ("dwX", wintypes.DWORD), ("dwY", wintypes.DWORD),
        ("dwXSize", wintypes.DWORD), ("dwYSize", wintypes.DWORD), ("dwXCountChars", wintypes.DWORD),
        ("dwYCountChars", wintypes.DWORD), ("dwFillAttribute", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
        ("wShowWindow", wintypes.WORD), ("cbReserved2", wintypes.WORD), ("lpReserved2", ctypes.c_void_p),
        ("hStdInput", wintypes.HANDLE), ("hStdOutput", wintypes.HANDLE), ("hStdError", wintypes.HANDLE),
    ]


class PROCESS_INFORMATION(ctypes.Structure):
    _fields_ = [("hProcess", wintypes.HANDLE), ("hThread", wintypes.HANDLE),
                ("dwProcessId", wintypes.DWORD), ("dwThreadId", wintypes.DWORD)]


kernel32.CreateProcessW.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, ctypes.c_void_p, ctypes.c_void_p,
                                    wintypes.BOOL, wintypes.DWORD, ctypes.c_void_p, wintypes.LPCWSTR,
                                    ctypes.POINTER(STARTUPINFOW), ctypes.POINTER(PROCESS_INFORMATION)]
kernel32.CreateProcessW.restype = wintypes.BOOL
kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
kernel32.WaitForSingleObject.restype = wintypes.DWORD


def _watch_dialogs(hdesk, stop: threading.Event) -> None:
    """附着到虚拟桌面，自动确认「另存为」对话框（按 Enter 触发默认保存按钮）。"""
    ok = user32.SetThreadDesktop(hdesk)
    print(f"watcher attached: {bool(ok)}", flush=True)
    if not ok:
        return
    seen: set[int] = set()

    def cb(hwnd, _lp):
        try:
            if not user32.IsWindowVisible(hwnd):
                return True
            n = user32.GetWindowTextLengthW(hwnd)
            if n <= 0:
                return True
            title = ctypes.create_unicode_buffer(n + 1)
            user32.GetWindowTextW(hwnd, title, n + 1)
            cls = ctypes.create_unicode_buffer(128)
            user32.GetClassNameW(hwnd, cls, 128)
            t = title.value
            c = cls.value
            is_dlg = c == "#32770" or "另存为" in t or "Save As" in t or "Save File" in t
            if is_dlg and int(hwnd) not in seen:
                seen.add(int(hwnd))
                print(f"dialog auto-confirm: title={t!r} class={c}", flush=True)
                # 通用对话框：先发 Enter（默认按钮），再补 WM_COMMAND IDOK
                user32.PostMessageW(hwnd, 0x0100, 0x0D, 0)  # WM_KEYDOWN VK_RETURN
                user32.PostMessageW(hwnd, 0x0101, 0x0D, 0)  # WM_KEYUP VK_RETURN
                time.sleep(0.3)
                if user32.IsWindowVisible(hwnd):
                    user32.PostMessageW(hwnd, 0x0111, 1, 0)  # WM_COMMAND IDOK
        except Exception:
            pass
        return True

    proc = WNDENUMPROC(cb)
    while not stop.is_set():
        user32.EnumWindows(proc, 0)
        time.sleep(0.25)


def main() -> int:
    exe, data_dir, port = sys.argv[1], sys.argv[2], sys.argv[3]
    os.makedirs(data_dir, exist_ok=True)
    # 子进程继承当前环境块：写入本会话数据目录与调试端口
    kernel32.SetEnvironmentVariableW("UTW_DATA_DIR", data_dir)
    kernel32.SetEnvironmentVariableW("UTW_WEBVIEW_DEBUG_PORT", port)

    desk_name = f"UTWVDesk_{os.getpid()}"
    hdesk = user32.CreateDesktopW(desk_name, None, None, 0, DESKTOP_ALL_ACCESS, None)
    if not hdesk:
        print("CreateDesktopW failed:", ctypes.get_last_error(), flush=True)
        return 1

    stop = threading.Event()
    watcher = threading.Thread(target=_watch_dialogs, args=(hdesk, stop), name="dialog-watch", daemon=True)
    watcher.start()
    time.sleep(0.3)

    si = STARTUPINFOW()
    si.cb = ctypes.sizeof(si)
    si.lpDesktop = desk_name
    pi = PROCESS_INFORMATION()
    cmdline = ctypes.create_unicode_buffer(f'"{exe}"')
    ok = kernel32.CreateProcessW(exe, cmdline, None, None, False, 0, None, None,
                                 ctypes.byref(si), ctypes.byref(pi))
    if not ok:
        print("CreateProcessW failed:", ctypes.get_last_error(), flush=True)
        stop.set()
        user32.CloseDesktop(hdesk)
        return 1
    print(f"vdesk={desk_name} pid={pi.dwProcessId}", flush=True)
    kernel32.WaitForSingleObject(pi.hProcess, 0xFFFFFFFF)
    stop.set()
    watcher.join(timeout=2)
    kernel32.CloseHandle(pi.hThread)
    kernel32.CloseHandle(pi.hProcess)
    user32.CloseDesktop(hdesk)
    print("app exited", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
