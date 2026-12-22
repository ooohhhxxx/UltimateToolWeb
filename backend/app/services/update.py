# -*- coding: utf-8 -*-
"""在线更新：检查 version.json → 下载安装包（多镜像 + SHA256 校验）→ 启动安装程序。

契约对齐 v1.1.9：
状态对象 {"state", "local_version", "latest_version", "progress", "message", "notes",
          "size", "sha256", "file", "mirrors": [url, ...]}
state ∈ idle / checking / uptodate / available / downloading / ready / installing / error
"""
from __future__ import annotations

import hashlib
import os
import queue
import re
import subprocess
import sys
import threading
import time

from ..paths import APP_VERSION, FROZEN, data_dir

DEFAULT_FEEDS = [
    "https://gitee.com/ooohhhxxx/tool-site-mirror/raw/main/version.json",
    "https://ooohhhxxx.github.io/tool-site-web/version.json",
    "https://ooohhhxxx.github.io/tool-site-mirror/version.json",
]
MIRRORS = [
    "https://gitee.com/ooohhhxxx/tool-site-mirror/releases/download/latest/UltimateToolWeb-Setup.exe",
    "https://gitee.com/ooohhhxxx/tool-site-mirror/releases/download/v1.1.13/UltimateToolWeb-Setup.exe",
    "https://ooohhhxxx.github.io/tool-site-mirror/UltimateToolWeb-Setup.exe",
]
DEFAULT_NOTES = "v1.1.13：数据统一迁移到 SQLite（设置/连接记录/知识库/场景/HTTP 历史/运行记录/审计日志），写入不再整文件重写（HTTP 历史 6.9ms→0.3ms、设置保存 7.0ms→0.8ms、审计写入 70.5ms→0.3ms），旧 JSON/JSONL 自动导入并保留备份；桌面壳支持 UTW_WEBVIEW_DEBUG_PORT 远程调试。"
# 安装包大小 / SHA256 以线上 version.json 清单为准（每次构建字节都可能不同，不在源码里写死，
# 避免出现源码常量与实际发布包不一致；这两个默认值仅用于尚未成功拉取清单前的占位展示）。
DEFAULT_SIZE = 0
DEFAULT_SHA256 = ""
CHECK_TIMEOUT = 5.0
BUSY_STATES = ("checking", "downloading", "installing")


def _ver_tuple(v: str) -> tuple[int, ...]:
    nums = re.findall(r"\d+", str(v or ""))
    if not nums:
        return (0, 0, 0)
    parts = [int(x) for x in nums[:4]]
    while len(parts) < 3:
        parts.append(0)
    return tuple(parts)


def _is_newer(latest: str, current: str) -> bool:
    return _ver_tuple(latest) > _ver_tuple(current)


def _fetch_json(url: str, timeout: float = CHECK_TIMEOUT) -> dict:
    """抓取 version.json；独立函数便于测试替换。连接超时单独收紧，避免不可达源长时间卡住。"""
    import httpx

    r = httpx.get(url, timeout=httpx.Timeout(timeout, connect=min(2.5, timeout)), follow_redirects=True,
                  headers={"User-Agent": "UltimateToolWeb-Updater", "Cache-Control": "no-cache"})
    r.raise_for_status()
    data = r.json()
    if not isinstance(data, dict):
        raise ValueError("version.json 格式不正确")
    return data


def _download_file(url: str, dest: str, on_progress=None, timeout: float = 30.0) -> None:
    """流式下载到 dest（独立函数便于测试替换）。"""
    import httpx

    with httpx.Client(timeout=httpx.Timeout(timeout, connect=15.0), follow_redirects=True,
                      headers={"User-Agent": "UltimateToolWeb-Updater"}) as client:
        with client.stream("GET", url) as resp:
            resp.raise_for_status()
            total = int(resp.headers.get("content-length") or 0)
            done = 0
            with open(dest, "wb") as f:
                for chunk in resp.iter_bytes(64 * 1024):
                    if not chunk:
                        continue
                    f.write(chunk)
                    done += len(chunk)
                    if on_progress:
                        on_progress(done, total)


def _sha256_of(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 256), b""):
            h.update(chunk)
    return h.hexdigest()


def _launch_installer(path: str) -> bool:
    if sys.platform == "win32":
        flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        subprocess.Popen([path], creationflags=flags, close_fds=True)
    else:
        subprocess.Popen([path], start_new_session=True)
    return True


class UpdateManager:
    def __init__(self):
        self._lock = threading.RLock()
        self._state: dict = {
            "state": "uptodate",
            "local_version": APP_VERSION,
            "latest_version": APP_VERSION,
            "progress": 0,
            "message": f"已是最新版本 v{APP_VERSION}",
            "notes": DEFAULT_NOTES,
            "size": DEFAULT_SIZE,
            "sha256": DEFAULT_SHA256,
            "file": "",
            "mirrors": list(MIRRORS),
        }
        self._manifest: dict | None = None
        self._installer_path: str = ""
        self._feeds: list[str] = []
        self._thread: threading.Thread | None = None

    def _snap(self) -> dict:
        with self._lock:
            return dict(self._state)

    def _set(self, **kw) -> None:
        with self._lock:
            self._state.update(kw)

    def feeds(self) -> list[str]:
        env = os.environ.get("UTW_UPDATE_FEED", "").strip()
        urls = [u.strip() for u in env.split(",") if u.strip()] if env else list(DEFAULT_FEEDS)
        return urls

    def status(self) -> dict:
        return self._snap()

    # ---------------- 检查更新 ----------------
    def check(self) -> dict:
        with self._lock:
            if self._state.get("state") in BUSY_STATES:
                return dict(self._state)
            self._state.update({"state": "checking", "progress": 0, "message": "正在检查更新…"})
            snap = dict(self._state)
        t = threading.Thread(target=self._check_worker, name="update-check", daemon=True)
        self._thread = t
        t.start()
        return snap

    def _check_worker(self) -> None:
        """并发探测所有更新源，采用第一个成功返回的清单；全部失败才报错。"""
        feeds = self.feeds()
        if not feeds:
            self._set(state="error", progress=0, message="检查更新失败：未配置更新源（可稍后重试）")
            return
        result: "queue.Queue" = queue.Queue()

        def probe(url: str) -> None:
            try:
                result.put(("ok", url, _fetch_json(url)))
            except Exception as e:  # noqa: BLE001
                result.put(("err", url, str(e) or e.__class__.__name__))

        for url in feeds:
            threading.Thread(target=probe, args=(url,), name="update-probe", daemon=True).start()
        last_err = ""
        for _ in feeds:
            try:
                kind, _url, payload = result.get(timeout=CHECK_TIMEOUT + 1.0)
            except queue.Empty:
                last_err = last_err or "请求超时"
                break
            if kind == "ok":
                try:
                    self._apply_manifest(payload)
                    return
                except Exception as e:  # noqa: BLE001
                    last_err = str(e) or e.__class__.__name__
            else:
                last_err = payload
        self._set(state="error", progress=0,
                  message=f"检查更新失败：{last_err or '无法访问更新服务器'}（可稍后重试）")

    def _apply_manifest(self, manifest: dict) -> None:
        latest = str(manifest.get("version") or "").strip()
        if not latest:
            raise ValueError("version.json 缺少版本号")
        mirrors_raw = manifest.get("mirrors") or []
        mirrors: list[str] = []
        for m in mirrors_raw:
            if isinstance(m, dict) and m.get("url"):
                mirrors.append(str(m["url"]))
            elif isinstance(m, str):
                mirrors.append(m)
        if manifest.get("url") and str(manifest["url"]) not in mirrors:
            mirrors.insert(0, str(manifest["url"]))
        if not mirrors:
            mirrors = list(MIRRORS)
        notes = str(manifest.get("notes") or "")
        size = int(manifest.get("size") or 0)
        sha256 = str(manifest.get("sha256") or "")
        self._manifest = manifest
        if _is_newer(latest, APP_VERSION):
            self._set(state="available", latest_version=latest, progress=0,
                      message=f"发现新版本 v{latest}", notes=notes, size=size, sha256=sha256,
                      file="", mirrors=mirrors)
        else:
            self._set(state="uptodate", latest_version=latest, progress=0,
                      message=f"已是最新版本 v{APP_VERSION}", notes=notes or DEFAULT_NOTES,
                      size=size or DEFAULT_SIZE, sha256=sha256 or DEFAULT_SHA256,
                      file="", mirrors=mirrors)

    # ---------------- 下载 ----------------
    def download(self) -> dict:
        with self._lock:
            st = dict(self._state)
            if st.get("state") in ("checking", "downloading", "installing"):
                return st
            if st.get("state") != "available":
                self._state.update({"state": "error", "message": "没有可用的更新包，请先检查更新"})
                return dict(self._state)
            self._state.update({"state": "downloading", "progress": 0, "message": "正在下载更新…"})
            snap = dict(self._state)
        t = threading.Thread(target=self._download_worker, name="update-download", daemon=True)
        self._thread = t
        t.start()
        return snap

    def _download_worker(self) -> None:
        st = self._snap()
        mirrors = list(st.get("mirrors") or [])
        expect_sha = str(st.get("sha256") or "")
        upd_dir = data_dir() / "updates"
        try:
            upd_dir.mkdir(parents=True, exist_ok=True)
        except Exception:
            pass
        dest = str(upd_dir / "UltimateToolWeb-Setup.exe")
        last_err = ""
        for url in mirrors:
            try:
                def prog(done, total):
                    tot = total or int(st.get("size") or 0)
                    pct = int(done * 100 / tot) if tot else 0
                    self._set(progress=max(0, min(99, pct)))
                _download_file(url, dest, on_progress=prog)
                if expect_sha:
                    got = _sha256_of(dest)
                    if got.lower() != expect_sha.lower():
                        raise ValueError("安装包 SHA256 校验失败")
                self._installer_path = dest
                self._set(state="ready", progress=100, message="下载完成，可以安装", file=dest)
                return
            except Exception as e:  # noqa: BLE001
                last_err = str(e) or e.__class__.__name__
                try:
                    if os.path.exists(dest):
                        os.remove(dest)
                except OSError:
                    pass
        self._set(state="error", progress=0, message=f"下载失败：{last_err or '所有镜像均不可用'}")

    # ---------------- 安装 ----------------
    def install(self) -> dict:
        with self._lock:
            st = dict(self._state)
            if st.get("state") in ("checking", "downloading", "installing"):
                return st
            path = self._installer_path or str(st.get("file") or "")
            if st.get("state") != "ready" or not path or not os.path.exists(path):
                self._state.update({"state": "error", "message": "没有可用的安装包，请先下载更新"})
                return dict(self._state)
            self._state.update({"state": "installing", "message": "正在启动安装程序…"})
        try:
            _launch_installer(path)
        except Exception as e:  # noqa: BLE001
            self._set(state="error", message=f"启动安装程序失败：{e}")
            return self._snap()
        self._set(message="安装程序已启动，请按提示完成安装")
        return self._snap()


manager = UpdateManager()


def status() -> dict:
    return manager.status()


def check() -> dict:
    return manager.check()


def download() -> dict:
    return manager.download()


def install() -> dict:
    return manager.install()
