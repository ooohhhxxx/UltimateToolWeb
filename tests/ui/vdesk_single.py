# -*- coding: utf-8 -*-
"""单实例 + 优雅退出 checkpoint 实测（v1.1.15）：

在独立虚拟桌面中启动安装版（不带调试端口、UTW_SINGLE_INSTANCE=1）：
1. 第一个实例正常建窗；
2. 同桌面启动第二个实例 → 应激活已有窗口后快速退出（退出码 0），日志出现「检测到已有实例在运行」；
3. 向第一个窗口发送 WM_CLOSE → 正常退出，日志出现「数据库已 checkpoint 并关闭」，WAL/SHM 清理。

用法：python vdesk_single.py <exe> <data_dir>
"""
from __future__ import annotations

import ctypes
import os
import sys
import time
from ctypes import wintypes

from vdesk_app import PROCESS_INFORMATION, STARTUPINFOW, kernel32, user32

user32.EnumWindows.argtypes = [ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM), wintypes.LPARAM]
user32.EnumWindows.restype = wintypes.BOOL
user32.IsWindowVisible.argtypes = [wintypes.HWND]
user32.IsWindowVisible.restype = wintypes.BOOL
user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
user32.GetWindowTextLengthW.restype = ctypes.c_int
user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.GetWindowTextW.restype = ctypes.c_int
user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.PostMessageW.restype = wintypes.BOOL
kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
kernel32.GetExitCodeProcess.restype = wintypes.BOOL
kernel32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
kernel32.TerminateProcess.restype = wintypes.BOOL

WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)


def find_windows(title: str = "调试工具") -> list[int]:
    found: list[int] = []

    def cb(hwnd, _lp):
        try:
            if user32.IsWindowVisible(hwnd):
                n = user32.GetWindowTextLengthW(hwnd)
                if n > 0:
                    buf = ctypes.create_unicode_buffer(n + 1)
                    user32.GetWindowTextW(hwnd, buf, n + 1)
                    if buf.value == title:
                        found.append(int(hwnd))
        except Exception:
            pass
        return True

    user32.EnumWindows(WNDENUMPROC(cb), 0)
    return found


def exit_code(pi) -> int | None:
    code = wintypes.DWORD(0xFFFFFFFF)
    if kernel32.GetExitCodeProcess(pi.hProcess, ctypes.byref(code)):
        return int(code.value)
    return None


def wait_exit(pi, timeout: float) -> int | None:
    r = kernel32.WaitForSingleObject(pi.hProcess, int(timeout * 1000))
    if r != 0:
        return None
    return exit_code(pi)


def close_handles(pi) -> None:
    try:
        kernel32.CloseHandle(pi.hThread)
        kernel32.CloseHandle(pi.hProcess)
    except Exception:
        pass


def main() -> int:
    exe, data_dir = sys.argv[1], sys.argv[2]
    os.makedirs(data_dir, exist_ok=True)
    kernel32.SetEnvironmentVariableW("UTW_DATA_DIR", data_dir)
    kernel32.SetEnvironmentVariableW("UTW_SINGLE_INSTANCE", "1")
    kernel32.SetEnvironmentVariableW("UTW_WEBVIEW_DEBUG_PORT", None)
    kernel32.SetEnvironmentVariableW("UTW_UPDATE_FEED", None)

    desk_name = f"UTWSingle_{os.getpid()}"
    hdesk = user32.CreateDesktopW(desk_name, None, None, 0, 0x000F01FF, None)
    if not hdesk:
        print("CreateDesktop failed", ctypes.get_last_error(), flush=True)
        return 1
    ok = user32.SetThreadDesktop(hdesk)
    print(f"desktop={desk_name} SetThreadDesktop={bool(ok)}", flush=True)

    def launch():
        si = STARTUPINFOW()
        si.cb = ctypes.sizeof(si)
        si.lpDesktop = desk_name
        pi = PROCESS_INFORMATION()
        cmd = ctypes.create_unicode_buffer(f'"{exe}"')
        if not kernel32.CreateProcessW(exe, cmd, None, None, False, 0, None, None,
                                       ctypes.byref(si), ctypes.byref(pi)):
            raise OSError(f"CreateProcess failed: {ctypes.get_last_error()}")
        return pi

    results: list[tuple[str, bool, str]] = []

    def check(name: str, cond: bool, detail: str = "") -> None:
        results.append((name, bool(cond), detail))
        print(("PASS | " if cond else "FAIL | ") + name + (f" | {detail}" if detail else ""), flush=True)

    p1 = p2 = None
    try:
        p1 = launch()
        wins: list[int] = []
        for _ in range(80):
            time.sleep(0.25)
            wins = find_windows()
            if wins:
                break
        check("第一个实例创建窗口「调试工具」", len(wins) >= 1, f"pid={p1.dwProcessId} hwnds={wins}")

        t0 = time.time()
        p2 = launch()
        code2 = wait_exit(p2, 12.0)
        elapsed = round((time.time() - t0) * 1000)
        wins2 = find_windows()
        check("第二个实例自动退出（退出码 0）", code2 == 0, f"pid={p2.dwProcessId} code={code2} 耗时={elapsed}ms")
        check("第一个实例仍在运行且窗口唯一", exit_code(p1) == 259 and len(wins2) == len(wins) == 1,
              f"p1_exit={exit_code(p1)} hwnds={wins2}")

        log_file = os.path.join(data_dir, "ultimatetool_web.log")
        log_text = open(log_file, encoding="utf-8", errors="replace").read() if os.path.exists(log_file) else ""
        check("日志记录激活已有实例", "检测到已有实例在运行" in log_text, "")

        # 优雅关闭：发送 WM_CLOSE
        if wins2:
            user32.PostMessageW(wins2[0], 0x0010, 0, 0)
        code1 = wait_exit(p1, 20.0)
        check("窗口关闭后应用正常退出（退出码 0）", code1 == 0, f"code={code1}")

        time.sleep(0.5)
        log_text = open(log_file, encoding="utf-8", errors="replace").read() if os.path.exists(log_file) else ""
        check("日志记录桌面窗口关闭", "桌面窗口关闭，应用退出" in log_text, "")
        check("日志记录数据库 checkpoint 并关闭", "数据库已 checkpoint 并关闭" in log_text, "")
        wal = os.path.join(data_dir, "data.sqlite3-wal")
        shm = os.path.join(data_dir, "data.sqlite3-shm")
        wal_size = os.path.getsize(wal) if os.path.exists(wal) else 0
        check("退出后无残留 WAL/SHM", wal_size == 0 and not os.path.exists(shm),
              f"wal={wal_size} shm_exists={os.path.exists(shm)}")
        db_file = os.path.join(data_dir, "data.sqlite3")
        check("数据库主文件存在", os.path.exists(db_file), f"size={os.path.getsize(db_file) if os.path.exists(db_file) else 0}")
    finally:
        for pi in (p1, p2):
            if pi is not None:
                if exit_code(pi) == 259:
                    kernel32.TerminateProcess(pi.hProcess, 1)
                    kernel32.WaitForSingleObject(pi.hProcess, 3000)
                close_handles(pi)
        try:
            user32.CloseDesktop(hdesk)
        except Exception:
            pass

    failed = [r for r in results if not r[1]]
    print(f"SUMMARY: {len(results) - len(failed)}/{len(results)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
