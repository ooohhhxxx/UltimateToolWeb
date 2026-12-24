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
import io
import os
import stat
import tempfile
import threading
import time
import uuid
import zipfile
from dataclasses import dataclass, field

import paramiko

from ..contract import ApiError
from . import audit

MAX_ZIP_BYTES = 256 * 1024 * 1024
MAX_TEXT_BYTES = 8 * 1024 * 1024       # 文本编辑器读取上限（超过请直接下载）
MAX_UPLOAD_RECORDS = 50                # 上传进度记录最多保留条数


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


class SSHManager:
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
    def exec(self, sid: str, cmd: str, timeout: float = 15) -> dict:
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

    # ---------------- SFTP ----------------
    def _sftp_of(self, sid: str):
        sess = self._get(sid)
        if sess is None:
            raise ApiError("会话不存在或已断开", 400)
        if sess.sftp is None:
            raise ApiError("SFTP 不可用（设备可能没装 sftp-server）")
        return sess

    def sftp_list(self, sid: str, path: str = "/") -> dict:
        sess = self._sftp_of(sid)
        path = str(path or "/")
        if not path.startswith("/"):
            path = "/" + path
        try:
            with sess.io_lock:
                attrs = sess.sftp.listdir_attr(path)
            base = path.rstrip("/")
            files = []
            for a in attrs:
                mode = int(getattr(a, "st_mode", 0) or 0)
                name = str(getattr(a, "filename", "") or "")
                mtime = int(getattr(a, "st_mtime", 0) or 0)
                files.append({
                    "name": name,
                    "path": f"{base}/{name}",
                    "size": int(getattr(a, "st_size", 0) or 0),
                    "mtime": mtime,
                    "mtime_str": time.strftime("%m-%d %H:%M", time.localtime(mtime)) if mtime else "",
                    "is_dir": bool(stat.S_ISDIR(mode)),
                    "is_link": bool(stat.S_ISLNK(mode)),
                    "mode": mode,
                })
            files.sort(key=lambda r: (not r["is_dir"], r["name"].lower()))
            sess.last_active = time.time()
            return {"path": path, "files": files}
        except ApiError:
            raise
        except Exception as exc:
            raise ApiError(str(exc) or exc.__class__.__name__) from None

    def sftp_mkdir(self, sid: str, path: str) -> dict:
        if audit.readonly():
            audit.block_if_readonly("sftp", "mkdir", "新建远程目录", target=str(path))
        sess = self._sftp_of(sid)
        try:
            with sess.io_lock:
                sess.sftp.mkdir(str(path))
        except Exception as exc:
            err = str(exc) or exc.__class__.__name__
            audit.log("sftp", "mkdir", target=str(path), ok=False, error=err, host=sess.host_label())
            raise ApiError(err) from None
        audit.log("sftp", "mkdir", target=str(path), ok=True, host=sess.host_label())
        return {"ok": True}

    def sftp_rename(self, sid: str, src: str, dst: str) -> dict:
        if audit.readonly():
            audit.block_if_readonly("sftp", "rename", "重命名", target=str(src))
        sess = self._sftp_of(sid)
        try:
            with sess.io_lock:
                sess.sftp.rename(str(src), str(dst))
        except Exception as exc:
            err = str(exc) or exc.__class__.__name__
            audit.log("sftp", "rename", target=str(src), old_value=str(src), new_value=str(dst),
                      ok=False, error=err, host=sess.host_label())
            raise ApiError(err) from None
        audit.log("sftp", "rename", target=str(src), old_value=str(src), new_value=str(dst),
                  ok=True, host=sess.host_label())
        return {"ok": True}

    def sftp_chmod(self, sid: str, path: str, mode) -> dict:
        if audit.readonly():
            audit.block_if_readonly("sftp", "chmod", "修改权限", target=str(path))
        sess = self._sftp_of(sid)
        try:
            if isinstance(mode, str):
                s = mode.strip().lower().replace("0o", "")
                if not s or any(c not in "01234567" for c in s):
                    raise ValueError("权限值不正确（示例：755）")
                m = int(s, 8)
            else:
                m = int(mode)
                if m < 0:
                    raise ValueError("权限值不正确（示例：755）")
        except ValueError as exc:
            raise ApiError(str(exc)) from None
        mode_text = oct(m)[2:]
        try:
            with sess.io_lock:
                sess.sftp.chmod(str(path), m)
        except Exception as exc:
            err = str(exc) or exc.__class__.__name__
            audit.log("sftp", "chmod", target=str(path), new_value=mode_text, ok=False,
                      error=err, host=sess.host_label())
            raise ApiError(err) from None
        audit.log("sftp", "chmod", target=str(path), new_value=mode_text, ok=True, host=sess.host_label())
        return {"ok": True}

    def _rmtree(self, sftp, path: str) -> None:
        for a in sftp.listdir_attr(path):
            child = path.rstrip("/") + "/" + a.filename
            if stat.S_ISDIR(a.st_mode or 0):
                self._rmtree(sftp, child)
            else:
                sftp.remove(child)
        sftp.rmdir(path)

    def sftp_delete(self, sid: str, path: str, is_dir: bool = False) -> dict:
        if audit.readonly():
            audit.block_if_readonly("sftp", "delete", "删除文件", target=str(path))
        sess = self._sftp_of(sid)
        path = str(path or "").strip()
        parts = [p for p in path.split("/") if p]
        if not parts or any(p == ".." for p in parts):
            raise ApiError("不能删除根目录或包含 .. 的路径")
        try:
            with sess.io_lock:
                if is_dir:
                    self._rmtree(sess.sftp, path)
                else:
                    sess.sftp.remove(path)
        except Exception as exc:
            err = str(exc) or exc.__class__.__name__
            audit.log("sftp", "delete", target=path, ok=False, error=err, host=sess.host_label())
            raise ApiError(err) from None
        audit.log("sftp", "delete", target=path, ok=True, host=sess.host_label())
        return {"ok": True}

    def sftp_read_text(self, sid: str, path: str, encoding: str | None = None) -> dict:
        sess = self._sftp_of(sid)
        enc = str(encoding or "utf-8")
        try:
            codecs.lookup(enc)
        except LookupError:
            enc = "utf-8"
        try:
            with sess.io_lock:
                st = sess.sftp.stat(str(path))
                size_hint = int(getattr(st, "st_size", 0) or 0)
                if size_hint > MAX_TEXT_BYTES:
                    raise ApiError(
                        f"文件过大（{size_hint / 1048576:.1f} MB），请直接下载查看"
                        f"（文本编辑最大支持 {MAX_TEXT_BYTES // 1048576} MB）"
                    )
                with sess.sftp.open(str(path), "rb") as f:
                    raw = f.read(MAX_TEXT_BYTES + 1)
            mtime = int(getattr(st, "st_mtime", 0) or 0)
        except ApiError:
            raise
        except Exception as exc:
            raise ApiError(str(exc) or exc.__class__.__name__) from None
        if len(raw) > MAX_TEXT_BYTES:
            raise ApiError(
                f"文件过大，请直接下载查看（文本编辑最大支持 {MAX_TEXT_BYTES // 1048576} MB）"
            )
        binary = b"\x00" in raw[:8192]
        lossy = False
        if binary:
            text = raw.hex()
        else:
            try:
                text = raw.decode(enc)
            except UnicodeDecodeError:
                lossy = True
                text = raw.decode(enc, errors="replace")
            except LookupError:
                enc = "utf-8"
                try:
                    text = raw.decode("utf-8")
                except UnicodeDecodeError:
                    lossy = True
                    text = raw.decode("utf-8", errors="replace")
        return {
            "sha256": hashlib.sha256(raw).hexdigest(),
            "size": len(raw),
            "mtime": mtime,
            "binary": binary,
            "lossy": lossy,
            "readonly": False,
            "text": text,
            "encoding": enc,
        }

    def sftp_write_text(self, sid: str, path: str, text: str, encoding: str | None = None,
                        expected_sha256: str | None = None) -> dict:
        if audit.readonly():
            audit.block_if_readonly("sftp", "save", "保存文件", target=str(path))
        sess = self._sftp_of(sid)
        enc = str(encoding or "utf-8")
        try:
            codecs.lookup(enc)
        except LookupError:
            enc = "utf-8"
        text = str(text)
        data = text.encode(enc, errors="replace")
        meta = f"{len(text)} 字符 / {enc}"
        try:
            with sess.io_lock:
                if expected_sha256:
                    try:
                        with sess.sftp.open(str(path), "rb") as f:
                            cur = hashlib.sha256(f.read()).hexdigest()
                    except Exception:
                        cur = None
                    if cur is not None and cur != str(expected_sha256):
                        raise ApiError("文件已被修改，请重新加载后再保存")
                with sess.sftp.open(str(path), "wb") as f:
                    f.write(data)
        except ApiError:
            raise
        except Exception as exc:
            err = str(exc) or exc.__class__.__name__
            audit.log("sftp", "save", target=str(path), new_value=meta, ok=False, error=err,
                      host=sess.host_label())
            raise ApiError(err) from None
        audit.log("sftp", "save", target=str(path), new_value=meta, ok=True, host=sess.host_label())
        return {"ok": True, "path": str(path), "size": len(data)}

    def sftp_download_iter(self, sid: str, path: str):
        sess = self._sftp_of(sid)
        try:
            with sess.io_lock:
                st = sess.sftp.stat(str(path))
                fh = sess.sftp.open(str(path), "rb")
            size = int(getattr(st, "st_size", 0) or 0)
        except Exception as exc:
            raise ApiError(str(exc) or exc.__class__.__name__) from None

        def gen():
            try:
                while True:
                    chunk = fh.read(65536)
                    if not chunk:
                        break
                    yield chunk
            finally:
                try:
                    fh.close()
                except Exception:
                    pass
        name = os.path.basename(str(path).rstrip("/")) or "download"
        return sess, size, gen(), name

    @staticmethod
    def _safe_upload_name(name) -> str:
        base = str(name or "").replace("\\", "/").rsplit("/", 1)[-1].strip()
        return "upload.bin" if base in ("", ".", "..") else base

    def _prune_uploads(self, keep: int = MAX_UPLOAD_RECORDS) -> None:
        """只保留最近 keep 条已结束的上传记录，避免长期运行字典无限增长。"""
        finished = [uid for uid, rec in self._uploads.items()
                    if rec.get("state") in ("done", "error", "cancelled")]
        for uid in finished[: max(0, len(finished) - keep)]:
            self._uploads.pop(uid, None)

    def sftp_upload(self, sid: str, remote: str, files: list, upload_id: str | None = None) -> dict:
        """上传文件。files 每项为 (name, bytes) 或 (name, fileobj)；fileobj 会分块读取，避免整文件进内存。"""
        uid = upload_id or uuid.uuid4().hex[:16]
        if audit.readonly():
            audit.block_if_readonly("sftp", "upload", "上传文件", target="上传请求")
        sess = self._sftp_of(sid)
        remote = str(remote or ".")
        total = 0
        for _name, src in files:
            if isinstance(src, (bytes, bytearray, memoryview)):
                total += len(src)
                continue
            try:
                pos = src.tell()
                src.seek(0, os.SEEK_END)
                total += max(0, src.tell() - pos)
                src.seek(pos)
            except Exception:
                pass
        with self._lock:
            self._prune_uploads()
            self._uploads[uid] = {"ok": True, "progress": 0, "state": "uploading", "done": 0,
                                  "total": total, "message": ""}
            cancel = threading.Event()
            self._uploads[uid]["_cancel"] = cancel

        def _progress(done: int) -> None:
            self._uploads[uid]["done"] = done
            self._uploads[uid]["progress"] = int(done * 100 / total) if total else 100

        shown: list[str] = []
        try:
            done = 0
            with sess.io_lock:
                for raw_name, src in files:
                    name = self._safe_upload_name(raw_name)
                    target = f"{remote.rstrip('/')}/{name}" if remote not in ("", ".") else name
                    shown.append(f"{remote}/{name}" if remote else name)
                    with sess.sftp.open(target, "wb") as rfh:
                        if isinstance(src, (bytes, bytearray, memoryview)):
                            data = bytes(src)
                            pos = 0
                            while pos < len(data):
                                if cancel.is_set():
                                    self._uploads[uid].update(state="cancelled", message="上传已取消")
                                    raise ApiError("上传已取消")
                                chunk = data[pos:pos + 65536]
                                rfh.write(chunk)
                                pos += len(chunk)
                                done += len(chunk)
                                _progress(done)
                        else:
                            try:
                                src.seek(0)
                            except Exception:
                                pass
                            while True:
                                if cancel.is_set():
                                    self._uploads[uid].update(state="cancelled", message="上传已取消")
                                    raise ApiError("上传已取消")
                                chunk = src.read(65536)
                                if not chunk:
                                    break
                                if isinstance(chunk, str):
                                    chunk = chunk.encode("utf-8")
                                rfh.write(chunk)
                                done += len(chunk)
                                _progress(done)
            self._uploads[uid].update(state="done", progress=100, message="")
            with self._lock:
                self._prune_uploads()
            audit.log("sftp", "upload", target="上传请求", new_value="见传输进度", ok=True,
                      host=sess.host_label())
            return {"ok": True, "files": shown, "upload_id": uid}
        except ApiError:
            raise
        except Exception as exc:
            err = str(exc) or exc.__class__.__name__
            self._uploads[uid].update(state="error", message=err)
            audit.log("sftp", "upload", target="上传请求", new_value="见传输进度", ok=False,
                      error=err, host=sess.host_label())
            raise ApiError(err) from None

    def upload_cancel(self, upload_id: str) -> dict:
        rec = self._uploads.get(str(upload_id or ""))
        if rec and "_cancel" in rec:
            rec["_cancel"].set()
            return {"ok": True, "cancelled": True}
        return {"ok": True, "cancelled": False}

    def upload_progress(self, upload_id: str) -> dict:
        rec = self._uploads.get(str(upload_id or ""))
        if not rec:
            return {"ok": False, "progress": 0, "state": "unknown"}
        return {k: v for k, v in rec.items() if not k.startswith("_") and k != "ok"} | {"ok": True}

    def sftp_zip(self, sid: str, paths: list[str], archive_name: str = "download"):
        """把远端文件/目录打包为 zip。返回 (临时文件对象, 文件数)：内容较多时自动落盘，避免整包驻留内存。

        打包下载属于纯读取操作，只读模式下允许执行（v1.1.18 起不再误拦）。
        """
        sess = self._sftp_of(sid)
        if not isinstance(paths, list) or not paths:
            raise ApiError("请选择要打包的文件")
        tmp = tempfile.SpooledTemporaryFile(max_size=8 * 1024 * 1024, mode="w+b")
        total = 0
        count = 0
        try:
            with sess.io_lock:
                with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zf:
                    for p in paths:
                        total, count = self._zip_add(sess.sftp, zf, str(p), total, count)
                        if total > MAX_ZIP_BYTES:
                            raise ApiError("打包内容超过 256 MB 上限，请分批下载")
            tmp.seek(0)
        except ApiError:
            tmp.close()
            raise
        except Exception as exc:
            tmp.close()
            raise ApiError(str(exc) or exc.__class__.__name__) from None
        audit.log("sftp", "download", target="打包下载", new_value=f"{count} 个文件",
                  ok=True, host=sess.host_label())
        return tmp, count

    def _zip_add(self, sftp, zf: zipfile.ZipFile, path: str, total: int, count: int) -> tuple[int, int]:
        st = sftp.stat(path)
        if stat.S_ISDIR(st.st_mode or 0):
            for a in sftp.listdir_attr(path):
                total, count = self._zip_add(sftp, zf, path.rstrip("/") + "/" + a.filename, total, count)
            return total, count
        arc = path.replace("\\", "/").lstrip("/")
        try:
            dt = time.localtime(int(getattr(st, "st_mtime", 0) or time.time()))[:6]
        except Exception:
            dt = time.localtime()[:6]
        if dt[0] < 1980:
            dt = (1980, 1, 1, 0, 0, 0)
        info = zipfile.ZipInfo(arc, date_time=dt)
        info.compress_type = zipfile.ZIP_DEFLATED
        with sftp.open(path, "rb") as f, zf.open(info, "w") as dest:
            while True:
                chunk = f.read(65536)
                if not chunk:
                    break
                total += len(chunk)
                if total > MAX_ZIP_BYTES:
                    raise ApiError("打包内容超过 256 MB 上限，请分批下载")
                dest.write(chunk)
        return total, count + 1


manager = SSHManager()
