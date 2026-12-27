# -*- coding: utf-8 -*-
"""在线更新：检查 version.json → 下载安装包（多镜像 + SHA256 校验）→ 启动安装程序。

契约对齐 v1.1.9：
状态对象 {"state", "local_version", "latest_version", "progress", "message", "notes",
          "size", "sha256", "file", "mirrors": [url, ...]}
state ∈ idle / checking / uptodate / available / downloading / ready / installing / error
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import queue
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

from .. import store
from ..paths import APP_VERSION, FROZEN, data_dir

log = logging.getLogger("utw.update")

DEFAULT_FEEDS = [
    "https://gitee.com/ooohhhxxx/tool-site-mirror/raw/main/version.json",
    "https://ooohhhxxx.github.io/tool-site-web/version.json",
    "https://ooohhhxxx.github.io/tool-site-mirror/version.json",
]
MIRRORS = [
    "https://gitee.com/ooohhhxxx/tool-site-mirror/releases/download/latest/UltimateToolWeb-Setup.exe",
    "https://gitee.com/ooohhhxxx/tool-site-mirror/releases/download/v1.1.24/UltimateToolWeb-Setup.exe",
    "https://ooohhhxxx.github.io/tool-site-mirror/UltimateToolWeb-Setup.exe",
]
DEFAULT_NOTES = (
    "v1.1.24：下载保存位置——移除远程文件面板的「SFTP 不可用」提示条；设置新增「下载路径」（留空 = 每次下载弹出系统「另存为」自选位置，"
    "填目录 = 直接保存到该目录且同名自动改名）；终端 sz、SFTP 单文件与打包下载统一按此规则保存，"
    "无对话框环境自动回退浏览器下载；新增 /api/ssh/download、/api/sftp/download-save、/api/download/save、/api/dialog/pick-folder。"
)
# 安装包大小 / SHA256 以线上 version.json 清单为准（每次构建字节都可能不同，不在源码里写死，
# 避免出现源码常量与实际发布包不一致；这两个默认值仅用于尚未成功拉取清单前的占位展示）。
DEFAULT_SIZE = 0
DEFAULT_SHA256 = ""
CHECK_TIMEOUT = 12.0
# 更新清单验签公钥（Ed25519 raw 32 字节 base64，v1.1.21）：对应私钥只保存在发布机 .keys/update_ed25519.key。
# 状态：严格模式——未签名或验签失败的源直接跳过；MANIFEST_PUBKEYS_B64 预留多公钥轮换（v1.1.22 起与主公钥合并生效）。
MANIFEST_PUBKEY_B64 = "ELzIx6C3Q1w9eWVlumcUfaRdHMWt3nGnBMCP8M/LQJI="
MANIFEST_PUBKEYS_B64: list[str] = []  # 额外/轮换公钥（可多个）；留空表示仅用主公钥
FEED_PREF_KEY = "update.last_good_feed"
FEED_PREF_GRACE = 1.2
DOWNLOAD_ATTEMPTS = 2
RETRY_DELAY = 0.8
INSTALL_MONITOR_TIMEOUT = 180.0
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


class RangeNotSatisfiable(Exception):
    """本地残片长度超出远端文件（或 Range 无效），需要清空后从头下载。"""


def _verify_manifest(manifest: dict) -> None:
    """校验 version.json 的 Ed25519 签名（v1.1.21 起严格模式：无签名也拒绝；v1.1.22 支持多公钥轮换）。

    合并 MANIFEST_PUBKEY_B64 与 MANIFEST_PUBKEYS_B64 依次验签；独立函数便于测试替换/注入测试公钥。
    失败抛 ValueError（消息以「清单签名校验失败：」开头），由 _check_worker 计为该源校验失败并尝试下一源。
    """
    from . import update_sig

    keys: list[str] = [MANIFEST_PUBKEY_B64]
    keys += [k for k in (MANIFEST_PUBKEYS_B64 or []) if k not in keys]
    try:
        update_sig.verify_manifest_any(manifest, keys)
    except ValueError as e:
        raise ValueError(f"清单签名校验失败：{e}") from None


def _download_file(url: str, dest: str, on_progress=None, timeout: float = 30.0, resume: bool = True) -> None:
    """流式下载到 dest（独立函数便于测试替换）。

    resume=True 且 dest 已有内容时发送 ``Range: bytes=N-`` 续传；服务器忽略 Range（200）时
    自动从头写入；返回 206 时校验 Content-Range 起点；416 时清空重下一次。
    下载长度不足（远端声明了总长）抛出 IOError，保留残片供上层重试续传。
    """
    try:
        _download_once(url, dest, on_progress, timeout, resume)
    except RangeNotSatisfiable:
        try:
            if os.path.exists(dest):
                os.remove(dest)
        except OSError:
            pass
        _download_once(url, dest, on_progress, timeout, False)


def _download_once(url: str, dest: str, on_progress, timeout: float, resume: bool) -> None:
    import httpx

    offset = 0
    if resume and os.path.exists(dest):
        try:
            offset = os.path.getsize(dest)
        except OSError:
            offset = 0
    headers = {"User-Agent": "UltimateToolWeb-Updater", "Accept-Encoding": "identity"}
    if offset > 0:
        headers["Range"] = f"bytes={offset}-"
    with httpx.Client(timeout=httpx.Timeout(timeout, connect=15.0), follow_redirects=True,
                      headers=headers) as client:
        with client.stream("GET", url) as resp:
            if resp.status_code == 416:
                raise RangeNotSatisfiable()
            resp.raise_for_status()
            mode = "wb"
            total = 0
            done = 0
            if offset > 0 and resp.status_code == 206:
                cr = str(resp.headers.get("content-range") or "")
                m = re.match(r"bytes\s+(\d+)-(\d+)/(\d+|\*)", cr, re.I)
                if not m or int(m.group(1)) != offset:
                    raise RangeNotSatisfiable()
                total = int(m.group(3)) if m.group(3) != "*" else 0
                mode = "ab"
                done = offset
            else:
                total = int(resp.headers.get("content-length") or 0)
            if on_progress:
                on_progress(done, total)
            with open(dest, mode) as f:
                for chunk in resp.iter_bytes(64 * 1024):
                    if not chunk:
                        continue
                    f.write(chunk)
                    done += len(chunk)
                    if on_progress:
                        on_progress(done, total)
            if total and done < total:
                raise IOError(f"下载不完整：{done}/{total} 字节")


def _sha256_of(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 256), b""):
            h.update(chunk)
    return h.hexdigest()


def _default_install_dir() -> str:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return str(Path(base) / "Programs" / "UltimateToolWeb")


def _quote_arg(value: str) -> str:
    return f'"{value}"' if any(ch.isspace() for ch in value) else value


def _silent_install_supported() -> bool:
    """仅当当前 exe 位于默认安装目录时才静默覆盖安装（否则安装会落到默认目录形成两份）。"""
    if sys.platform != "win32" or not FROZEN:
        return False
    try:
        cur = Path(sys.executable).resolve().parent
        default = Path(_default_install_dir()).resolve()
        return cur == default
    except Exception:
        return False


def _installer_args(path: str, silent: bool = True) -> tuple[list[str], str]:
    """返回 (命令行参数列表, 升级日志路径)。silent=True 时无交互安装，安装完成后由安装器自动启动应用。"""
    log_path = str(data_dir() / "upgrade.log")
    if not silent:
        return [path], log_path
    # 重启由安装器完成：installer.iss 的 [Run] 在静默安装（WizardSilent）时自动启动 exe。
    # 注：Inno Setup 6.0.5 不支持 /RELAUNCH 参数，不要依赖它。
    args = [
        path,
        "/SILENT",
        "/SUPPRESSMSGBOXES",
        "/CLOSEAPPLICATIONS",
        "/NORESTART",
        "/LOG=" + _quote_arg(log_path),
    ]
    return args, log_path


def _monitor_installer(proc, log_path: str) -> None:
    """后台等待安装器退出：失败时把错误显示回更新状态（若进程已被安装器正常关闭则无影响）。"""

    def _wait() -> None:
        try:
            code = proc.wait(timeout=INSTALL_MONITOR_TIMEOUT)
        except Exception:
            return
        if code == 0:
            log.info("安装程序已完成（退出码 0），应用将由安装程序自动重启")
            return
        log.warning("安装程序失败：退出码 %s，升级日志 %s", code, log_path)
        try:
            manager._set(state="error",
                         message=f"自动安装失败（退出码 {code}），可重新安装或查看升级日志 {log_path}")
        except Exception:
            pass

    threading.Thread(target=_wait, name="update-install-monitor", daemon=True).start()


def _launch_installer(path: str) -> bool:
    silent = _silent_install_supported()
    args, log_path = _installer_args(path, silent)
    if sys.platform == "win32":
        flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        proc = subprocess.Popen(args, creationflags=flags, close_fds=True)
    else:
        proc = subprocess.Popen(args, start_new_session=True)
    log.info("已启动%s安装程序：%s（pid=%s，参数=%s，升级日志=%s）",
             "静默" if silent else "交互", path, getattr(proc, "pid", "?"), args[1:], log_path)
    if silent:
        try:
            _monitor_installer(proc, log_path)
        except Exception:
            pass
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

    def _preferred_feed(self, feeds: list[str]) -> str:
        try:
            pref = store.preference(FEED_PREF_KEY, "")
        except Exception:
            pref = ""
        return pref if isinstance(pref, str) and pref in feeds else ""

    def _remember_feed(self, url: str) -> None:
        try:
            store.set_preference(FEED_PREF_KEY, url)
        except Exception:
            pass

    def _forget_feed(self) -> None:
        try:
            store.set_preference(FEED_PREF_KEY, "")
        except Exception:
            pass

    def _check_worker(self) -> None:
        """优先探测上次成功的源；1.2 秒内无结果再并行探测其余源，取首个成功返回的清单。"""
        feeds = self.feeds()
        if not feeds:
            self._set(state="error", progress=0, message="检查更新失败：未配置更新源（可稍后重试）")
            return
        result: "queue.Queue" = queue.Queue()

        def probe(url: str) -> None:
            try:
                data = _fetch_json(url)
            except Exception as e:  # noqa: BLE001
                result.put(("err", url, str(e) or e.__class__.__name__))
                return
            try:
                _verify_manifest(data)
            except ValueError as e:
                # 签名问题单独归类：与网络故障区分提示（v1.1.22），不在文案里误导用户「稍后重试」
                result.put(("sig", url, str(e) or "清单签名校验失败"))
                return
            result.put(("ok", url, data))

        started: set[str] = set()

        def start(url: str) -> None:
            if url in started:
                return
            started.add(url)
            threading.Thread(target=probe, args=(url,), name="update-probe", daemon=True).start()

        preferred = self._preferred_feed(feeds)
        if preferred:
            start(preferred)
            wait_until = time.time() + FEED_PREF_GRACE
        else:
            for url in feeds:
                start(url)
            wait_until = time.time() + CHECK_TIMEOUT + 1.0
        hard_deadline = time.time() + CHECK_TIMEOUT + 1.0 + (FEED_PREF_GRACE if preferred else 0.0)
        received = 0
        last_err = ""
        sig_errs: list[str] = []
        while True:
            outstanding = len(started) - received
            if len(started) < len(feeds) and time.time() >= wait_until:
                for url in feeds:
                    start(url)
                wait_until = hard_deadline
                outstanding = len(started) - received
            if outstanding <= 0:
                break
            now = time.time()
            if now >= hard_deadline:
                last_err = last_err or "请求超时"
                break
            wait = min(0.2, max(0.01, wait_until - now)) if now < wait_until else 0.2
            try:
                kind, url, payload = result.get(timeout=wait)
            except queue.Empty:
                continue
            received += 1
            if kind == "ok":
                try:
                    self._apply_manifest(payload)
                    self._remember_feed(url)
                    log.info("检查更新成功：%s → v%s", url, self._snap().get("latest_version"))
                    return
                except Exception as e:  # noqa: BLE001
                    last_err = str(e) or e.__class__.__name__
            else:
                if kind == "sig":
                    sig_errs.append(payload)
                else:
                    last_err = payload
                # 优先源快速失败时不必干等宽限期，立即并行探测其余源
                if len(started) < len(feeds):
                    for u in feeds:
                        start(u)
                    wait_until = hard_deadline
        self._forget_feed()
        if sig_errs:
            # 清单签名问题：明确区分「全部源校验失败」与「部分源校验失败 + 其余不可达」
            log.warning("检查更新失败：清单签名校验未通过（%d 个源，首个：%s）%s",
                        len(sig_errs), sig_errs[0], f"；其余源：{last_err}" if last_err else "")
            if last_err:
                msg = f"检查更新失败：部分更新源清单签名校验未通过，其余源无法访问（{last_err}）"
            else:
                msg = "检查更新失败：清单签名校验未通过（更新源未签名、被篡改或签名不匹配），已拒绝不可信更新"
            self._set(state="error", progress=0, message=msg)
            return
        log.warning("检查更新失败：%s", last_err or "无法访问更新服务器")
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
            can_retry = (st.get("state") == "error" and bool(st.get("mirrors"))
                         and _is_newer(str(st.get("latest_version") or ""), APP_VERSION))
            if st.get("state") != "available" and not can_retry:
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
        exp_size = int(st.get("size") or 0)
        upd_dir = data_dir() / "updates"
        try:
            upd_dir.mkdir(parents=True, exist_ok=True)
        except Exception:
            pass
        dest = str(upd_dir / "UltimateToolWeb-Setup.exe")
        part = dest + ".part"
        meta = part + ".meta"
        # 换版本后旧的残片不可续用：清单 sha 不一致就清掉
        old_meta: dict = {}
        try:
            if os.path.exists(meta):
                old_meta = json.loads(Path(meta).read_text(encoding="utf-8"))
        except Exception:
            old_meta = {}
        if old_meta.get("sha256") != expect_sha:
            for p in (part, meta):
                try:
                    if os.path.exists(p):
                        os.remove(p)
                except OSError:
                    pass
        try:
            if os.path.exists(part) and exp_size and os.path.getsize(part) > exp_size:
                os.remove(part)
        except OSError:
            pass
        try:
            Path(meta).write_text(json.dumps({"sha256": expect_sha, "size": exp_size}, ensure_ascii=False),
                                  encoding="utf-8")
        except OSError:
            pass
        last_err = ""
        log.info("开始下载更新包：%d 个镜像，sha256=%s，已缓存残片=%s 字节",
                 len(mirrors), expect_sha[:12], os.path.getsize(part) if os.path.exists(part) else 0)
        for url in mirrors:
            for attempt in range(1, DOWNLOAD_ATTEMPTS + 1):
                try:
                    def prog(done, total, _exp=exp_size):
                        tot = total or _exp
                        pct = int(done * 100 / tot) if tot else 0
                        self._set(progress=max(0, min(99, pct)))

                    _download_file(url, part, on_progress=prog, resume=True)
                    if exp_size:
                        got_size = os.path.getsize(part)
                        if got_size != exp_size:
                            raise ValueError(f"安装包大小不符（{got_size} ≠ {exp_size}）")
                    if expect_sha:
                        got = _sha256_of(part)
                        if got.lower() != expect_sha.lower():
                            raise ValueError("安装包 SHA256 校验失败")
                    os.replace(part, dest)
                    try:
                        if os.path.exists(meta):
                            os.remove(meta)
                    except OSError:
                        pass
                    self._installer_path = dest
                    self._set(state="ready", progress=100, message="下载完成，可以安装", file=dest)
                    log.info("更新包下载完成：%s（%d 字节，镜像 %s）", dest, os.path.getsize(dest), url)
                    return
                except Exception as e:  # noqa: BLE001
                    last_err = str(e) or e.__class__.__name__
                    log.warning("下载失败（镜像 %s，第 %d/%d 次）：%s", url, attempt, DOWNLOAD_ATTEMPTS, last_err)
                    # 校验失败/大小不符：残片内容不对，丢弃后从头下；网络中断保留残片供下次续传
                    if isinstance(e, ValueError) and ("校验" in last_err or "大小不符" in last_err):
                        try:
                            if os.path.exists(part):
                                os.remove(part)
                        except OSError:
                            pass
                    if attempt < DOWNLOAD_ATTEMPTS:
                        time.sleep(RETRY_DELAY)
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
        silent = _silent_install_supported()
        try:
            _launch_installer(path)
        except Exception as e:  # noqa: BLE001
            self._set(state="error", message=f"启动安装程序失败：{e}")
            return self._snap()
        if silent:
            self._set(message="正在静默安装并自动重启，请稍候…")
        else:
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
