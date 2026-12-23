# -*- coding: utf-8 -*-
"""桌面壳入口：后台启动 FastAPI 服务，用 pywebview 打开原生窗口。

用法：
    python desktop.py                 启动窗口
    python desktop.py --no-window     只启动服务并打印访问地址（浏览器打开）
    python desktop.py --port 8000     指定端口（默认随机空闲端口）

环境变量：
    UTW_WEBVIEW_DEBUG_PORT=9222       可选，开启 WebView2 远程调试端口（仅本机排障/自动化用）
    WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS  可选，透传给 WebView2 的浏览器参数
    UTW_WEBVIEW_NO_SANDBOX=1/0        可选，强制开启/关闭“为 WebView2 追加 --no-sandbox”
    UTW_SINGLE_INSTANCE=0             可选，禁用单实例保护（自动化/多开调试用）
（检测到运行在受限沙箱环境时自动追加 --no-sandbox，避免 WebView2 白屏；普通桌面不启用）

v1.1.15：单实例保护（重复启动激活已有窗口）、运行日志轮转、退出时 WAL checkpoint。
打包后（PyInstaller）由 exe 直接调用本入口，前端静态资源位于 _MEIPASS/static。
"""
from __future__ import annotations

import argparse
import copy
import logging
import os
import socket
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

APP_TITLE = "调试工具"
log = logging.getLogger("utw.desktop")

# 单实例命名互斥量（Local\ 仅当前登录会话，多用户彼此不干扰）
_MUTEX_NAME = "Local\\UltimateToolWeb_SingleInstance_v1"
_MUTEX_HANDLE = None
_ERROR_ALREADY_EXISTS = 183


def _data_dir() -> Path:
    try:
        from app.paths import data_dir as _app_data_dir
        return _app_data_dir()
    except Exception:
        base = os.environ.get("APPDATA") or str(Path.home())
        return Path(base) / "UltimateToolWeb"


def _ensure_streams() -> None:
    """窗口模式（PyInstaller console=False）下 stdout/stderr 为 None，
    uvicorn 配置日志时会调用 isatty() 导致启动崩溃，这里重定向到 desktop.log（2MB × 1 份轮转）。"""
    if sys.stdout is not None and sys.stderr is not None:
        return
    stream = None
    try:
        from app.logging_conf import RotatingStream
        stream = RotatingStream(_data_dir() / "desktop.log", max_bytes=2 * 1024 * 1024, backup_count=1)
    except Exception:
        try:
            data_dir = _data_dir()
            data_dir.mkdir(parents=True, exist_ok=True)
            stream = open(data_dir / "desktop.log", "a", encoding="utf-8", buffering=1)
        except Exception:
            try:
                stream = open(os.devnull, "w", encoding="utf-8")
            except Exception:
                import io
                stream = io.StringIO()
    if sys.stdout is None:
        sys.stdout = stream
    if sys.stderr is None:
        sys.stderr = stream


# ---------------- 单实例保护（v1.1.15） ----------------
def _single_instance_active(args) -> bool:
    """仅冻结版桌面窗口默认启用；自动化（调试端口）、指定端口/无窗口模式可跳过。"""
    if (os.environ.get("UTW_WEBVIEW_DEBUG_PORT") or "").strip():
        return False
    flag = (os.environ.get("UTW_SINGLE_INSTANCE") or "").strip().lower()
    if flag in ("0", "false", "no", "off"):
        return False
    if flag in ("1", "true", "yes", "on"):
        return sys.platform == "win32" and not args.no_window and not args.port
    return bool(getattr(sys, "frozen", False)) and sys.platform == "win32" and not args.no_window and not args.port


def _create_named_mutex():
    """返回 (handle, created, err)。create 失败时 handle 为 None。"""
    if sys.platform != "win32":
        return None, True, 0
    import ctypes
    from ctypes import wintypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateMutexW.restype = wintypes.HANDLE
    k32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
    handle = k32.CreateMutexW(None, False, _MUTEX_NAME)
    err = ctypes.get_last_error()
    if not handle:
        return None, False, err
    return handle, err != _ERROR_ALREADY_EXISTS, err


def _close_handle(handle) -> None:
    try:
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CloseHandle.restype = wintypes.BOOL
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        k32.CloseHandle(handle)
    except Exception:
        pass


def _process_exe_name(pid: int) -> str:
    if sys.platform != "win32" or pid <= 0:
        return ""
    try:
        import ctypes
        from ctypes import wintypes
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


def _find_app_window():
    """查找标题为「调试工具」且进程为 UltimateToolWeb.exe 的可见窗口（排除自身）。"""
    if sys.platform != "win32":
        return None
    try:
        import ctypes
        from ctypes import wintypes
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
                if buf.value != APP_TITLE:
                    return True
                pid = wintypes.DWORD(0)
                user32.GetWindowThreadProcessId(h, ctypes.byref(pid))
                if int(pid.value) != os.getpid() and _process_exe_name(int(pid.value)).lower() == "ultimatetoolweb.exe":
                    found.append(int(hwnd))
                    return False
            except Exception:
                pass
            return True

        cb = enum_proc(_cb)
        user32.EnumWindows(cb, 0)
        return found[0] if found else None
    except Exception:
        return None


def _focus_window(hwnd) -> bool:
    if sys.platform != "win32" or not hwnd:
        return False
    try:
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.ShowWindow.restype = wintypes.BOOL
        user32.IsIconic.argtypes = [wintypes.HWND]
        user32.IsIconic.restype = wintypes.BOOL
        user32.SetForegroundWindow.argtypes = [wintypes.HWND]
        user32.SetForegroundWindow.restype = wintypes.BOOL
        h = ctypes.c_void_p(int(hwnd))
        user32.ShowWindow(h, 9 if user32.IsIconic(h) else 5)  # SW_RESTORE / SW_SHOW
        if not user32.SetForegroundWindow(h):
            try:
                user32.SwitchToThisWindow.argtypes = [wintypes.HWND, wintypes.BOOL]
                user32.SwitchToThisWindow(h, True)
            except Exception:
                pass
        return True
    except Exception:
        return False


def _acquire_single_instance(wait_seconds: float = 5.0):
    """返回 (是否拿到互斥量, handle)。已有实例时尝试把它切到前台；
    若旧实例正在退出（例如静默升级后的重启），最多等待 wait_seconds 再放弃。"""
    deadline = time.time() + max(0.0, float(wait_seconds))
    while True:
        handle, created, _err = _create_named_mutex()
        if created:
            return True, handle
        if handle:
            _close_handle(handle)
        hwnd = _find_app_window()
        if hwnd:
            _focus_window(hwnd)
            return False, None
        if time.time() >= deadline:
            return False, None
        time.sleep(0.25)


# ---------------- WebView2 沙箱兼容 ----------------
_SANDBOX_ENV_MARKERS = (
    "SANDBOX_SESSION_VFS_ENABLED", "SANDBOX_CENTER_IPC_ADDRESS", "LSBOX_SHMEM_NAME",
    "KUBERNETES_SERVICE_HOST",
)


def _sandbox_env_override() -> bool | None:
    raw = (os.environ.get("UTW_WEBVIEW_NO_SANDBOX") or "").strip().lower()
    if raw in ("1", "true", "yes", "on"):
        return True
    if raw in ("0", "false", "no", "off"):
        return False
    return None


def _is_sandbox_env() -> bool:
    if any(os.environ.get(k) for k in _SANDBOX_ENV_MARKERS):
        return True
    return any(str(k).startswith("SANDBOX_") for k in os.environ.keys())


def _apply_sandbox_workaround() -> bool:
    """受限沙箱/虚拟化环境（如自动化会话的命令沙箱）里，WebView2 的 Chromium 沙箱子进程无法创建，
    表现为窗口空白且导航挂起。此时自动追加 --no-sandbox；普通桌面环境不设置（保持沙箱开启）。
    UTW_WEBVIEW_NO_SANDBOX=1/0 可显式强制开启/关闭（0 同时禁用自动检测）。"""
    override = _sandbox_env_override()
    if override is False:
        return False
    if override is None and not _is_sandbox_env():
        return False
    cur = (os.environ.get("WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS") or "").strip()
    if "--no-sandbox" not in cur.split():
        os.environ["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"] = (cur + " --no-sandbox").strip()
    return True


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _wait_health(url: str, timeout: float = 30.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(url + "api/health", timeout=1.5) as resp:
                if resp.status == 200:
                    return True
        except Exception:
            time.sleep(0.15)
    return False


def _shutdown_server(server, thread, timeout: float = 8.0) -> None:
    """停止 uvicorn（等待 lifespan 收尾）并兜底做一次数据库 checkpoint + 关闭。"""
    try:
        server.should_exit = True
    except Exception:
        pass
    if thread is not None:
        try:
            thread.join(timeout=timeout)
        except Exception:
            pass
    try:
        from app import db
        db.shutdown()
    except Exception:
        log.warning("退出清理数据库失败", exc_info=True)


def main() -> int:
    global _MUTEX_HANDLE
    parser = argparse.ArgumentParser(description="UltimateToolWeb 桌面版")
    parser.add_argument("--port", type=int, default=0, help="监听端口（0 表示自动选择）")
    parser.add_argument("--no-window", action="store_true", help="不打开桌面窗口，仅启动服务")
    args = parser.parse_args()

    _ensure_streams()

    try:
        from app import logging_conf
        from app.paths import APP_VERSION
        logging_conf.setup_logging()
    except Exception:
        APP_VERSION = ""

    # 单实例：已有窗口则激活后退出（仅冻结版桌面窗口；自动化/调试端口/指定端口时跳过）
    if _single_instance_active(args):
        acquired, handle = _acquire_single_instance()
        if not acquired:
            log.info("检测到已有实例在运行，已激活其窗口并退出")
            return 0
        _MUTEX_HANDLE = handle  # 进程存活期间保持互斥量句柄

    port = args.port or _free_port()
    url = f"http://127.0.0.1:{port}/"

    import uvicorn
    from main import app

    log_config = copy.deepcopy(uvicorn.config.LOGGING_CONFIG)
    for name, fmt in log_config.get("formatters", {}).items():
        fmt["use_colors"] = False
    config = uvicorn.Config(
        app,
        host="127.0.0.1",
        port=port,
        log_level="warning",
        access_log=False,
        log_config=log_config,
    )
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, name="uvicorn", daemon=True)
    thread.start()

    if not _wait_health(url):
        print("后端服务启动失败", file=sys.stderr)
        _shutdown_server(server, thread, 3.0)
        return 1

    log.info("桌面版 v%s 启动：%s（数据目录 %s）", APP_VERSION, url, _data_dir())
    print(f"{APP_TITLE} 已启动：{url}")

    if args.no_window:
        try:
            while thread.is_alive():
                thread.join(timeout=0.5)
        except KeyboardInterrupt:
            pass
        _shutdown_server(server, thread, 5.0)
        return 0

    try:
        import webview
    except Exception:  # 没装 pywebview 时退回系统浏览器
        webbrowser.open(url)
        try:
            while thread.is_alive():
                thread.join(timeout=0.5)
        except KeyboardInterrupt:
            pass
        _shutdown_server(server, thread, 5.0)
        return 0

    # 允许页面触发下载（导出 CSV/JSON/Markdown、配置备份、SFTP 文件保存等）。
    # pywebview 默认 ALLOW_DOWNLOADS=False 会直接取消 DownloadStarting，桌面版所有导出按钮将无声失效。
    try:
        webview.settings["ALLOW_DOWNLOADS"] = True
    except Exception:
        pass

    # 可选：通过环境变量开启 WebView2 远程调试端口（默认关闭，仅本机排障/自动化测试时设置）
    debug_port = (os.environ.get("UTW_WEBVIEW_DEBUG_PORT") or "").strip()
    if debug_port.isdigit() and 0 < int(debug_port) < 65536:
        try:
            webview.settings["REMOTE_DEBUGGING_PORT"] = int(debug_port)
        except Exception:
            pass

    # 受限沙箱环境自动禁用 Chromium 沙箱，避免 WebView2 白屏（普通桌面不触发）
    try:
        if _apply_sandbox_workaround():
            log.info("已为 WebView2 追加 --no-sandbox（受限环境或显式开关）")
    except Exception:
        pass

    webview.create_window(APP_TITLE, url, width=1320, height=840, min_size=(980, 640))
    try:
        icon = _icon_path()
        if icon:
            webview.start(icon=icon)
        else:
            webview.start()
    finally:
        _shutdown_server(server, thread)
        log.info("桌面窗口关闭，应用退出")
    return 0


def _icon_path() -> str | None:
    """窗口/任务栏图标：冻结态在 _MEIPASS/assets，源码态在工程 assets/。"""
    bases = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        bases.append(Path(meipass))
    bases.extend([ROOT.parent, ROOT])
    for base in bases:
        p = base / "assets" / "app.ico"
        if p.is_file():
            return str(p)
    return None


if __name__ == "__main__":
    raise SystemExit(main())
