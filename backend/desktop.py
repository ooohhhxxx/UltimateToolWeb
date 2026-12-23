# -*- coding: utf-8 -*-
"""桌面壳入口：后台启动 FastAPI 服务，用 pywebview 打开原生窗口。

用法：
    python desktop.py                 启动窗口
    python desktop.py --no-window     只启动服务并打印访问地址（浏览器打开）
    python desktop.py --port 8000     指定端口（默认随机空闲端口）

环境变量：
    UTW_WEBVIEW_DEBUG_PORT=9222       可选，开启 WebView2 远程调试端口（仅本机排障/自动化用）
    WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS  可选，透传给 WebView2 的浏览器参数
（检测到运行在受限沙箱环境时自动追加 --no-sandbox，避免 WebView2 白屏；普通桌面不启用）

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


def _ensure_streams() -> None:
    """窗口模式（PyInstaller console=False）下 stdout/stderr 为 None，
    uvicorn 配置日志时会调用 isatty() 导致启动崩溃，这里重定向到日志文件。"""
    if sys.stdout is not None and sys.stderr is not None:
        return
    stream = None
    try:
        try:
            from app.paths import data_dir as _app_data_dir
            data_dir = _app_data_dir()
        except Exception:
            base = os.environ.get("APPDATA") or str(Path.home())
            data_dir = Path(base) / "UltimateToolWeb"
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


_SANDBOX_ENV_MARKERS = ("SANDBOX_SESSION_VFS_ENABLED", "SANDBOX_CENTER_IPC_ADDRESS", "LSBOX_SHMEM_NAME")


def _apply_sandbox_workaround() -> bool:
    """受限沙箱/虚拟化环境（如自动化会话的命令沙箱）里，WebView2 的 Chromium 沙箱子进程无法创建，
    表现为窗口空白且导航挂起。此时自动追加 --no-sandbox；普通桌面环境不设置（保持沙箱开启）。
    如用户已显式设置 WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS，仅在其后补充缺省的 --no-sandbox。"""
    if not any(os.environ.get(k) for k in _SANDBOX_ENV_MARKERS):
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


def main() -> int:
    parser = argparse.ArgumentParser(description="UltimateToolWeb 桌面版")
    parser.add_argument("--port", type=int, default=0, help="监听端口（0 表示自动选择）")
    parser.add_argument("--no-window", action="store_true", help="不打开桌面窗口，仅启动服务")
    args = parser.parse_args()

    _ensure_streams()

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
        return 1

    print(f"{APP_TITLE} 已启动：{url}")

    if args.no_window:
        try:
            while thread.is_alive():
                thread.join(timeout=0.5)
        except KeyboardInterrupt:
            pass
        server.should_exit = True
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
        server.should_exit = True
        return 0

    # 允许页面触发下载（导出 CSV/JSON/Markdown、配置备份、SFTP 大文件保存等）。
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
        _apply_sandbox_workaround()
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
        server.should_exit = True
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
