# -*- coding: utf-8 -*-
"""在线更新：检查 version.json → 下载安装包（多镜像 + SHA256 校验）→ 启动安装程序。

状态机：idle → checking → uptodate / available → downloading → ready → installing / error
"""
from __future__ import annotations

import hashlib
import os
import re
import subprocess
import sys
import threading
import time

from ..contract import fail, ok
from ..paths import APP_VERSION, FROZEN, data_dir

# version.json 候选地址（国内镜像优先，失败自动换源）
DEFAULT_FEEDS = [
    "https://gitee.com/ooohhhxxx/tool-site-web/raw/master/version.json",
    "https://ooohhhxxx.github.io/tool-site-web/version.json",
    "https://ooohhhxxx.github.io/tool-site-mirror/version.json",
]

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


def _fetch_json(url: str, timeout: float = 10.0) -> dict:
    """抓取 version.json；独立函数便于测试替换。"""
    import httpx

    r = httpx.get(url, timeout=timeout, follow_redirects=True,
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
    """启动安装程序（独立函数便于测试替换）。"""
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
            "state": "idle",
            "message": "",
            "current_version": APP_VERSION,
            "local_version": APP_VERSION,
            "latest_version": "",
            "size": 0,
            "progress": 0,
            "notes": "",
            "date": "",
            "feed": "",
            "sha256": "",
        }
        self._urls: list[str] = []
        self._installer_path: str = ""

    # ---------------- 对外 ----------------
    def status(self) -> dict:
        with self._lock:
            return ok(**self._state)

    def feeds(self) -> list[str]:
        env = os.environ.get("UTW_UPDATE_FEED", "").strip()
        urls = [u for u in env.split(",") if u.strip()] if env else []
        urls += [u for u in DEFAULT_FEEDS if u not in urls]
        return urls

    def _set(self, **kw) -> None:
        with self._lock:
            self._state.update(kw)

    def check(self) -> dict:
        with self._lock:
            if self._state["state"] in BUSY_STATES:
                return ok(**self._state)
            self._state.update(state="checking", message="正在检查更新…", progress=0)
            st = dict(self._state)
        threading.Thread(target=self._do_check, name="update-check", daemon=True).start()
        return ok(**st)

    def download(self) -> dict:
        with self._lock:
            if self._state["state"] in ("downloading", "installing"):
                return ok(**self._state)
            if self._state["state"] != "available":
                return ok(**self._state)
            self._state.update(state="downloading", message="开始下载更新…", progress=0)
            st = dict(self._state)
        threading.Thread(target=self._do_download, name="update-download", daemon=True).start()
        return ok(**st)

    def install(self) -> dict:
        with self._lock:
            if self._state["state"] != "ready" or not self._installer_path or not os.path.isfile(self._installer_path):
                self._state.update(state="error", message="安装包尚未就绪，请先检查并下载更新")
                return ok(**self._state)
            path = self._installer_path
            self._state.update(state="installing", message="正在启动安装程序…")
        try:
            _launch_installer(path)
        except Exception as e:  # noqa: BLE001
            self._set(state="error", message=f"启动安装程序失败：{e}")
            return ok(**self._state)
        self._set(message="安装程序已启动，本工具即将关闭")
        if FROZEN and not os.environ.get("UTW_NO_EXIT"):
            threading.Thread(target=self._exit_later, name="update-exit", daemon=True).start()
        return ok(**self._state)

    @staticmethod
    def _exit_later() -> None:
        time.sleep(2.0)
        os._exit(0)

    # ---------------- 内部 ----------------
    def _do_check(self) -> None:
        err = ""
        for url in self.feeds():
            try:
                data = _fetch_json(url)
                latest = str(data.get("version") or "").strip()
                if not latest:
                    raise ValueError("version.json 缺少 version 字段")
                urls = []
                if data.get("url"):
                    urls.append(str(data["url"]))
                for m in data.get("mirrors") or []:
                    if isinstance(m, dict) and m.get("url") and str(m["url"]) not in urls:
                        urls.append(str(m["url"]))
                size = 0
                try:
                    size = int(data.get("size") or 0)
                except (TypeError, ValueError):
                    size = 0
                with self._lock:
                    self._urls = urls
                    cur = self._state["current_version"]
                    newer = _is_newer(latest, cur)
                    self._state.update(
                        state="available" if newer else "uptodate",
                        current_version=cur, local_version=cur,
                        latest_version=latest,
                        size=size,
                        notes=str(data.get("notes") or ""),
                        date=str(data.get("date") or ""),
                        feed=url,
                        sha256=str(data.get("sha256") or "").strip().lower(),
                        progress=0,
                        message=(f"发现新版本 v{latest}" if newer else f"已是最新版本 v{cur}"),
                    )
                return
            except Exception as e:  # noqa: BLE001
                err = str(e) or e.__class__.__name__
                continue
        self._set(state="error", message=f"检查更新失败：{err or '网络不可用'}")

    def _do_download(self) -> None:
        with self._lock:
            latest = self._state.get("latest_version") or ""
            expect_sha = str(self._state.get("sha256") or "").lower()
            urls = list(self._urls)
        if not urls:
            self._set(state="error", message="缺少下载地址，请重新检查更新")
            return
        upd_dir = data_dir() / "updates"
        try:
            upd_dir.mkdir(parents=True, exist_ok=True)
        except Exception:
            pass
        dest = upd_dir / f"UltimateToolWeb-Setup-{latest or 'latest'}.exe"
        tmp = dest.with_suffix(".part")
        err = ""
        for url in urls:
            try:
                def on_progress(done: int, total: int) -> None:
                    pct = int(done * 100 / total) if total else 0
                    with self._lock:
                        self._state["progress"] = max(0, min(pct, 99))
                        self._state["message"] = f"正在下载更新… {done // 1024} KB"
                _download_file(url, str(tmp), on_progress)
                if expect_sha:
                    actual = _sha256_of(str(tmp))
                    if actual != expect_sha:
                        raise ValueError("SHA256 校验不一致，安装包可能已损坏")
                os.replace(tmp, dest)
                with self._lock:
                    self._installer_path = str(dest)
                    self._state.update(state="ready", progress=100,
                                       message="更新包已下载并校验通过，可点击「立即安装」")
                return
            except Exception as e:  # noqa: BLE001
                err = str(e) or e.__class__.__name__
                try:
                    if tmp.exists():
                        tmp.unlink()
                except Exception:
                    pass
                continue
        self._set(state="error", message=f"下载更新失败：{err or '所有镜像均不可用'}")


manager = UpdateManager()


# 模块级快捷函数（main.py 直接 update.status() 等调用）
def status() -> dict:
    return manager.status()


def check() -> dict:
    return manager.check()


def download() -> dict:
    return manager.download()


def install() -> dict:
    return manager.install()
