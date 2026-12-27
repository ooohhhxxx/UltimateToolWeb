# -*- coding: utf-8 -*-
"""SSH 多会话管理：连接池、命令执行、交互式 shell、SFTP 文件操作。

契约对齐 v1.1.9：
- connect / reconnect → {"session_id"(32 位 hex), "label", "meta": {"host","port","username","encoding"},
                          "connected", "sftp", "sftp_error", "sftp_mode", "host", "port", "username"}
- sessions → {"sessions": [{"session_id","connected","meta","sftp","sftp_error","sftp_mode"}], "active": sid|null}
  sftp_mode（v1.1.25）："sftp" 原生 SFTP；"exec" SFTP 子系统不可用时用 SSH exec 命令通道兜底（ExecFS，文件面板同样可用）。
- activate → {"ok": true}；disconnect → {"ok": true}（会话不存在时 200 + {"ok": false, "error": "会话不存在"}）
- exec → {"status": exit_status, "out": stdout, "err": stderr}
- POST /api/ssh/exec-download（v1.1.23）→ 二进制文件流；Content-Disposition + X-Filename（URI 编码）带文件名。
  不依赖 SFTP：先 ``wc -c < 文件`` 探测大小（wc 不可用时跳过），再经 exec 通道 ``cat < 文件`` 流式读取原始字节
  （v1.1.26 起不再依赖远端 base64，部分嵌入式设备没有该命令），供终端 ``sz <文件>`` 本地接管下载；只读模式放行（纯读取）。
- WS /api/ssh/terminal：服务端 → 二进制帧（远端原始字节），控制消息用文本 JSON {"type":"closed"|"error", ...}；
  客户端 → 普通文本为键盘输入，{"type":"resize","cols":x,"rows":y} 为窗口尺寸
- SFTP list → {"path", "files": [{"name","path","size","mtime","mtime_str","is_dir","is_link","mode"}]}
- SFTP read-text → {"sha256","size","mtime","binary","lossy","readonly","text","encoding"}
- SFTP write-text → {"ok": true, "path", "size"}
"""
from __future__ import annotations

import asyncio
import base64
import codecs
import hashlib
import os
import re
import threading
import time
import uuid
from dataclasses import dataclass, field

import logging

import paramiko

from ..contract import ApiError
from . import audit
from .exec_fs import ExecFS
from .sftp_ops import (  # noqa: F401  (常量对外保留在 ssh 模块命名空间)
    MAX_TEXT_BYTES,
    MAX_UPLOAD_RECORDS,
    MAX_ZIP_BYTES,
    SftpOpsMixin,
)

# 命令通道下载上限（v1.1.23）：base64 文本经 exec 一次读入内存，过大易拖慢/爆内存，超过时提示改用其他方式
MAX_EXEC_DOWNLOAD_BYTES = 16 * 1024 * 1024


log = logging.getLogger("utw.ssh")


def _shq(path: str) -> str:
    """POSIX shell 单引号转义（内部的 ' 写成 '\''）。"""
    return "'" + str(path).replace("'", "'\\''") + "'"


def session_alive(sess) -> bool:
    """会话传输层是否仍可用（v1.1.26）：SSH 连接被网络/对端断开后，paramiko transport 会变为 inactive。

    测试/模拟客户端没有 get_transport 或传输层对象时按 connected 字段判断，避免误报断开。
    """
    if sess is None or not sess.connected or sess.client is None:
        return False
    get_tr = getattr(sess.client, "get_transport", None)
    if get_tr is None:
        return True
    try:
        tr = get_tr()
    except Exception:
        return False
    if tr is None:
        return True
    is_active = getattr(tr, "is_active", None)
    if callable(is_active):
        try:
            if not is_active():
                return False
        except Exception:
            return False
    is_auth = getattr(tr, "is_authenticated", None)
    if callable(is_auth):
        try:
            return bool(is_auth())
        except Exception:
            return False
    return True


class _ExecStopped(Exception):
    """exec 收到外部停止信号（v1.1.20）：用于与超时/连接异常区分，最终统一抛 ApiError("已停止")。"""


@dataclass
class SSHSession:
    id: str
    host: str
    port: int
    username: str
    encoding: str = "utf-8"
    label: str = ""
    connected: bool = True
    sftp_error: str | None = None
    sftp_mode: str | None = None  # "sftp" | "exec" | None（v1.1.25）
    created_at: float = field(default_factory=time.time)
    last_active: float = field(default_factory=time.time)
    client: paramiko.SSHClient | None = None
    sftp: paramiko.SFTPClient | None = None
    chan: object | None = None
    creds: dict = field(default_factory=dict, repr=False)
    io_lock: threading.RLock = field(default_factory=threading.RLock, repr=False)

    def meta(self) -> dict:
        return {"host": self.host, "port": self.port, "username": self.username, "encoding": self.encoding}

    def host_label(self) -> str:
        return f"{self.host}:{self.port}"

    def alive(self) -> bool:
        """当前是否真能收发数据（传输层 inactive 时返回 False，供列表显示真实连接状态）。"""
        return session_alive(self)

    def brief(self) -> dict:
        return {
            "session_id": self.id,
            "connected": self.alive(),
            "meta": self.meta(),
            "sftp": self.sftp is not None,
            "sftp_error": self.sftp_error,
            "sftp_mode": self.sftp_mode,
        }

    def full(self) -> dict:
        return {
            "session_id": self.id,
            "label": self.label or self.host_label(),
            "meta": self.meta(),
            "connected": self.alive(),
            "sftp": self.sftp is not None,
            "sftp_error": self.sftp_error,
            "sftp_mode": self.sftp_mode,
            "host": self.host,
            "port": self.port,
            "username": self.username,
        }


def _norm_encoding(enc) -> str:
    e = str(enc or "utf-8").strip() or "utf-8"
    try:
        codecs.lookup(e)
    except LookupError:
        return "utf-8"
    return e.lower()


class SSHManager(SftpOpsMixin):
    def __init__(self):
        self._sessions: dict[str, SSHSession] = {}
        self._active_id: str | None = None
        self._lock = threading.RLock()
        self._pending_cancel: dict[str, threading.Event] = {}
        self._uploads: dict[str, dict] = {}
        # 测试钩子：callable(kwargs) -> paramiko.SSHClient 兼容对象
        self._client_factory = None

    def _get(self, sid: str) -> SSHSession | None:
        return self._sessions.get(str(sid or ""))

    def _err_no_session(self, sid: str = "", status: int = 404):
        raise ApiError("会话不存在或已断开", status)

    def _make_client(self, host: str, port: int, username: str, password: str | None,
                     key_path: str | None, passphrase: str | None, timeout: float):
        if self._client_factory is not None:
            return self._client_factory(dict(
                hostname=host, port=port, username=username, password=password or None,
                key_filename=key_path or None, passphrase=passphrase or None, timeout=timeout))
        client = paramiko.SSHClient()
        client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        kw: dict = dict(
            hostname=host, port=port, username=username,
            password=password or None, timeout=timeout, banner_timeout=timeout,
            auth_timeout=timeout, allow_agent=False, look_for_keys=False,
        )
        if key_path:
            kw["key_filename"] = key_path
            if passphrase:
                kw["passphrase"] = passphrase
        client.connect(**kw)
        return client

    def _open_sftp_or_exec(self, client, encoding: str, label: str):
        """建立文件通道（v1.1.25）：优先原生 SFTP（失败稍候重试一次），仍失败则探测 exec 兜底。

        部分嵌入式设备（Dropbear/BusyBox 等）没有 sftp-server，open_sftp 会报 EOF during negotiation；
        但 SSH exec 通道可用，此时挂载 ExecFS（ls/stat/cat/mv/rm 等命令）让文件面板与下载照常工作。

        Returns:
            (sftp_obj_or_None, sftp_error_or_None, sftp_mode: "sftp"|"exec"|None)
        """
        sftp, err = None, None
        for attempt in (0, 1):
            try:
                sftp = client.open_sftp()
                return sftp, None, "sftp"
            except Exception as exc:
                err = str(exc) or exc.__class__.__name__
                if attempt == 0:
                    time.sleep(0.3)
        try:
            fs = ExecFS(client, encoding=encoding or "utf-8")
            if fs.probe():
                log.info("SFTP 不可用（%s），%s 改用命令通道文件管理", err, label)
                return fs, err, "exec"
        except Exception:
            log.debug("探测命令通道文件管理失败", exc_info=True)
        return None, err, None

    def _open(self, host: str, port: int, username: str, password, key_path, passphrase,
              encoding: str, label: str, timeout: float, connect_id: str | None = None) -> SSHSession:
        cancel = threading.Event()
        if connect_id:
            self._pending_cancel[connect_id] = cancel
        try:
            client = self._make_client(host, port, username, password, key_path, passphrase, timeout)
        except Exception as exc:
            if connect_id:
                self._pending_cancel.pop(connect_id, None)
            raise ApiError("连接失败：" + (str(exc) or exc.__class__.__name__)) from None
        if connect_id:
            self._pending_cancel.pop(connect_id, None)
        if cancel.is_set():
            try:
                client.close()
            except Exception:
                pass
            raise ApiError("连接已取消")
        try:
            tr = client.get_transport()
            if tr:
                tr.set_keepalive(30)
        except Exception:
            pass
        sess_label = label or f"{host}:{port}"
        sftp, sftp_error, sftp_mode = self._open_sftp_or_exec(client, encoding, sess_label)
        sess = SSHSession(
            id=uuid.uuid4().hex, host=host, port=port, username=username, encoding=encoding,
            label=sess_label, connected=True, sftp_error=sftp_error, sftp_mode=sftp_mode,
            client=client, sftp=sftp,
            creds={"password": password or None, "key_path": key_path or None, "passphrase": passphrase or None},
        )
        with self._lock:
            self._sessions[sess.id] = sess
            self._active_id = sess.id
        return sess

    # ---------------- 连接 ----------------
    def connect(self, body: dict) -> dict:
        body = body or {}
        host = str(body.get("host") or "").strip()
        username = str(body.get("username") or body.get("user") or "").strip()
        password = body.get("password") or ""
        key_path = str(body.get("key_path") or "").strip() or None
        passphrase = body.get("key_passphrase") or body.get("passphrase") or None
        encoding = _norm_encoding(body.get("encoding"))
        connect_id = str(body.get("connect_id") or "") or None
        if not host:
            raise ApiError("主机不能为空")
        if not username:
            raise ApiError("用户名不能为空")
        try:
            port = int(body.get("port") or 22)
            timeout = float(body.get("timeout") or 10)
        except (TypeError, ValueError):
            raise ApiError("端口和超时必须是数字") from None
        if not (1 <= port <= 65535):
            raise ApiError("端口超出范围（1~65535）")
        if timeout <= 0:
            raise ApiError("超时必须大于 0")
        if not password and not key_path:
            raise ApiError("请输入密码，或指定私钥文件")
        sess = self._open(host, port, username, password, key_path, passphrase, encoding,
                          str(body.get("label") or ""), timeout, connect_id)
        audit.log("ssh", "connect", target=f"{username}@{host}:{port}", ok=True, host=sess.host_label())
        return sess.full()

    def cancel_connect(self, connect_id: str) -> dict:
        ev = self._pending_cancel.get(str(connect_id or ""))
        if ev:
            ev.set()
            return {"ok": True, "cancelled": True}
        return {"ok": True, "cancelled": False}

    def reconnect(self, sid: str) -> dict:
        with self._lock:
            old = self._get(sid)
        if old is None:
            raise ApiError("会话不存在", 404)
        creds = old.creds or {}
        if not creds.get("password") and not creds.get("key_path"):
            raise ApiError("缺少凭据，请重新连接")
        try:
            client = self._make_client(old.host, old.port, old.username, creds.get("password"),
                                       creds.get("key_path"), creds.get("passphrase"), 10)
        except Exception as exc:
            raise ApiError("重连失败：" + (str(exc) or exc.__class__.__name__)) from None
        sftp, sftp_error, sftp_mode = self._open_sftp_or_exec(
            client, old.encoding, old.label or f"{old.host}:{old.port}"
        )
        with self._lock:
            self._sessions.pop(old.id, None)
            self._close_session(old)
        sess = SSHSession(
            id=uuid.uuid4().hex, host=old.host, port=old.port, username=old.username,
            encoding=old.encoding, label=old.label, connected=True, sftp_error=sftp_error,
            sftp_mode=sftp_mode, client=client, sftp=sftp, creds=dict(creds),
        )
        with self._lock:
            self._sessions[sess.id] = sess
            self._active_id = sess.id
        try:
            tr = client.get_transport()
            if tr:
                tr.set_keepalive(30)
        except Exception:
            pass
        audit.log("ssh", "reconnect", target=f"{sess.username}@{sess.host}:{sess.port}",
                  new_value=sess.id[:8], ok=True, host=sess.host_label())
        return sess.full()

    def disconnect(self, sid: str) -> dict:
        with self._lock:
            sess = self._sessions.pop(str(sid or ""), None)
            if sess is None:
                return {"ok": False, "error": "会话不存在"}
            if self._active_id == sess.id:
                self._active_id = next(iter(self._sessions), None)
        self._close_session(sess)
        audit.log("ssh", "disconnect", target=sess.host_label(), ok=True, host=sess.host_label())
        return {"ok": True}

    def _close_session(self, sess: SSHSession) -> None:
        with sess.io_lock:
            chan, sess.chan = sess.chan, None
            sftp, sess.sftp = sess.sftp, None
            client, sess.client = sess.client, None
            sess.connected = False
        for obj in (chan, sftp, client):
            if obj is not None:
                try:
                    obj.close()
                except Exception:
                    pass

    def close_all(self) -> None:
        with self._lock:
            sessions = list(self._sessions.values())
            self._sessions.clear()
            self._active_id = None
        for s in sessions:
            self._close_session(s)

    # ---------------- 查询 ----------------
    def sessions(self) -> dict:
        with self._lock:
            active = self._active_id if self._active_id in self._sessions else None
            return {"sessions": [s.brief() for s in self._sessions.values()], "active": active}

    def activate(self, sid: str) -> dict:
        with self._lock:
            sess = self._get(sid)
            if sess is None:
                raise ApiError("会话不存在", 404)
            self._active_id = sess.id
            sess.last_active = time.time()
            return {"ok": True}

    def set_encoding(self, sid: str, encoding: str) -> dict:
        sess = self._get(sid)
        if sess is None:
            raise ApiError("会话不存在或已断开", 404)
        enc = _norm_encoding(encoding)
        try:
            codecs.lookup(str(encoding or "utf-8"))
        except LookupError:
            raise ApiError("不支持的编码：" + str(encoding)) from None
        sess.encoding = enc
        if isinstance(sess.sftp, ExecFS):
            sess.sftp.encoding = enc
        return {"ok": True, "encoding": sess.encoding}

    # ---------------- 命令 ----------------
    def exec(self, sid: str, cmd: str, timeout: float = 15, stop_evt=None, allow_readonly: bool = False) -> dict:
        """在会话上执行命令。

        Args:
            sid: SSH 会话 ID。
            cmd: 要执行的命令。
            timeout: 超时秒数（1~600）。
            stop_evt: 可选 threading.Event；置位后在下一个轮询周期（≤50ms）关闭通道并抛
                ApiError("已停止")，供场景编排的「停止」即时打断长命令（v1.1.20）。
            allow_readonly: 内部纯读取用途放行只读模式拦截（v1.1.23，仅 exec_download 使用；
                对外 /api/ssh/exec 始终传默认 False）。

        Raises:
            ApiError: 会话不存在 / 未连接 / 只读拦截 / 超时 / 执行失败 / 已停止。
        """
        sess = self._get(sid)
        if sess is None:
            raise ApiError("会话不存在或已断开", 404)
        if not sess.connected or sess.client is None:
            raise ApiError("SSH 未连接")
        if not sess.alive():
            raise ApiError("SSH 连接已断开，请点击「重连」")
        cmd = str(cmd or "")
        if not cmd.strip():
            return {"status": 0, "out": "", "err": ""}
        # 只读模式：SSH 命令可能修改远端文件/服务，统一拦截并记入审计（v1.1.18）；内部只读下载放行（v1.1.23）
        if audit.readonly() and not allow_readonly:
            audit.block_if_readonly("ssh", "exec", "SSH 执行命令", target=cmd[:200], host=sess.host_label())
        try:
            timeout = max(1.0, min(float(timeout or 15), 600.0))
        except (TypeError, ValueError):
            timeout = 15.0
        try:
            raw = cmd.encode(sess.encoding, errors="replace")
        except LookupError:
            raw = cmd.encode("utf-8", errors="replace")

        out_chunks: list[bytes] = []
        err_chunks: list[bytes] = []
        chan = None
        try:
            with sess.io_lock:
                client = sess.client
            _in, stdout, _stderr = client.exec_command(raw, timeout=timeout)
            chan = getattr(stdout, "channel", stdout)
            deadline = time.time() + timeout
            timed_out = False

            def _drain_available() -> bool:
                got = False
                while True:
                    try:
                        if not chan.recv_ready():
                            break
                        chunk = chan.recv(32768)
                    except Exception:
                        break
                    if not chunk:
                        break
                    out_chunks.append(chunk)
                    got = True
                while True:
                    try:
                        if not chan.recv_stderr_ready():
                            break
                        chunk = chan.recv_stderr(32768)
                    except Exception:
                        break
                    if not chunk:
                        break
                    err_chunks.append(chunk)
                    got = True
                return got

            while True:
                if stop_evt is not None and stop_evt.is_set():
                    raise _ExecStopped()
                got = _drain_available()
                closed = bool(getattr(chan, "closed", False))
                try:
                    exit_ready = bool(chan.exit_status_ready())
                except Exception:
                    exit_ready = closed
                if exit_ready and not got:
                    _drain_available()  # 收掉退出状态到达前的最后一段输出
                    break
                if closed and not got:
                    break
                if time.time() >= deadline:
                    timed_out = True
                    break
                if not got:
                    time.sleep(0.01)

            if timed_out:
                raise TimeoutError(f"命令执行超时（{timeout:g} 秒），已中断等待")
            try:
                rc = int(chan.recv_exit_status())
            except Exception:
                rc = -1
            sess.last_active = time.time()
            out = b"".join(out_chunks).decode(sess.encoding, errors="replace")
            err = b"".join(err_chunks).decode(sess.encoding, errors="replace")
            audit.log("ssh", "exec", target=cmd[:200], new_value=f"exit={rc}", ok=True, host=sess.host_label())
            return {"status": rc, "out": out, "err": err}
        except _ExecStopped:
            audit.log("ssh", "exec", target=cmd[:200], ok=False, error="已停止", host=sess.host_label())
            raise ApiError("已停止") from None
        except Exception as exc:
            msg = str(exc) or exc.__class__.__name__
            if not msg.startswith("命令执行超时"):
                msg = "命令执行失败：" + msg
            audit.log("ssh", "exec", target=cmd[:200], ok=False, error=msg, host=sess.host_label())
            raise ApiError(msg) from None
        finally:
            if chan is not None:
                try:
                    chan.close()
                except Exception:
                    pass

    def exec_bytes(self, sid: str, cmd: str, timeout: float = 60.0, stop_evt=None,
                   max_bytes: int | None = None) -> tuple[int, bytes, bytes]:
        """经 SSH exec 通道执行命令并原样返回字节输出（v1.1.26；不做文本解码，适合二进制文件读取）。

        供终端 ``sz`` 下载使用 ``cat < 文件`` 流式读取（不依赖远端 base64）；只读模式由调用方语义保证
        （exec_download 专用）。循环中每 ~10ms 检查 stop_evt 与超时；累计输出超过 max_bytes 立即中止。

        Returns:
            (exit_status, stdout_bytes, stderr_bytes)
        """
        sess = self._get(sid)
        if sess is None:
            raise ApiError("会话不存在或已断开", 404)
        if not sess.connected or sess.client is None:
            raise ApiError("SSH 未连接")
        if not sess.alive():
            raise ApiError("SSH 连接已断开，请点击「重连」")
        try:
            timeout = max(1.0, min(float(timeout or 60), 600.0))
        except (TypeError, ValueError):
            timeout = 60.0
        try:
            raw = cmd.encode(sess.encoding, errors="replace")
        except LookupError:
            raw = cmd.encode("utf-8", errors="replace")

        out_chunks: list[bytes] = []
        err_chunks: list[bytes] = []
        total = 0
        chan = None
        try:
            with sess.io_lock:
                client = sess.client
            _in, stdout, _stderr = client.exec_command(raw, timeout=timeout)
            chan = getattr(stdout, "channel", stdout)
            deadline = time.time() + timeout

            def _over() -> None:
                if max_bytes and total > max_bytes:
                    raise ApiError(f"文件过大：输出超过上限 {max_bytes // (1024 * 1024)} MB，已中止")

            while True:
                if stop_evt is not None and stop_evt.is_set():
                    raise _ExecStopped()
                got = False
                while True:
                    try:
                        if not chan.recv_ready():
                            break
                        chunk = chan.recv(65536)
                    except Exception:
                        break
                    if not chunk:
                        break
                    out_chunks.append(chunk)
                    total += len(chunk)
                    got = True
                    _over()
                while True:
                    try:
                        if not chan.recv_stderr_ready():
                            break
                        chunk = chan.recv_stderr(65536)
                    except Exception:
                        break
                    if not chunk:
                        break
                    err_chunks.append(chunk)
                    got = True
                closed = bool(getattr(chan, "closed", False))
                try:
                    exit_ready = bool(chan.exit_status_ready())
                except Exception:
                    exit_ready = closed
                if exit_ready and not got:
                    break
                if closed and not got:
                    break
                if time.time() >= deadline:
                    raise TimeoutError(f"命令执行超时（{timeout:g} 秒），已中断等待")
                if not got:
                    time.sleep(0.01)

            try:
                rc = int(chan.recv_exit_status())
            except Exception:
                rc = -1
            sess.last_active = time.time()
            return rc, b"".join(out_chunks), b"".join(err_chunks)
        except (_ExecStopped,):
            raise ApiError("已停止") from None
        except ApiError:
            raise
        except Exception as exc:
            msg = str(exc) or exc.__class__.__name__
            if not msg.startswith("命令执行超时"):
                msg = "命令执行失败：" + msg
            raise ApiError(msg) from None
        finally:
            if chan is not None:
                try:
                    chan.close()
                except Exception:
                    pass

    def exec_download(self, sid: str, path: str, timeout: float = 60.0) -> tuple[str, bytes]:
        """命令通道下载远端文件（v1.1.23 引入，替代设备不支持的 SFTP / ZMODEM ``sz``；v1.1.26 改 cat 流式）。

        v1.1.26 起不再依赖远端 ``base64``（部分精简 BusyBox 设备没有该命令，曾导致 sz 下载报
        「base64: not found」）：先 ``wc -c < 路径`` 做大小探测与上限保护（wc 不可用时跳过），
        再以 ``cat < 路径`` 经 exec 通道流式读取原始字节并校验长度。纯读取操作，只读模式放行。

        Args:
            sid: 会话 ID；空字符串时使用当前活动会话。
            path: 远端文件路径（支持空格与单引号，命令中用 POSIX 单引号转义）。
            timeout: 读取阶段超时秒数（1~600）。

        Returns:
            (文件名, 文件字节)；文件名为路径最后一段。

        Raises:
            ApiError: 会话不存在/未连接/已断开、路径为空、文件不可读、超出大小上限或长度校验失败。
        """
        sid = str(sid or "").strip() or str(self._active_id or "")
        sess = self._get(sid)
        if sess is None:
            raise ApiError("会话不存在或已断开", 404)
        if not sess.connected or sess.client is None:
            raise ApiError("SSH 未连接")
        if not sess.alive():
            raise ApiError("SSH 连接已断开，请点击「重连」")
        raw = str(path or "").strip()
        if not raw or "\x00" in raw:
            raise ApiError("请填写远端文件路径（例如 sz /devinfo/xxx.json）")
        try:
            timeout = max(1.0, min(float(timeout or 60.0), 600.0))
        except (TypeError, ValueError):
            timeout = 60.0
        q = _shq(raw)

        # 1) 大小探测：上限保护 + 下载后长度校验；远端缺 wc / 输出异常时不阻断，直接流式读取
        size: int | None = None
        r_size: dict = {}
        try:
            r_size = self.exec(sid, f"wc -c < {q}", min(15.0, max(3.0, timeout)), allow_readonly=True)
        except ApiError as e:
            if e.message == "已停止":
                raise
            r_size = {"status": 127, "out": "", "err": e.message}
        status = int(r_size.get("status") or 0)
        words = str(r_size.get("out") or "").strip().split()
        if status == 0 and words and words[0].isdigit():
            size = int(words[0])
            if size > MAX_EXEC_DOWNLOAD_BYTES:
                raise ApiError(
                    f"文件过大（{size} 字节）：命令下载上限 {MAX_EXEC_DOWNLOAD_BYTES // (1024 * 1024)} MB，"
                    "请改用启用 SFTP 的方式下载"
                )
        elif status not in (0, 127):
            # 0 = wc 正常结束但输出不是数字（继续流式读取）；127 = 设备没有 wc；其余按读取失败处理
            detail = (str(r_size.get("err") or r_size.get("out") or "").strip() or "文件不存在或无权限")[:200]
            raise ApiError(f"远端文件无法读取（{raw}）：{detail}")

        # 2) cat 流式读取原始字节（不依赖 base64）
        rc, data, err = self.exec_bytes(sid, f"cat < {q}", timeout=timeout,
                                        max_bytes=MAX_EXEC_DOWNLOAD_BYTES)
        if rc != 0:
            detail = err.decode(sess.encoding or "utf-8", errors="replace").strip()[:200]
            raise ApiError(f"远端读取失败（{raw}）：{detail or f'cat 退出码 {rc}'}")
        if size is not None and len(data) != size:
            raise ApiError(f"下载校验失败：远端声明 {size} 字节，实际取回 {len(data)} 字节（输出可能被截断）")
        name = raw.rstrip("/").rsplit("/", 1)[-1] or "download.bin"
        audit.log("ssh", "exec-download", target=raw[:200], new_value=f"{len(data)} bytes", ok=True,
                  host=sess.host_label())
        return name, data

    # ---------------- 交互式 shell ----------------
    def open_shell(self, sid: str, width: int = 80, height: int = 24):
        sess = self._get(sid)
        if sess is None:
            raise ApiError("会话不存在或已断开", 404)
        if not sess.connected or sess.client is None:
            raise ApiError("SSH 未连接")
        chan = sess.client.invoke_shell(term="xterm-256color", width=int(width or 80), height=int(height or 24))
        try:
            chan.settimeout(0.0)
        except Exception:
            pass
        with sess.io_lock:
            old, sess.chan = sess.chan, chan
            sess.last_active = time.time()
        if old is not None:
            try:
                old.close()
            except Exception:
                pass
        return sess, chan

    def shell_channel(self, sid: str):
        sess = self._get(sid)
        if sess is None or not sess.connected:
            return None
        return sess


manager = SSHManager()
