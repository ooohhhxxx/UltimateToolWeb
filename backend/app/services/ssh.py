# -*- coding: utf-8 -*-
"""SSH 多会话管理：连接池、命令执行、交互式 shell、SFTP 文件操作。

沿用 1.6.8 内核里踩过的坑：
1. open_sftp() 单独兜底：交换机没装 sftp-server 不算 SSH 连接失败。
2. exec 必须并行读 stdout/stderr，通道用完显式 close。
3. 命令按会话编码编码成 bytes 再发；输出按同一编码解码。
4. 会话之间完全隔离，断连/重连只影响自己；返回给前端的数据不含密码。
"""
from __future__ import annotations

import codecs
import hashlib
import io
import mimetypes
import os
import stat
import threading
import time
import uuid
import zipfile
from dataclasses import dataclass, field

import paramiko

from ..contract import fail, ok
from . import audit

MAX_ZIP_BYTES = 256 * 1024 * 1024


@dataclass
class SSHSession:
    id: str
    host: str
    port: int
    user: str
    encoding: str = "utf-8"
    name: str = ""
    connected: bool = False
    sftp_error: str | None = None
    created_at: float = field(default_factory=time.time)
    last_active: float = field(default_factory=time.time)
    client: paramiko.SSHClient | None = None
    sftp: paramiko.SFTPClient | None = None
    chan: object | None = None
    creds: dict = field(default_factory=dict, repr=False)
    io_lock: threading.RLock = field(default_factory=threading.RLock, repr=False)

    def public(self, active_id: str | None = None) -> dict:
        return {
            "id": self.id,
            "name": self.name or f"{self.user}@{self.host}",
            "host": self.host,
            "port": self.port,
            "user": self.user,
            "encoding": self.encoding,
            "connected": bool(self.connected),
            "sftp": self.sftp is not None,
            "sftp_error": self.sftp_error,
            "active": self.id == active_id,
            "created_at": self.created_at,
            "last_active": self.last_active,
        }


class SSHManager:
    def __init__(self):
        self._sessions: dict[str, SSHSession] = {}
        self._active_id: str | None = None
        self._lock = threading.RLock()
        self._pending_cancel: dict[str, threading.Event] = {}
        self._uploads: dict[str, dict] = {}

    # ---------------- 内部 ----------------
    def _get(self, sid: str) -> SSHSession | None:
        return self._sessions.get(str(sid or ""))

    def _err_no_session(self, sid: str) -> dict:
        return fail("SSH 会话不存在或已断开", session_id=str(sid or ""), connected=False)

    def _make_client(self, host: str, port: int, user: str, password: str | None,
                     key_path: str | None, passphrase: str | None, timeout: float) -> paramiko.SSHClient:
        client = paramiko.SSHClient()
        client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        kw: dict = dict(
            hostname=host, port=port, username=user,
            password=password or None, timeout=timeout, banner_timeout=timeout,
            auth_timeout=timeout, allow_agent=False, look_for_keys=False,
        )
        if key_path:
            kw["key_filename"] = key_path
            if passphrase:
                kw["passphrase"] = passphrase
        client.connect(**kw)
        return client

    # ---------------- 连接 ----------------
    def connect(self, body: dict) -> dict:
        host = str(body.get("host") or "").strip()
        user = str(body.get("user") or body.get("username") or "").strip()
        password = body.get("password") or ""
        key_path = str(body.get("key_path") or "").strip() or None
        passphrase = body.get("passphrase") or None
        encoding = str(body.get("encoding") or "utf-8")
        name = str(body.get("name") or "").strip()
        connect_id = str(body.get("connect_id") or uuid.uuid4().hex[:12])

        if not host:
            return fail("主机不能为空")
        if not user:
            return fail("用户名不能为空")
        try:
            port = int(body.get("port") or 22)
            timeout = float(body.get("timeout") or 10)
        except (TypeError, ValueError):
            return fail("端口和超时必须是数字")
        if not 1 <= port <= 65535:
            return fail("端口超出范围（1~65535）")
        if timeout <= 0:
            return fail("超时必须大于 0")
        if not password and not key_path:
            return fail("请输入密码，或指定私钥文件")

        cancel = threading.Event()
        self._pending_cancel[connect_id] = cancel
        try:
            client = self._make_client(host, port, user, password, key_path, passphrase, timeout)
        except Exception as exc:
            self._pending_cancel.pop(connect_id, None)
            return fail("连接失败：" + (str(exc) or exc.__class__.__name__), connect_id=connect_id)
        if cancel.is_set():
            self._pending_cancel.pop(connect_id, None)
            try:
                client.close()
            except Exception:
                pass
            return fail("连接已取消", connect_id=connect_id)
        self._pending_cancel.pop(connect_id, None)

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
            id=uuid.uuid4().hex[:10], host=host, port=port, user=user, encoding=encoding,
            name=name, connected=True, sftp_error=sftp_error, client=client, sftp=sftp,
            creds={"password": password or None, "key_path": key_path, "passphrase": passphrase},
        )
        with self._lock:
            self._sessions[sess.id] = sess
            self._active_id = sess.id
        audit.log(host, "SSH 连接", f"{user}@{host}:{port}")
        return respond_session(sess, self._active_id)

    def cancel_connect(self, connect_id: str) -> dict:
        ev = self._pending_cancel.get(str(connect_id or ""))
        if ev:
            ev.set()
            return ok(cancelled=True)
        return ok(cancelled=False)

    def reconnect(self, sid: str) -> dict:
        sess = self._get(sid)
        if sess is None:
            return self._err_no_session(sid)
        creds = sess.creds or {}
        if not creds.get("password") and not creds.get("key_path"):
            return fail("缺少凭据，请重新连接")
        try:
            client = self._make_client(sess.host, sess.port, sess.user, creds.get("password"),
                                       creds.get("key_path"), creds.get("passphrase"), 10)
        except Exception as exc:
            return fail("重连失败：" + (str(exc) or exc.__class__.__name__))
        sftp, sftp_error = None, None
        try:
            sftp = client.open_sftp()
        except Exception as exc:
            sftp_error = str(exc) or exc.__class__.__name__
        with sess.io_lock:
            old_client, old_sftp = sess.client, sess.sftp
            sess.client, sess.sftp, sess.sftp_error = client, sftp, sftp_error
            sess.connected = True
            sess.chan = None
            sess.last_active = time.time()
        for obj in (old_sftp, old_client):
            if obj is not None:
                try:
                    obj.close()
                except Exception:
                    pass
        try:
            tr = client.get_transport()
            if tr:
                tr.set_keepalive(30)
        except Exception:
            pass
        audit.log(sess.host, "SSH 重连", f"{sess.user}@{sess.host}:{sess.port}")
        return respond_session(sess, self._active_id)

    def disconnect(self, sid: str) -> dict:
        with self._lock:
            sess = self._sessions.pop(str(sid or ""), None)
            if sess is None:
                return fail("SSH 会话不存在或已断开")
            if self._active_id == sess.id:
                self._active_id = next(iter(self._sessions), None)
        self._close_session(sess)
        audit.log(sess.host, "SSH 断开", f"{sess.user}@{sess.host}:{sess.port}")
        return ok(disconnected=True, session_id=sess.id, active_id=self._active_id,
                  sessions=self.list_public())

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
    def list_public(self) -> list[dict]:
        with self._lock:
            return [s.public(self._active_id) for s in self._sessions.values()]

    def sessions(self) -> dict:
        with self._lock:
            active = self._sessions.get(self._active_id or "")
            return ok(sessions=[s.public(self._active_id) for s in self._sessions.values()],
                      active_id=self._active_id,
                      active=active.public(self._active_id) if active else None)

    def activate(self, sid: str) -> dict:
        with self._lock:
            sess = self._get(sid)
            if sess is None:
                return self._err_no_session(sid)
            self._active_id = sess.id
            sess.last_active = time.time()
            return ok(active_id=sess.id, session=sess.public(self._active_id))

    def set_encoding(self, sid: str, encoding: str) -> dict:
        sess = self._get(sid)
        if sess is None:
            return self._err_no_session(sid)
        try:
            codecs.lookup(str(encoding or "utf-8"))
        except LookupError:
            return fail("不支持的编码：" + str(encoding))
        sess.encoding = str(encoding)
        return ok(session_id=sess.id, encoding=sess.encoding)

    # ---------------- 命令 ----------------
    def exec(self, sid: str, cmd: str, timeout: float = 15) -> dict:
        sess = self._get(sid)
        if sess is None:
            return self._err_no_session(sid)
        if not sess.connected or sess.client is None:
            return fail("SSH 未连接", session_id=sess.id)
        cmd = str(cmd or "")
        if not cmd.strip():
            return ok(session_id=sess.id, exit_status=0, stdout="", stderr="")
        try:
            timeout = max(1.0, min(float(timeout or 15), 600.0))
        except (TypeError, ValueError):
            timeout = 15.0
        try:
            raw = cmd.encode(sess.encoding, errors="replace")
        except LookupError:
            raw = cmd.encode("utf-8", errors="replace")

        sink = {"out": [], "err": []}

        def drain(stream, key):
            try:
                while True:
                    chunk = stream.read(32768)
                    if not chunk:
                        break
                    sink[key].append(chunk)
            except Exception:
                pass

        try:
            with sess.io_lock:
                client = sess.client
            _in, stdout, stderr = client.exec_command(raw, timeout=timeout)
            t = threading.Thread(target=drain, args=(stderr, "err"), daemon=True, name="ssh-exec-err")
            t.start()
            try:
                drain(stdout, "out")
                t.join(max(1.0, timeout))
                rc = stdout.channel.recv_exit_status()
            finally:
                try:
                    stdout.channel.close()
                except Exception:
                    pass
            sess.last_active = time.time()
            return ok(session_id=sess.id, exit_status=rc,
                      stdout=b"".join(sink["out"]).decode(sess.encoding, errors="replace"),
                      stderr=b"".join(sink["err"]).decode(sess.encoding, errors="replace"))
        except Exception as exc:
            return fail("命令执行失败：" + (str(exc) or exc.__class__.__name__), session_id=sess.id)

    # ---------------- 交互式 shell ----------------
    def open_shell(self, sid: str, width: int = 80, height: int = 24) -> dict:
        sess = self._get(sid)
        if sess is None:
            return self._err_no_session(sid)
        if not sess.connected or sess.client is None:
            return fail("SSH 未连接", session_id=sess.id)
        try:
            chan = sess.client.invoke_shell(term="xterm-256color", width=int(width), height=int(height))
            chan.settimeout(0.0)
        except Exception as exc:
            return fail("打开终端失败：" + (str(exc) or exc.__class__.__name__))
        with sess.io_lock:
            old, sess.chan = sess.chan, chan
            sess.last_active = time.time()
        if old is not None:
            try:
                old.close()
            except Exception:
                pass
        return ok(session_id=sess.id, open=True)

    def shell_channel(self, sid: str):
        sess = self._get(sid)
        if sess is None or not sess.connected:
            return None
        return sess

    def decode_chunk(self, sess: SSHSession, raw: bytes) -> str:
        dec = getattr(sess, "_decoder", None)
        if dec is None or getattr(sess, "_dec_enc", None) != sess.encoding:
            try:
                dec = codecs.getincrementaldecoder(sess.encoding)(errors="replace")
            except LookupError:
                dec = codecs.getincrementaldecoder("utf-8")(errors="replace")
            sess._decoder = dec
            sess._dec_enc = sess.encoding
        return dec.decode(raw)

    # ---------------- SFTP ----------------
    def _sftp_of(self, sid: str):
        sess = self._get(sid)
        if sess is None:
            return None, self._err_no_session(sid)
        if sess.sftp is None:
            return None, fail("SFTP 不可用（设备可能没装 sftp-server）", session_id=sess.id,
                              sftp_error=sess.sftp_error)
        return sess, None

    def _log(self, sess: SSHSession, action: str, detail: str) -> None:
        audit.log(sess.host, action, detail)

    def sftp_list(self, sid: str, path: str = "/") -> dict:
        sess, err = self._sftp_of(sid)
        if err:
            return err
        path = str(path or "/")
        try:
            with sess.io_lock:
                attrs = sess.sftp.listdir_attr(path)
            rows = []
            for a in attrs:
                mode = getattr(a, "st_mode", 0) or 0
                rows.append({
                    "name": str(getattr(a, "filename", "") or ""),
                    "size": int(getattr(a, "st_size", 0) or 0),
                    "mtime": int(getattr(a, "st_mtime", 0) or 0),
                    "dir": bool(stat.S_ISDIR(mode)),
                    "mode": int(mode),
                })
            rows.sort(key=lambda r: (not r["dir"], r["name"].lower()))
            sess.last_active = time.time()
            return ok(session_id=sess.id, path=path, rows=rows)
        except Exception as exc:
            return fail("读取目录失败：" + (str(exc) or exc.__class__.__name__), path=path, rows=[])

    def sftp_mkdir(self, sid: str, path: str) -> dict:
        sess, err = self._sftp_of(sid)
        if err:
            return err
        w = audit.ensure_writable("SFTP 新建目录")
        if w:
            return w
        try:
            with sess.io_lock:
                sess.sftp.mkdir(str(path))
            self._log(sess, "SFTP 新建目录", str(path))
            return ok(session_id=sess.id, path=str(path))
        except Exception as exc:
            return fail("新建目录失败：" + (str(exc) or exc.__class__.__name__))

    def sftp_rename(self, sid: str, src: str, dst: str) -> dict:
        sess, err = self._sftp_of(sid)
        if err:
            return err
        w = audit.ensure_writable("SFTP 重命名")
        if w:
            return w
        try:
            with sess.io_lock:
                sess.sftp.rename(str(src), str(dst))
            self._log(sess, "SFTP 重命名", f"{src} → {dst}")
            return ok(session_id=sess.id, src=str(src), dst=str(dst))
        except Exception as exc:
            return fail("重命名失败：" + (str(exc) or exc.__class__.__name__))

    def sftp_chmod(self, sid: str, path: str, mode) -> dict:
        sess, err = self._sftp_of(sid)
        if err:
            return err
        w = audit.ensure_writable("SFTP 修改权限")
        if w:
            return w
        try:
            m = int(str(mode), 8) if isinstance(mode, str) else int(mode)
        except (TypeError, ValueError):
            return fail("权限值不正确（示例：755）")
        try:
            with sess.io_lock:
                sess.sftp.chmod(str(path), m)
            self._log(sess, "SFTP 修改权限", f"{path} → {oct(m)}")
            return ok(session_id=sess.id, path=str(path), mode=oct(m))
        except Exception as exc:
            return fail("修改权限失败：" + (str(exc) or exc.__class__.__name__))

    def sftp_delete(self, sid: str, path: str, is_dir: bool = False) -> dict:
        sess, err = self._sftp_of(sid)
        if err:
            return err
        w = audit.ensure_writable("SFTP 删除")
        if w:
            return w
        path = str(path)
        try:
            with sess.io_lock:
                if is_dir:
                    self._rmtree(sess.sftp, path)
                else:
                    sess.sftp.remove(path)
            self._log(sess, "SFTP 删除", path)
            return ok(session_id=sess.id, path=path)
        except Exception as exc:
            return fail("删除失败：" + (str(exc) or exc.__class__.__name__))

    def _rmtree(self, sftp, path: str) -> None:
        for a in sftp.listdir_attr(path):
            child = path.rstrip("/") + "/" + a.filename
            if stat.S_ISDIR(a.st_mode or 0):
                self._rmtree(sftp, child)
            else:
                sftp.remove(child)
        sftp.rmdir(path)

    def sftp_read_text(self, sid: str, path: str, encoding: str | None = None) -> dict:
        sess, err = self._sftp_of(sid)
        if err:
            return err
        enc = str(encoding or "utf-8")
        try:
            with sess.io_lock:
                with sess.sftp.open(str(path), "rb") as f:
                    raw = f.read()
            try:
                text = raw.decode(enc, errors="replace")
            except LookupError:
                enc = "utf-8"
                text = raw.decode("utf-8", errors="replace")
            return ok(session_id=sess.id, path=str(path), text=text, size=len(raw),
                      sha256=hashlib.sha256(raw).hexdigest(), encoding=enc)
        except Exception as exc:
            return fail("读取失败：" + (str(exc) or exc.__class__.__name__))

    def sftp_write_text(self, sid: str, path: str, text: str, encoding: str | None = None,
                        expected_sha256: str | None = None) -> dict:
        sess, err = self._sftp_of(sid)
        if err:
            return err
        w = audit.ensure_writable("SFTP 写入文件")
        if w:
            return w
        enc = str(encoding or "utf-8")
        try:
            data = str(text).encode(enc, errors="replace")
        except LookupError:
            enc = "utf-8"
            data = str(text).encode("utf-8", errors="replace")
        try:
            with sess.io_lock:
                if expected_sha256:
                    try:
                        with sess.sftp.open(str(path), "rb") as f:
                            cur = hashlib.sha256(f.read()).hexdigest()
                    except Exception:
                        cur = None
                    if cur is not None and cur != str(expected_sha256):
                        return fail("文件已被修改，请重新加载后再保存")
                with sess.sftp.open(str(path), "wb") as f:
                    f.write(data)
            self._log(sess, "SFTP 写入文件", str(path))
            return ok(session_id=sess.id, path=str(path), nbytes=len(data),
                      sha256=hashlib.sha256(data).hexdigest())
        except Exception as exc:
            return fail("写入失败：" + (str(exc) or exc.__class__.__name__))

    def sftp_download_iter(self, sid: str, path: str):
        """返回 (sess, size, chunk_iterator, filename) 或 (None, err)。"""
        sess, err = self._sftp_of(sid)
        if err:
            return None, err
        try:
            with sess.io_lock:
                st = sess.sftp.stat(str(path))
                fh = sess.sftp.open(str(path), "rb")
            size = int(getattr(st, "st_size", 0) or 0)
        except Exception as exc:
            return None, fail("下载失败：" + (str(exc) or exc.__class__.__name__))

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
        return (sess, size, gen(), os.path.basename(str(path).rstrip("/")) or "download"), None

    def sftp_upload(self, sid: str, remote: str, files: list[tuple[str, bytes]],
                    upload_id: str | None = None) -> dict:
        sess, err = self._sftp_of(sid)
        if err:
            return err
        w = audit.ensure_writable("SFTP 上传")
        if w:
            return w
        remote = str(remote or ".")
        uid = upload_id or uuid.uuid4().hex[:10]
        total = sum(len(b) for _, b in files)
        self._uploads[uid] = {"upload_id": uid, "done": 0, "total": total, "percent": 0,
                              "state": "uploading", "name": ", ".join(n for n, _ in files), "error": ""}
        cancel = threading.Event()
        self._uploads[uid]["_cancel"] = cancel
        try:
            done = 0
            with sess.io_lock:
                for name, data in files:
                    target = remote.rstrip("/") + "/" + name if remote not in ("", ".") else name
                    with sess.sftp.open(target, "wb") as rfh:
                        # 分块写入，便于中途取消
                        step = 65536
                        for i in range(0, len(data), step):
                            if cancel.is_set():
                                self._uploads[uid].update(state="cancelled", error="上传已取消")
                                return fail("上传已取消", upload_id=uid)
                            rfh.write(data[i:i + step])
                            done += min(step, len(data) - i)
                            self._uploads[uid]["done"] = done
                            self._uploads[uid]["percent"] = int(done * 100 / total) if total else 100
            self._uploads[uid].update(state="done", percent=100)
            self._log(sess, "SFTP 上传", f"{remote} ({len(files)} 个文件，{total} 字节)")
            return ok(session_id=sess.id, upload_id=uid, remote=remote, files=[n for n, _ in files],
                      total=total)
        except Exception as exc:
            self._uploads[uid].update(state="error", error=str(exc) or exc.__class__.__name__)
            return fail("上传失败：" + (str(exc) or exc.__class__.__name__), upload_id=uid)

    def upload_cancel(self, upload_id: str) -> dict:
        rec = self._uploads.get(str(upload_id or ""))
        if rec and "_cancel" in rec:
            rec["_cancel"].set()
            return ok(cancelled=True)
        return ok(cancelled=False)

    def upload_progress(self, upload_id: str) -> dict:
        rec = self._uploads.get(str(upload_id or ""))
        if not rec:
            return fail("上传任务不存在")
        return ok(**{k: v for k, v in rec.items() if not k.startswith("_")})

    def sftp_zip(self, sid: str, paths: list[str], archive_name: str = "download") -> tuple[bytes | None, dict | None]:
        sess, err = self._sftp_of(sid)
        if err:
            return None, err
        w = audit.ensure_writable("SFTP 打包下载")
        if w:
            return None, w
        if not isinstance(paths, list) or not paths:
            return None, fail("请选择要打包的文件")
        buf = io.BytesIO()
        total = 0
        try:
            with sess.io_lock:
                with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
                    for p in paths:
                        total = self._zip_add(sess.sftp, zf, str(p), total)
                        if total > MAX_ZIP_BYTES:
                            return None, fail("打包内容超过 256 MB 上限，请分批下载")
            self._log(sess, "SFTP 打包下载", ", ".join(map(str, paths))[:500])
            return buf.getvalue(), None
        except Exception as exc:
            return None, fail("打包失败：" + (str(exc) or exc.__class__.__name__))

    def _zip_add(self, sftp, zf: zipfile.ZipFile, path: str, total: int) -> int:
        st = sftp.stat(path)
        if stat.S_ISDIR(st.st_mode or 0):
            for a in sftp.listdir_attr(path):
                total = self._zip_add(sftp, zf, path.rstrip("/") + "/" + a.filename, total)
            return total
        arc = path.replace("\\", "/").lstrip("/")
        with sftp.open(path, "rb") as f:
            data = f.read()
        total += len(data)
        if total > MAX_ZIP_BYTES:
            raise ValueError("zip too large")
        zf.writestr(arc, data)
        return total


def respond_session(sess: SSHSession, active_id: str | None) -> dict:
    pub = sess.public(active_id)
    return ok(session_id=sess.id, session=pub, **pub)


def guess_mime(name: str) -> str:
    return mimetypes.guess_type(name)[0] or "application/octet-stream"


manager = SSHManager()
