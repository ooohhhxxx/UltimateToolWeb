# -*- coding: utf-8 -*-
"""SSH 多会话管理：连接池、命令执行、交互式 shell、SFTP 文件操作。

契约对齐 v1.1.9：
- connect / reconnect → {"session_id"(32 位 hex), "label", "meta": {"host","port","username","encoding"},
                          "connected", "sftp", "sftp_error", "host", "port", "username"}
- sessions → {"sessions": [{"session_id","connected","meta","sftp","sftp_error"}], "active": sid|null}
- activate → {"ok": true}；disconnect → {"ok": true}（会话不存在时 200 + {"ok": false, "error": "会话不存在"}）
- exec → {"status": exit_status, "out": stdout, "err": stderr}
- WS /api/ssh/terminal：服务端 → 二进制帧（远端原始字节），控制消息用文本 JSON {"type":"closed"|"error", ...}；
  客户端 → 普通文本为键盘输入，{"type":"resize","cols":x,"rows":y} 为窗口尺寸
- SFTP list → {"path", "files": [{"name","path","size","mtime","mtime_str","is_dir","is_link","mode"}]}
- SFTP read-text → {"sha256","size","mtime","binary","lossy","readonly","text","encoding"}
- SFTP write-text → {"ok": true, "path", "size"}
"""
from __future__ import annotations

import asyncio
import codecs
import hashlib
import os
import threading
import time
import uuid
from dataclasses import dataclass, field

import paramiko

from ..contract import ApiError
from . import audit
from .sftp_ops import (  # noqa: F401  (常量对外保留在 ssh 模块命名空间)
    MAX_TEXT_BYTES,
    MAX_UPLOAD_RECORDS,
    MAX_ZIP_BYTES,
    SftpOpsMixin,
)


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

    def brief(self) -> dict:
        return {
            "session_id": self.id,
            "connected": bool(self.connected),
            "meta": self.meta(),
            "sftp": self.sftp is not None,
            "sftp_error": self.sftp_error,
        }

    def full(self) -> dict:
        return {
            "session_id": self.id,
            "label": self.label or self.host_label(),
            "meta": self.meta(),
            "connected": bool(self.connected),
            "sftp": self.sftp is not None,
            "sftp_error": self.sftp_error,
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
        sftp, sftp_error = None, None
        try:
            sftp = client.open_sftp()
        except Exception as exc:
            sftp_error = str(exc) or exc.__class__.__name__
        sess = SSHSession(
            id=uuid.uuid4().hex, host=host, port=port, username=username, encoding=encoding,
            label=label or f"{host}:{port}", connected=True, sftp_error=sftp_error,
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
        sftp, sftp_error = None, None
        try:
            sftp = client.open_sftp()
        except Exception as exc:
            sftp_error = str(exc) or exc.__class__.__name__
        with self._lock:
            self._sessions.pop(old.id, None)
            self._close_session(old)
        sess = SSHSession(
            id=uuid.uuid4().hex, host=old.host, port=old.port, username=old.username,
            encoding=old.encoding, label=old.label, connected=True, sftp_error=sftp_error,
            client=client, sftp=sftp, creds=dict(creds),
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
        return {"ok": True, "encoding": sess.encoding}

    # ---------------- 命令 ----------------
    def exec(self, sid: str, cmd: str, timeout: float = 15, stop_evt=None) -> dict:
        """在会话上执行命令。

        Args:
            sid: SSH 会话 ID。
            cmd: 要执行的命令。
            timeout: 超时秒数（1~600）。
            stop_evt: 可选 threading.Event；置位后在下一个轮询周期（≤50ms）关闭通道并抛
                ApiError("已停止")，供场景编排的「停止」即时打断长命令（v1.1.20）。

        Raises:
            ApiError: 会话不存在 / 未连接 / 只读拦截 / 超时 / 执行失败 / 已停止。
        """
        sess = self._get(sid)
        if sess is None:
            raise ApiError("会话不存在或已断开", 404)
        if not sess.connected or sess.client is None:
            raise ApiError("SSH 未连接")
        cmd = str(cmd or "")
        if not cmd.strip():
            return {"status": 0, "out": "", "err": ""}
        # 只读模式：SSH 命令可能修改远端文件/服务，统一拦截并记入审计（v1.1.18）
        if audit.readonly():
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
