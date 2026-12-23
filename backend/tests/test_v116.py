# -*- coding: utf-8 -*-
"""v1.1.16 修复项测试：SSH exec 真超时、HTTP 大响应流式截断、日志保留、SFTP 安全与流式、
单实例 fail-open、窗口几何与置顶接口。"""
from __future__ import annotations

import io
import json
import os
import stat
import threading
import time
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import paramiko
import pytest

from app import logging_conf
from app.services import ssh as ssh_mod
from app.services.ssh import MAX_TEXT_BYTES, MAX_UPLOAD_RECORDS, SSHSession, manager as ssh


class _FakeSFTP:
    def __init__(self):
        self.files: dict[str, bytes] = {"/tmp/a.txt": b"hello"}
        self.dirs: set[str] = {"/", "/tmp"}
        self._handles: dict[int, tuple[str, str, io.BytesIO]] = {}
        self._seq = 0

    def stat(self, path):
        a = paramiko.SFTPAttributes()
        if path in self.dirs:
            a.st_mode = stat.S_IFDIR | 0o755
            a.st_size = 0
        elif path in self.files:
            a.st_mode = stat.S_IFREG | 0o644
            a.st_size = len(self.files[path])
        else:
            raise FileNotFoundError(path)
        a.st_mtime = int(time.time())
        return a

    def open(self, path, mode="r"):
        self._seq += 1
        key = self._seq
        if "w" in mode:
            buf = io.BytesIO()
            self._handles[key] = (path, "w", buf)
        else:
            buf = io.BytesIO(self.files.get(path, b""))
            self._handles[key] = (path, "r", buf)
        return _FakeHandle(self, key)

    def remove(self, path):
        self.files.pop(path)

    def rmdir(self, path):
        self.dirs.discard(path)


class _FakeHandle:
    def __init__(self, sftp, key):
        self.sftp, self.key = sftp, key

    def read(self, n=-1):
        return self.sftp._handles[self.key][2].read(n)

    def write(self, data):
        return self.sftp._handles[self.key][2].write(data)

    def close(self):
        path, mode, buf = self.sftp._handles.pop(self.key)
        if mode == "w":
            self.sftp.files[path] = buf.getvalue()

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


@pytest.fixture()
def sftp_session(client):
    sess = SSHSession(id="c" * 32, host="10.0.0.5", port=22, username="root", encoding="utf-8",
                      label="10.0.0.5:22", connected=True, client=None, sftp=_FakeSFTP())
    ssh._sessions[sess.id] = sess
    ssh._active_id = sess.id
    try:
        yield sess
    finally:
        ssh._sessions.pop(sess.id, None)
        ssh._active_id = None


# ---------------- 1. SSH exec 超时 ----------------
class _HangChannel:
    def __init__(self):
        self.closed = False

    def recv_ready(self):
        return False

    def recv_stderr_ready(self):
        return False

    def exit_status_ready(self):
        return False

    def recv(self, n=32768):
        return b""

    def recv_stderr(self, n=32768):
        return b""

    def recv_exit_status(self):
        return 0

    def close(self):
        self.closed = True


class _HangClient:
    def __init__(self):
        self.chan = _HangChannel()

    def exec_command(self, raw, timeout=None):
        chan = self.chan

        class _Out:
            channel = chan

        return io.BytesIO(), _Out(), _Out()

    def close(self):
        pass


def test_ssh_exec_timeout_is_enforced(client):
    cli = _HangClient()
    sess = SSHSession(id="d" * 32, host="10.0.0.5", port=22, username="root", encoding="utf-8",
                      label="10.0.0.5:22", connected=True, client=cli, sftp=None)
    ssh._sessions[sess.id] = sess
    try:
        t0 = time.time()
        r = client.post("/api/ssh/exec", json={"session_id": sess.id, "cmd": "sleep 100", "timeout": 1})
        elapsed = time.time() - t0
        assert r.status_code >= 400 and "命令执行超时" in r.json()["error"]
        assert 0.85 <= elapsed < 2.5
        assert cli.chan.closed is True
    finally:
        ssh._sessions.pop(sess.id, None)


# ---------------- 2. HTTP 大响应流式截断 ----------------
BIG_SIZE = 2 * 1024 * 1024


class _BigHandler(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(BIG_SIZE))
        self.end_headers()
        chunk = b"a" * 65536
        try:
            for _ in range(BIG_SIZE // len(chunk)):
                self.wfile.write(chunk)
        except Exception:
            pass

    def log_message(self, *args):
        pass


def test_http_large_response_streamed_and_truncated(client):
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _BigHandler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        url = f"http://127.0.0.1:{srv.server_address[1]}/big"
        r = client.post("/api/http/send", json={"url": url, "method": "GET", "timeout": 10,
                                                "save_history": False}).json()
        assert r["ok"] is True and r["status"] == 200
        assert r["truncated"] is True and r["body_bytes"] == BIG_SIZE
        assert len(r["body"]) == 512 * 1024 and set(r["body"]) == {"a"}
        assert r["elapsed_ms"] < 8000
    finally:
        srv.shutdown()
        srv.server_close()


# ---------------- 3. 日志保留天数 ----------------
def test_log_retention_by_setting(tmp_path, client):
    old_ts = time.time() - 10 * 86400
    fresh_ts = time.time() - 86400
    for name, ts in (("ultimatetool_web.log.1", old_ts), ("ultimatetool_web.log.2", fresh_ts),
                     ("desktop.log.1", old_ts), ("other.log.1", old_ts)):
        p = tmp_path / name
        p.write_text("x", encoding="utf-8")
        os.utime(p, (ts, ts))
    client.post("/api/settings", json={"logKeep": "7 天"})
    removed = logging_conf.apply_log_retention()
    assert set(removed) == {"ultimatetool_web.log.1", "desktop.log.1"}
    assert (tmp_path / "ultimatetool_web.log.2").exists() and (tmp_path / "other.log.1").exists()

    client.post("/api/settings", json={"logKeep": "永久"})
    p = tmp_path / "desktop.log.1"
    p.write_text("x", encoding="utf-8")
    os.utime(p, (old_ts, old_ts))
    assert logging_conf.apply_log_retention() == []
    assert p.exists()


# ---------------- 4/5. SFTP 安全与流式 ----------------
def test_sftp_read_text_limit_and_delete_guard(client, sftp_session):
    huge = "/tmp/huge.bin"
    sftp_session.sftp.files[huge] = b"x" * (MAX_TEXT_BYTES + 1)
    r = client.get("/api/sftp/read-text", params={"session_id": sftp_session.id, "path": huge})
    assert r.status_code == 400 and "文件过大" in r.json()["error"]

    ok = client.get("/api/sftp/read-text", params={"session_id": sftp_session.id, "path": "/tmp/a.txt"}).json()
    assert ok["text"] == "hello" and ok["size"] == 5

    r = client.post("/api/sftp/delete", json={"session_id": sftp_session.id, "path": "/", "is_dir": True})
    assert r.status_code == 400 and "根目录" in r.json()["error"]
    r = client.post("/api/sftp/delete", json={"session_id": sftp_session.id, "path": "/tmp/..", "is_dir": True})
    assert r.status_code == 400
    assert "/" in sftp_session.sftp.dirs and "/tmp" in sftp_session.sftp.dirs
    assert client.post("/api/sftp/delete", json={"session_id": sftp_session.id, "path": "/tmp/a.txt"}).json() == {"ok": True}
    assert "/tmp/a.txt" not in sftp_session.sftp.files


def test_sftp_upload_stream_sanitize_zip_and_prune(client, sftp_session):
    r = client.post("/api/sftp/upload", data={"session_id": sftp_session.id, "remote": "/tmp"},
                    files={"files": ("../evil.txt", b"hello-stream", "text/plain")})
    out = r.json()
    assert r.status_code == 200 and out["ok"] is True and out["files"] == ["/tmp/evil.txt"]
    assert sftp_session.sftp.files["/tmp/evil.txt"] == b"hello-stream"
    prog = client.get("/api/sftp/upload-progress", params={"upload_id": out["upload_id"]}).json()
    assert prog["state"] == "done" and prog["progress"] == 100

    # 打包下载走临时文件流
    zr = client.post("/api/sftp/zip", json={"session_id": sftp_session.id, "paths": ["/tmp/a.txt"],
                                            "archive_name": "pack"})
    assert zr.status_code == 200 and zr.headers.get("x-zip-files") == "1"
    with zipfile.ZipFile(io.BytesIO(zr.content)) as zf:
        assert zf.read("tmp/a.txt") == b"hello"

    # 上传进度记录上限
    ssh._uploads.clear()
    for i in range(MAX_UPLOAD_RECORDS + 5):
        ssh.sftp_upload(sftp_session.id, "/tmp", [("f.txt", b"x")], upload_id=f"u{i}")
    assert len(ssh._uploads) <= MAX_UPLOAD_RECORDS
    assert "u54" in ssh._uploads and "u0" not in ssh._uploads
    ssh._uploads.clear()


# ---------------- 12. 单实例 fail-open / 窗口几何 / js_api ----------------
def test_single_instance_fail_open(client, monkeypatch, tmp_path):
    import desktop
    monkeypatch.setattr(desktop, "_create_named_mutex", lambda: (None, False, 5))
    assert desktop._acquire_single_instance(0.05) == (True, None)


def test_window_geometry_roundtrip_and_js_api(client, tmp_path):
    import desktop

    desktop._write_geometry_file({"x": 220, "y": 160, "width": 1200, "height": 760})
    assert desktop._load_geometry() == {"x": 220, "y": 160, "width": 1200, "height": 760}

    (tmp_path / "window.json").write_text(json.dumps({"x": 99999, "y": 99999, "width": 1200, "height": 760}),
                                          encoding="utf-8")
    assert desktop._load_geometry() is None



def test_window_always_on_top_endpoint(client):
    from app import runtime
    calls: list[bool] = []
    runtime.set_window_control(lambda flag: calls.append(bool(flag)))
    try:
        r = client.post("/api/window/always-on-top", json={"enabled": True})
        assert r.status_code == 200 and r.json() == {"ok": True, "enabled": True} and calls == [True]
        r2 = client.post("/api/window/always-on-top", json={"enabled": False})
        assert r2.status_code == 200 and calls == [True, False]
        runtime.set_window_control(None)
        r3 = client.post("/api/window/always-on-top", json={"enabled": True})
        assert r3.status_code == 400 and "桌面窗口未就绪" in r3.json()["error"]
    finally:
        runtime.set_window_control(None)
