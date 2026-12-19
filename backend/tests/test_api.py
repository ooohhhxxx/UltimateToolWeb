# -*- coding: utf-8 -*-
"""基础接口 + SSH 校验 + 用假 SFTP 验证文件操作逻辑。"""
from __future__ import annotations

import io
import stat
import time
import zipfile

import paramiko
import pytest

from app.services import audit
from app.services.ssh import SSHSession, manager as ssh


# ---------- 假 SFTP ----------
class FakeSFTP:
    def __init__(self):
        self.files: dict[str, bytes] = {"/etc/hosts": b"127.0.0.1 localhost\n", "/tmp/a.txt": b"hello"}
        self.dirs: set[str] = {"/", "/etc", "/tmp", "/tmp/sub"}
        self.modes: dict[str, int] = {}
        self._handles: dict[int, tuple[str, str, io.BytesIO]] = {}
        self._seq = 0

    def listdir_attr(self, path):
        path = path.rstrip("/") or "/"
        rows = []
        prefix = "/" if path == "/" else path + "/"
        seen = set()
        for d in self.dirs:
            if d != "/" and d.startswith(prefix) and "/" not in d[len(prefix):]:
                name = d[len(prefix):]
                if name and name not in seen:
                    seen.add(name)
                    a = paramiko.SFTPAttributes()
                    a.filename = name
                    a.st_mode = stat.S_IFDIR | 0o755
                    a.st_size = 0
                    a.st_mtime = int(time.time())
                    rows.append(a)
        for f, data in self.files.items():
            if f.startswith(prefix) and "/" not in f[len(prefix):]:
                name = f[len(prefix):]
                a = paramiko.SFTPAttributes()
                a.filename = name
                a.st_mode = stat.S_IFREG | self.modes.get(f, 0o644)
                a.st_size = len(data)
                a.st_mtime = int(time.time())
                rows.append(a)
        return rows

    def mkdir(self, path):
        self.dirs.add(path.rstrip("/"))

    def rename(self, src, dst):
        if src in self.files:
            self.files[dst] = self.files.pop(src)
        elif src in self.dirs:
            self.dirs.discard(src)
            self.dirs.add(dst)

    def chmod(self, path, mode):
        self.modes[path] = mode

    def remove(self, path):
        self.files.pop(path)

    def rmdir(self, path):
        self.dirs.discard(path)

    def stat(self, path):
        a = paramiko.SFTPAttributes()
        if path in self.dirs or path == "/":
            a.st_mode = stat.S_IFDIR | 0o755
            a.st_size = 0
        elif path in self.files:
            a.st_mode = stat.S_IFREG | 0o644
            a.st_size = len(self.files[path])
        else:
            raise FileNotFoundError(path)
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
def fake_session(client):
    sess = SSHSession(id="s1", host="10.0.0.5", port=22, user="root", connected=True,
                      client=None, sftp=FakeSFTP())
    ssh._sessions[sess.id] = sess
    ssh._active_id = sess.id
    yield sess
    ssh._sessions.pop(sess.id, None)
    ssh._active_id = None


def test_health_and_settings(client):
    r = client.get("/api/health").json()
    assert r["ok"] and r["version"] == "1.1.9"
    r = client.post("/api/settings", json={"theme": "light", "bogus": 1}).json()
    assert r["ok"] and r["settings"]["theme"] == "light"
    assert "bogus" not in r["settings"]
    assert client.get("/api/settings").json()["settings"]["theme"] == "light"


def test_records_crud_and_password_redaction(client):
    r = client.post("/api/records", json={"name": "交换机", "host": "10.0.0.5", "port": 22,
                                          "user": "admin", "password": "secret"}).json()
    assert r["ok"] and r["record"]["has_password"] and "password" not in r["record"]
    rid = r["record"]["id"]
    # 更新不传密码时保留旧密码
    r = client.post("/api/records", json={"id": rid, "name": "交换机2", "host": "10.0.0.6"}).json()
    assert r["ok"] and r["record"]["name"] == "交换机2"
    assert client.get("/api/records").json()["records"][0]["has_password"]
    exp = client.get("/api/records/export").json()
    assert exp["records"][0]["password"] == "secret"
    assert client.delete(f"/api/records/{rid}").json()["records"] == []


def test_ssh_connect_validation(client):
    r = client.post("/api/ssh/connect", json={"host": "", "user": "root", "password": "x"})
    assert r.status_code == 400 and "主机" in r.json()["error"]
    r = client.post("/api/ssh/connect", json={"host": "1.2.3.4", "user": "", "password": "x"})
    assert r.status_code == 400
    r = client.post("/api/ssh/connect", json={"host": "1.2.3.4", "user": "root"})
    assert r.status_code == 400 and "密码" in r.json()["error"]
    assert client.get("/api/ssh/sessions").json()["sessions"] == []


def test_sftp_flow(client, fake_session):
    sid = fake_session.id
    r = client.post("/api/sftp/list", json={"session_id": sid, "path": "/etc"}).json()
    assert r["ok"] and [x["name"] for x in r["rows"]] == ["hosts"]

    r = client.get("/api/sftp/read-text", params={"session_id": sid, "path": "/etc/hosts"}).json()
    assert r["ok"] and "localhost" in r["text"] and r["sha256"]

    r = client.post("/api/sftp/write-text", json={"session_id": sid, "path": "/tmp/a.txt",
                                                  "text": "new-content"}).json()
    assert r["ok"] and r["sha256"]
    # 乐观锁：旧 sha 不匹配要拒绝
    r = client.post("/api/sftp/write-text", json={"session_id": sid, "path": "/tmp/a.txt",
                                                  "text": "stale", "expected_sha256": "0" * 64})
    assert r.status_code == 400 and "已被修改" in r.json()["error"]

    r = client.post("/api/sftp/mkdir", json={"session_id": sid, "path": "/tmp/newdir"}).json()
    assert r["ok"] and "/tmp/newdir" in fake_session.sftp.dirs

    r = client.post("/api/sftp/rename", json={"session_id": sid, "src": "/tmp/a.txt",
                                              "dst": "/tmp/b.txt"}).json()
    assert r["ok"] and "/tmp/b.txt" in fake_session.sftp.files

    r = client.post("/api/sftp/chmod", json={"session_id": sid, "path": "/tmp/b.txt", "mode": "600"}).json()
    assert r["ok"] and fake_session.sftp.modes["/tmp/b.txt"] == 0o600

    r = client.post("/api/sftp/delete", json={"session_id": sid, "path": "/tmp/newdir", "is_dir": True}).json()
    assert r["ok"] and "/tmp/newdir" not in fake_session.sftp.dirs

    # 下载
    r = client.get("/api/sftp/download", params={"session_id": sid, "path": "/etc/hosts"})
    assert r.status_code == 200 and b"localhost" in r.content
    assert r.headers["x-remote-size"] == str(len(fake_session.sftp.files["/etc/hosts"]))

    # 上传
    r = client.post("/api/sftp/upload", data={"session_id": sid, "remote": "/tmp"},
                    files={"files": ("up.bin", b"0123456789", "application/octet-stream")})
    assert r.status_code == 200 and r.json()["ok"] and fake_session.sftp.files["/tmp/up.bin"] == b"0123456789"
    uid = r.json()["upload_id"]
    assert client.get("/api/sftp/upload-progress", params={"upload_id": uid}).json()["state"] == "done"

    # 打包下载
    r = client.post("/api/sftp/zip", json={"session_id": sid, "paths": ["/etc/hosts", "/tmp"], "archive_name": "bundle"})
    assert r.status_code == 200 and r.headers["content-type"] == "application/zip"
    zf = zipfile.ZipFile(io.BytesIO(r.content))
    names = set(zf.namelist())
    assert "etc/hosts" in names and "tmp/b.txt" in names


def test_readonly_blocks_writes(client, fake_session):
    sid = fake_session.id
    assert client.post("/api/audit/readonly", json={"readonly": True}).json()["readonly"] is True
    r = client.post("/api/sftp/mkdir", json={"session_id": sid, "path": "/tmp/x"})
    assert r.status_code == 400 and "只读模式" in r.json()["error"]
    r = client.post("/api/sftp/write-text", json={"session_id": sid, "path": "/tmp/a.txt", "text": "x"})
    assert r.status_code == 400
    client.post("/api/audit/readonly", json={"readonly": False})
    assert client.post("/api/sftp/mkdir", json={"session_id": sid, "path": "/tmp/x"}).json()["ok"]
    logs = client.get("/api/audit/logs").json()["logs"]
    assert any(l["action"] == "SFTP 新建目录" for l in logs)
    stats = client.get("/api/audit/stats").json()["stats"]
    assert stats["total"] >= 1
    csv = client.get("/api/audit/export")
    assert csv.status_code == 200 and "主机" in csv.content.decode("utf-8-sig")


def test_backup_roundtrip(client, fake_session):
    client.post("/api/sftp/mkdir", json={"session_id": fake_session.id, "path": "/tmp/bk"})
    client.post("/api/records", json={"name": "PLC", "host": "10.0.0.9"})
    b = client.get("/api/backup/export").json()
    assert b["type"] == "utw-backup" and len(b["records"]) == 1
    client.post("/api/records/clear")
    assert client.post("/api/backup/import", json=b).json()["ok"]
    assert len(client.get("/api/records").json()["records"]) == 1
