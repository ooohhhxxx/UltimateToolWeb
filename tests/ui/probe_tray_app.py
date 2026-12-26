# -*- coding: utf-8 -*-
"""托盘功能实测：关闭到托盘 / 托盘点击恢复 / 单实例唤醒隐藏窗口 / 托盘菜单退出 / WAL 清理。"""
import ctypes
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.request
from ctypes import wintypes
from pathlib import Path

ROOT = Path(__file__).resolve().parent
def _project_root(base: Path) -> Path:
    """兼容仓库 tests/ui 与工作区 shots/uitest 两种布局：向上找含 dist/ 的项目根（v1.1.22）。"""
    for cand in (base.parent.parent, base.parent.parent / "UltimateToolWeb"):
        if (cand / "dist").is_dir():
            return cand
    return base.parent.parent


WS = _project_root(ROOT)
EXE = WS / "dist/UltimateToolWeb/UltimateToolWeb.exe"
DATA = ROOT / "probe-tray-app"

u = ctypes.WinDLL("user32", use_last_error=True)
EP = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
u.EnumWindows.argtypes = [EP, wintypes.LPARAM]
u.EnumWindows.restype = wintypes.BOOL
u.IsWindowVisible.argtypes = [wintypes.HWND]
u.IsWindowVisible.restype = wintypes.BOOL
u.GetWindowTextLengthW.argtypes = [wintypes.HWND]
u.GetWindowTextLengthW.restype = ctypes.c_int
u.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
u.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
u.GetWindowRect.restype = wintypes.BOOL
u.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
u.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
u.PostMessageW.restype = wintypes.BOOL
u.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
u.FindWindowW.restype = wintypes.HWND


def find_main():
    rows = []

    def cb(h, lp):
        if u.IsWindowVisible(h):
            n = u.GetWindowTextLengthW(h)
            if n:
                b = ctypes.create_unicode_buffer(n + 1)
                u.GetWindowTextW(h, b, n + 1)
                if b.value == "调试工具":
                    r = wintypes.RECT()
                    u.GetWindowRect(h, ctypes.byref(r))
                    if r.right - r.left > 500:
                        pid = wintypes.DWORD()
                        u.GetWindowThreadProcessId(h, ctypes.byref(pid))
                        rows.append((int(h), int(pid.value)))
        return True

    u.EnumWindows(EP(cb), 0)
    return rows


def find_tray():
    return int(u.FindWindowW("UltimateToolWebTrayWindow", None) or 0)


def main():
    results = []

    def check(name, ok, detail=""):
        results.append((name, bool(ok), detail))
        print(("OK   " if ok else "FAIL ") + name + (" | " + str(detail) if detail else ""), flush=True)

    shutil.rmtree(DATA, ignore_errors=True)
    DATA.mkdir(parents=True)
    env = dict(os.environ, UTW_DATA_DIR=str(DATA), UTW_SINGLE_INSTANCE="1")
    p = subprocess.Popen([str(EXE)], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = None
    hwnd = 0
    try:
        for _ in range(80):
            time.sleep(0.25)
            log = DATA / "ultimatetool_web.log"
            if log.exists():
                m = re.findall(r"http://127\.0\.0\.1:\d+/", log.read_text(encoding="utf-8", errors="ignore"))
                if m:
                    base = m[-1]
            wins = find_main()
            if wins and base:
                hwnd = wins[0][0]
                break
        check("便携版 v1.1.22 启动并出现主窗口", bool(hwnd and base), f"hwnd={hwnd} base={base}")

        def api(path, body=None):
            data = None if body is None else json.dumps(body).encode()
            req = urllib.request.Request(base + path, data=data,
                                         headers={"Content-Type": "application/json"},
                                         method="POST" if body is not None else "GET")
            with urllib.request.urlopen(req, timeout=8) as r:
                return json.loads(r.read().decode())

        check("健康检查版本 1.1.22", api("api/health").get("version") == "1.1.22", api("api/health"))
        api("api/settings", {"closeAction": "最小化到托盘"})
        time.sleep(0.5)
        check("设置 closeAction=最小化到托盘 已保存", api("api/settings").get("closeAction") == "最小化到托盘")

        # 1) 关闭 -> 隐藏到托盘
        u.PostMessageW(ctypes.c_void_p(hwnd), 0x0010, 0, 0)
        time.sleep(1.8)
        tray = find_tray()
        check("关闭窗口后进程存活且主窗口隐藏", p.poll() is None and not u.IsWindowVisible(ctypes.c_void_p(hwnd)),
              f"alive={p.poll() is None} tray_hwnd={hex(tray)}")
        check("已创建托盘窗口/托盘图标", tray != 0 and not find_main(), f"visible_main={find_main()}")
        log_text = (DATA / "ultimatetool_web.log").read_text(encoding="utf-8", errors="ignore")
        check("日志记录最小化到托盘", "窗口已最小化到系统托盘" in log_text)

        # 2) 重复启动单实例 -> 唤醒托盘中的已有窗口
        p2 = subprocess.run([str(EXE)], env=env, timeout=20, capture_output=True)
        time.sleep(1.0)
        check("重复启动被单实例拦截并正常退出", p2.returncode == 0, f"rc={p2.returncode}")
        check("重复启动唤醒托盘中的窗口（无需再点托盘）", bool(find_main()) and p.poll() is None,
              f"main={find_main()} alive={p.poll() is None}")
        log_text = (DATA / "ultimatetool_web.log").read_text(encoding="utf-8", errors="ignore")
        check("第二个实例日志记录激活已有窗口", "检测到已有实例在运行，已激活其窗口并退出" in log_text)

        # 3) 关闭到托盘后模拟托盘左键单击恢复
        u.PostMessageW(ctypes.c_void_p(hwnd), 0x0010, 0, 0)
        time.sleep(1.8)
        tray = find_tray()
        check("再次关闭到托盘", p.poll() is None and not u.IsWindowVisible(ctypes.c_void_p(hwnd)) and tray != 0)
        u.PostMessageW(ctypes.c_void_p(tray), 0x8001, 0, 0x0202)  # WM_TRAYICON / WM_LBUTTONUP
        time.sleep(1.2)
        check("托盘左键单击恢复主窗口", u.IsWindowVisible(ctypes.c_void_p(hwnd)) is not None and
              any(w[0] == hwnd for w in find_main()))

        # 4) 关闭到托盘后通过托盘菜单「退出程序」
        u.PostMessageW(ctypes.c_void_p(hwnd), 0x0010, 0, 0)
        time.sleep(1.8)
        tray = find_tray()
        u.PostMessageW(ctypes.c_void_p(tray), 0x0111, 2, 0)  # WM_COMMAND id=2
        code = None
        for _ in range(30):
            time.sleep(0.5)
            if p.poll() is not None:
                code = p.poll()
                break
        check("托盘菜单「退出程序」正常退出（退出码 0）", code == 0, f"code={code}")
        wal = DATA / "data.sqlite3-wal"
        check("托盘退出后 WAL 已清理", (not wal.exists()) or wal.stat().st_size == 0,
              f"wal_exists={wal.exists()} size={wal.stat().st_size if wal.exists() else 0}")

        # 5) 直接退出模式：点关闭直接退出
        env2 = dict(env)
        p3 = subprocess.Popen([str(EXE)], env=env2, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        base2 = None
        hwnd2 = 0
        for _ in range(80):
            time.sleep(0.25)
            log = DATA / "ultimatetool_web.log"
            m = re.findall(r"http://127\.0\.0\.1:\d+/", log.read_text(encoding="utf-8", errors="ignore"))
            if m:
                base2 = m[-1]
            wins = find_main()
            if wins and base2:
                hwnd2 = wins[0][0]
                break
        req = urllib.request.Request(base2 + "api/settings", data=json.dumps({"closeAction": "直接退出"}).encode(),
                                     headers={"Content-Type": "application/json"}, method="POST")
        urllib.request.urlopen(req, timeout=8).read()
        time.sleep(0.4)
        u.PostMessageW(ctypes.c_void_p(hwnd2), 0x0010, 0, 0)
        code3 = None
        for _ in range(24):
            time.sleep(0.5)
            if p3.poll() is not None:
                code3 = p3.poll()
                break
        check("「直接退出」模式关闭窗口直接退出（退出码 0）", code3 == 0, f"code={code3}")
    finally:
        for proc in (locals().get("p"), locals().get("p3")):
            if proc is not None and proc.poll() is None:
                proc.kill()
        try:
            p.wait(timeout=5)
        except Exception:
            pass
    passed = sum(1 for _, ok, _ in results if ok)
    print(f"\nTRAY_PROBE: {passed}/{len(results)} passed", flush=True)
    if passed != len(results):
        sys.exit(1)


if __name__ == "__main__":
    main()
