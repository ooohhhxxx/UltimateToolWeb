# -*- coding: utf-8 -*-
"""静默自升级实测（v1.1.26）：安装版在虚拟桌面里通过本地 mock 更新源（v9.9.9，实际包为 v1.1.26 Setup）
完成 检查更新 → 下载（SHA256 校验）→ 静默安装（/SILENT /CLOSEAPPLICATIONS /RELAUNCH）→ 自动重启。

用法：python vdesk_upgrade_test.py
"""
from __future__ import annotations

import ctypes
import hashlib
import json
import os
import shutil
import sys
import threading
import time
import urllib.error
import urllib.request
from ctypes import wintypes
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from vdesk_app import PROCESS_INFORMATION, STARTUPINFOW, kernel32, user32

BASE = Path(__file__).resolve().parent
def _project_root(base: Path) -> Path:
    """兼容仓库 tests/ui 与工作区 shots/uitest 两种布局：向上找含 dist/ 的项目根（v1.1.26）。"""
    for cand in (base.parent.parent, base.parent.parent / "UltimateToolWeb"):
        if (cand / "dist").is_dir():
            return cand
    return base.parent.parent


ROOT = _project_root(BASE)
SETUP = ROOT / "dist" / "UltimateToolWeb-Setup.exe"
INSTALLED_EXE = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "Programs" / "UltimateToolWeb" / "UltimateToolWeb.exe"
DATA = BASE / "vdesk-upgrade-data"
PORT_CDP = 9338
MOCK_VERSION = "9.9.9"

kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
kernel32.WaitForSingleObject.restype = wintypes.DWORD
kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
kernel32.GetExitCodeProcess.restype = wintypes.BOOL
kernel32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
kernel32.TerminateProcess.restype = wintypes.BOOL
kernel32.OpenProcess.restype = wintypes.HANDLE
kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
kernel32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                                ctypes.POINTER(wintypes.DWORD)]
kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
kernel32.CloseHandle.restype = wintypes.BOOL
psapi = ctypes.WinDLL("psapi", use_last_error=True)
psapi.EnumProcesses.argtypes = [ctypes.POINTER(wintypes.DWORD), wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
psapi.EnumProcesses.restype = wintypes.BOOL


def sign_mock_manifest(m: dict) -> dict:
    """v1.1.26 起客户端严格校验更新清单 Ed25519 签名：升级专项的本地 mock 清单必须用发布机私钥签名。
    私钥位于 <project>/.keys/update_ed25519.key（仅发布机本地保存，不入库）；缺失时直接终止并提示。"""
    key = SETUP.parent.parent / ".keys" / "update_ed25519.key"
    backend = SETUP.parent.parent / "backend"
    if not key.is_file():
        raise SystemExit(f"缺少更新签名私钥 {key}：v1.1.26 起升级专项需要真实私钥为 mock 清单签名")
    if str(backend) not in sys.path:
        sys.path.insert(0, str(backend))
    from app.services import update_sig

    return update_sig.sign_manifest(m, key.read_bytes())


def pid_exe(pid: int) -> str:
    h = kernel32.OpenProcess(0x1000, False, int(pid))
    if not h:
        return ""
    try:
        size = wintypes.DWORD(1024)
        buf = ctypes.create_unicode_buffer(1024)
        if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
            return buf.value
    finally:
        kernel32.CloseHandle(h)
    return ""


def pids_for_exe(exe: Path) -> list[int]:
    target = os.path.normcase(str(exe))
    arr = (wintypes.DWORD * 4096)()
    needed = wintypes.DWORD()
    if not psapi.EnumProcesses(arr, ctypes.sizeof(arr), ctypes.byref(needed)):
        return []
    n = needed.value // ctypes.sizeof(wintypes.DWORD)
    out: list[int] = []
    for i in range(n):
        pid = int(arr[i])
        if pid and os.path.normcase(pid_exe(pid)) == target:
            out.append(pid)
    return out


def api(base: str, path: str, body=None, timeout: float = 15.0):
    data = None if body is None else json.dumps(body).encode("utf-8")
    req = urllib.request.Request(base + path, data=data, headers={"Content-Type": "application/json"},
                                 method="POST" if body is not None else "GET")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def page_base_from_cdp(port: int, timeout: float = 45.0) -> str | None:
    end = time.time() + timeout
    while time.time() < end:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/list", timeout=2) as r:
                ts = json.load(r)
            for t in ts:
                u = str(t.get("url") or "")
                if t.get("type") == "page" and u.startswith("http://127.0.0.1"):
                    return u.rstrip("/") + "/"
        except Exception:
            pass
        time.sleep(0.4)
    return None


def health_ready(base: str, timeout: float = 20.0) -> dict | None:
    end = time.time() + timeout
    while time.time() < end:
        try:
            return api(base, "api/health", timeout=3)
        except Exception:
            time.sleep(0.3)
    return None


def wait_state(base: str, pred, timeout: float) -> dict:
    end = time.time() + timeout
    st = {}
    while time.time() < end:
        st = api(base, "api/update/status", timeout=5)
        if pred(st):
            return st
        time.sleep(0.2)
    return st


def main() -> int:
    results: list[tuple[str, bool, str]] = []

    def check(name: str, cond: bool, detail: str = "") -> None:
        results.append((name, bool(cond), detail))
        print(("PASS | " if cond else "FAIL | ") + name + (f" | {detail}" if detail else ""), flush=True)

    if not SETUP.is_file() or not INSTALLED_EXE.is_file():
        print(f"缺少安装包或安装版：setup={SETUP} installed={INSTALLED_EXE}", flush=True)
        return 2

    payload = SETUP.read_bytes()
    sha = hashlib.sha256(payload).hexdigest()
    manifest = {
        "version": MOCK_VERSION,
        "date": "2026-12-24",
        "notes": "静默升级自动化测试包（实际内容为 v1.1.26 安装包）",
        "size": len(payload),
        "sha256": sha,
        "url": "",  # 启动 HTTP 后回填
        "mirrors": [],
    }

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            if self.path.startswith("/version.json"):
                body = json.dumps(manifest, ensure_ascii=False).encode("utf-8")
            elif self.path.startswith("/UltimateToolWeb-Setup.exe"):
                body = payload
            else:
                self.send_response(404)
                self.end_headers()
                return
            rng = self.headers.get("Range")
            start = 0
            if rng and self.path.startswith("/UltimateToolWeb-Setup.exe"):
                try:
                    start = int(rng.split("=")[1].split("-")[0])
                except Exception:
                    start = 0
            part = body[start:]
            if start > 0:
                self.send_response(206)
                self.send_header("Content-Range", f"bytes {start}-{len(body) - 1}/{len(body)}")
            else:
                self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream" if start or self.path.startswith("/Ultimate") else "application/json")
            self.send_header("Content-Length", str(len(part)))
            self.end_headers()
            try:
                self.wfile.write(part)
            except Exception:
                pass

        def log_message(self, *args):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    http_port = srv.server_address[1]
    base_url = f"http://127.0.0.1:{http_port}"
    manifest["url"] = f"{base_url}/UltimateToolWeb-Setup.exe"
    manifest["mirrors"] = [{"name": "local-mock", "url": manifest["url"]}]
    manifest = sign_mock_manifest(manifest)  # v1.1.26：mock 清单也要带真实 Ed25519 签名
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    shutil.rmtree(DATA, ignore_errors=True)
    DATA.mkdir(parents=True)

    kernel32.SetEnvironmentVariableW("UTW_DATA_DIR", str(DATA))
    kernel32.SetEnvironmentVariableW("UTW_WEBVIEW_DEBUG_PORT", str(PORT_CDP))
    kernel32.SetEnvironmentVariableW("UTW_UPDATE_FEED", f"{base_url}/version.json")
    kernel32.SetEnvironmentVariableW("UTW_SINGLE_INSTANCE", None)

    desk_name = f"UTWUpgrade_{os.getpid()}"
    hdesk = user32.CreateDesktopW(desk_name, None, None, 0, 0x000F01FF, None)
    if not hdesk:
        print("CreateDesktop failed", ctypes.get_last_error(), flush=True)
        return 2

    pi = PROCESS_INFORMATION()
    old_pid = 0
    try:
        si = STARTUPINFOW()
        si.cb = ctypes.sizeof(si)
        si.lpDesktop = desk_name
        cmd = ctypes.create_unicode_buffer(f'"{INSTALLED_EXE}"')
        if not kernel32.CreateProcessW(str(INSTALLED_EXE), cmd, None, None, False, 0, None, None,
                                       ctypes.byref(si), ctypes.byref(pi)):
            check("启动安装版窗口", False, f"CreateProcess 失败 code={ctypes.get_last_error()}")
            return 1
        old_pid = int(pi.dwProcessId)
        base = page_base_from_cdp(PORT_CDP, 45.0)
        h = health_ready(base or "", 15.0) if base else None
        # 升级前本机安装版是「上一发布版」（首次验证）或已是当前版（重复验证）都算正常
        _p = [int(x) for x in "1.1.26".split(".")]
        PREV_VERSION = ".".join(str(x) for x in _p[:2] + [_p[2] - 1])
        check(f"安装版（v{PREV_VERSION} 或 v1.1.26）启动并响应", bool(base) and bool(h) and h.get("version") in (PREV_VERSION, "1.1.26"),
              f"pid={old_pid} base={base} health={h}")

        # 写入一个可识别的设置，升级后应保留
        api(base, "api/settings", {"serialHistory": ["UPGRADE_MARKER_V115"]})

        # 1) 检查更新（本地 mock 源 → 发现 9.9.9）
        api(base, "api/update/check", {})
        st = wait_state(base, lambda s: s.get("state") not in ("checking",), 20.0)
        check("检查更新发现新版本 v9.9.9", st.get("state") == "available" and st.get("latest_version") == MOCK_VERSION,
              f"state={st.get('state')} msg={st.get('message')}")

        # 2) 下载（校验 SHA256 与大小）
        api(base, "api/update/download", {})
        st = wait_state(base, lambda s: s.get("state") not in ("downloading", "available"), 90.0)
        ready = st.get("state") == "ready" and os.path.exists(str(st.get("file") or ""))
        fsize = os.path.getsize(st["file"]) if ready else 0
        check("下载更新包并通过 SHA256 校验", ready and fsize == len(payload) and st.get("sha256") == sha,
              f"state={st.get('state')} size={fsize}/{len(payload)} file={st.get('file')}")

        # 3) 静默安装
        r = api(base, "api/update/install", {})
        check("点击安装后进入静默安装状态", r.get("state") == "installing" and "静默" in str(r.get("message")),
              f"state={r.get('state')} msg={r.get('message')}")

        # 4) 旧进程退出（安装器 /CLOSEAPPLICATIONS）
        wait_ms = kernel32.WaitForSingleObject(pi.hProcess, 90000)
        code = wintypes.DWORD(0xFFFFFFFF)
        kernel32.GetExitCodeProcess(pi.hProcess, ctypes.byref(code))
        check("旧实例在安装时自动关闭", wait_ms == 0, f"exit_code={int(code.value)} wait={wait_ms}")

        # 5) 等待新实例启动（/RELAUNCH）并响应
        new_pids: list[int] = []
        end = time.time() + 90
        while time.time() < end:
            found = [p for p in pids_for_exe(INSTALLED_EXE) if p != old_pid]
            if found:
                new_pids = found
                break
            time.sleep(0.3)
        new_base = page_base_from_cdp(PORT_CDP, 45.0) if new_pids else None
        h2 = health_ready(new_base or "", 20.0) if new_base else None
        check("安装完成后应用自动重启（新进程）", bool(new_pids) and bool(new_base) and bool(h2),
              f"old={old_pid} new={new_pids} new_base={new_base} health={h2}")

        # 6) 数据保留
        if new_base and h2:
            s_after = api(new_base, "api/settings", timeout=5)
            check("升级后原有设置保留", s_after.get("serialHistory") == ["UPGRADE_MARKER_V115"],
                  f"serialHistory={s_after.get('serialHistory')}")
            check("重启后版本健康检查正常", h2.get("version") == "1.1.26", f"version={h2.get('version')}")

        # 7) 日志与升级日志
        app_log = (DATA / "ultimatetool_web.log").read_text(encoding="utf-8", errors="replace") if (DATA / "ultimatetool_web.log").exists() else ""
        up_log_path = DATA / "upgrade.log"
        up_log = up_log_path.read_text(encoding="utf-8", errors="replace") if up_log_path.exists() else ""
        check("应用日志记录了静默安装参数", "已启动静默安装程序" in app_log and "/SILENT" in app_log and "/CLOSEAPPLICATIONS" in app_log,
              "\n".join([l for l in app_log.splitlines() if "安装" in l or "/SILENT" in l])[:240])
        check("旧实例优雅退出并完成数据库 checkpoint", "数据库已 checkpoint 并关闭" in app_log, "")
        # 旧实例记录升级前版本的启动、新实例记录 v1.1.26 的启动（重复验证时两者都是当前版）
        n_new, n_old = app_log.count("后端启动 v1.1.26"), app_log.count(f"后端启动 v{PREV_VERSION}")
        check("新实例以 v1.1.26 完成启动", n_new >= 1 and n_old + n_new >= 2, f"new={n_new} old={n_old}")
        ok_up = up_log_path.exists() and len(up_log) > 200 and ("Installation process succeeded" in up_log or "successfully" in up_log.lower())
        check("Inno Setup 升级日志成功", ok_up, f"size={len(up_log)} tail={up_log.strip().splitlines()[-1][-100:] if up_log.strip() else ''}")
    finally:
        for p in pids_for_exe(INSTALLED_EXE):
            h = kernel32.OpenProcess(0x0001, False, p)
            if h:
                kernel32.TerminateProcess(h, 1)
                kernel32.CloseHandle(h)
        try:
            kernel32.CloseHandle(pi.hProcess)
            kernel32.CloseHandle(pi.hThread)
        except Exception:
            pass
        try:
            user32.CloseDesktop(hdesk)
        except Exception:
            pass
        srv.shutdown()
        srv.server_close()
        # 保留日志副本供查看
        for name in ("ultimatetool_web.log", "upgrade.log"):
            src = DATA / name
            if src.exists():
                try:
                    shutil.copyfile(src, BASE / ("upgrade-test-" + name))
                except Exception:
                    pass

    failed = [r for r in results if not r[1]]
    print(f"SUMMARY: {len(results) - len(failed)}/{len(results)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
