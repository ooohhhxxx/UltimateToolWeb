# -*- coding: utf-8 -*-
"""基础接口契约测试（对齐 v1.1.9）：健康检查、设置、记录、审计、只读、备份、SSH/SFTP（假 SFTP）。"""
from __future__ import annotations

import io
import stat
import time
import zipfile

import paramiko
import pytest

from app import store
from app.services import audit
from app.services.ssh import SSHSession, manager as ssh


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
                a = paramiko.SFTPAttributes()
                a.filename = f[len(prefix):]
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
    sess = SSHSession(id="a" * 32, host="10.0.0.5", port=22, username="root", encoding="utf-8",
                      label="10.0.0.5:22", connected=True, client=None, sftp=FakeSFTP())
    ssh._sessions[sess.id] = sess
    ssh._active_id = sess.id
    yield sess
    ssh._sessions.pop(sess.id, None)
    ssh._active_id = None


def test_health_and_settings_contract(client):
    r = client.get("/api/health").json()
    assert r["ok"] is True and r["version"] == "1.1.24"
    assert set(r) == {"ok", "version", "ssh_sessions", "modbus", "s7", "serial", "ws_dropped"}

    s = client.get("/api/settings").json()
    assert "ok" not in s
    assert s["encoding"] == "UTF-8" and s["autoSftp"] is True and s["readonly"] is False
    assert s["modbusDisplay"] == "hex" and len(s["modbusPoints"]) == 12
    assert s["modbusPoints"][0] == {"addr": 0, "kind": "holding", "note": "点位 0"}
    assert s["modbusForm"]["port"] == 1502 and s["s7Form"]["port"] == 1102
    assert s["s7Display"] == "hex" and s["s7Interval"] == 1000
    assert [p["address"] for p in s["s7Points"]] == ["DB1.DBW0", "M0.0"]
    assert set(s) == {"encoding", "autoSftp", "reconnect", "logKeep", "scale", "closeAction",
                      "checkUpdate", "modbusForm", "modbusPoints", "modbusDisplay", "s7Points",
                      "s7Form", "s7Display", "s7Interval", "readonly", "rememberWindow",
                      "alwaysOnTop", "darkTheme", "downloadDir"}
    assert s["downloadDir"] == ""

    # 局部更新 + 允许前端自定义键（serialHistory / sshSnippets / navMini 等）
    assert client.post("/api/settings", json={"autoSftp": False, "serialHistory": ["AT"]}).json() == {"ok": True}
    s2 = client.get("/api/settings").json()
    assert s2["autoSftp"] is False and s2["serialHistory"] == ["AT"] and s2["reconnect"] is True


def test_records_crud_redaction_and_import(client):
    r = client.post("/api/records", json={"host": "10.0.0.5", "port": 22, "username": "admin",
                                          "password": "secret", "label": "交换机"}).json()
    rec = r["record"]
    assert "password" not in rec and rec["has_password"] is True and rec["has_passphrase"] is False
    assert rec["label"] == "交换机" and len(rec["id"]) == 32
    rid = rec["id"]
    # 同 主机+端口+用户名 再保存视为更新，且不传密码时保留旧密码
    r2 = client.post("/api/records", json={"host": "10.0.0.5", "port": 22, "username": "admin",
                                           "label": "交换机2"}).json()
    assert r2["record"]["id"] == rid and r2["record"]["label"] == "交换机2" and r2["record"]["has_password"] is True

    listed = client.get("/api/records").json()["records"]
    assert len(listed) == 1 and "password" not in listed[0]

    exported = client.get("/api/records/export").json()
    assert exported["app"] == "调试工具" and exported["version"] == "1.1.24"
    assert "exported_at" in exported and "password" not in exported["records"][0]

    imp = client.post("/api/records/import", json={"records": [
        {"host": "10.0.0.5", "port": 22, "username": "admin"},
        {"host": "10.0.0.9", "port": 22, "username": "u", "encoding": "UTF-8", "label": "imp"},
    ]}).json()
    assert imp == {"imported": 1, "skipped": 1, "total": 2}
    assert len(client.get("/api/records").json()["records"]) == 2

    assert client.delete(f"/api/records/{rid}").json() == {"ok": True}
    assert client.delete("/api/records/nope").json() == {"ok": False}

    # 连接不存在的记录 → 400（带引号的历史文案）
    r = client.post("/api/records/nope/connect", json={})
    assert r.status_code == 400 and "连接记录不存在" in r.json()["error"]


def test_ssh_connect_validation(client):
    r = client.post("/api/ssh/connect", json={"host": "", "username": "root", "password": "x"})
    assert r.status_code == 400 and "主机" in r.json()["error"]
    r = client.post("/api/ssh/connect", json={"host": "1.2.3.4", "username": "", "password": "x"})
    assert r.status_code == 400
    r = client.post("/api/ssh/connect", json={"host": "1.2.3.4", "username": "root"})
    assert r.status_code == 400 and "密码" in r.json()["error"]
    assert client.get("/api/ssh/sessions").json() == {"sessions": [], "active": None}
    r = client.post("/api/ssh/activate", json={"session_id": "nope"})
    assert r.status_code == 404 and r.json()["error"] == "会话不存在"
    # 断开不存在的会话：HTTP 200 + ok false
    assert client.post("/api/ssh/disconnect", json={"session_id": "nope"}).json() == {"ok": False, "error": "会话不存在"}
    # 未知接口
    r = client.get("/api/nope")
    assert r.status_code == 404 and r.json() == {"error": "未知接口"}


def test_sftp_contract(client, fake_session):
    sid = fake_session.id
    assert client.get("/api/ssh/sessions").json()["active"] == sid

    r = client.post("/api/sftp/list", json={"session_id": sid, "path": "/etc"}).json()
    assert r["path"] == "/etc" and len(r["files"]) == 1
    f = r["files"][0]
    assert f["name"] == "hosts" and f["path"] == "/etc/hosts" and f["is_dir"] is False
    assert f["is_link"] is False and "mtime_str" in f and "mode" in f

    r = client.get("/api/sftp/read-text", params={"session_id": sid, "path": "/etc/hosts"}).json()
    assert "localhost" in r["text"] and r["binary"] is False and r["lossy"] is False
    assert r["readonly"] is False and r["sha256"] and r["encoding"] == "utf-8" and "mtime" in r

    r = client.post("/api/sftp/write-text", json={"session_id": sid, "path": "/tmp/a.txt", "text": "new-content"}).json()
    assert r == {"ok": True, "path": "/tmp/a.txt", "size": 11}
    r = client.post("/api/sftp/write-text", json={"session_id": sid, "path": "/tmp/a.txt",
                                                  "text": "stale", "expected_sha256": "0" * 64})
    assert r.status_code == 400 and "已被修改" in r.json()["error"]

    assert client.post("/api/sftp/mkdir", json={"session_id": sid, "path": "/tmp/newdir"}).json() == {"ok": True}
    assert "/tmp/newdir" in fake_session.sftp.dirs
    assert client.post("/api/sftp/rename", json={"session_id": sid, "src": "/tmp/a.txt",
                                                 "dst": "/tmp/b.txt"}).json() == {"ok": True}
    assert "/tmp/b.txt" in fake_session.sftp.files
    assert client.post("/api/sftp/chmod", json={"session_id": sid, "path": "/tmp/b.txt", "mode": "600"}).json() == {"ok": True}
    assert fake_session.sftp.modes["/tmp/b.txt"] == 0o600
    assert client.post("/api/sftp/delete", json={"session_id": sid, "path": "/tmp/newdir", "is_dir": True}).json() == {"ok": True}
    assert "/tmp/newdir" not in fake_session.sftp.dirs

    r = client.get("/api/sftp/download", params={"session_id": sid, "path": "/etc/hosts"})
    assert r.status_code == 200 and b"localhost" in r.content
    assert "hosts" in r.headers["content-disposition"] and r.headers["content-type"] == "application/octet-stream"

    r = client.post("/api/sftp/upload", data={"session_id": sid, "remote": "/tmp"},
                    files={"files": ("up.bin", b"0123456789", "application/octet-stream")})
    j = r.json()
    assert j["ok"] is True and j["files"] == ["/tmp/up.bin"] and j["upload_id"]
    assert fake_session.sftp.files["/tmp/up.bin"] == b"0123456789"
    prog = client.get("/api/sftp/upload-progress", params={"upload_id": j["upload_id"]}).json()
    assert prog["ok"] is True and prog["state"] == "done" and prog["progress"] == 100 and prog["total"] == 10
    assert client.get("/api/sftp/upload-progress", params={"upload_id": "nope"}).json() == {
        "ok": False, "progress": 0, "state": "unknown"}

    r = client.post("/api/sftp/zip", json={"session_id": sid, "paths": ["/etc/hosts", "/tmp"], "archive_name": "bundle"})
    assert r.status_code == 200 and r.headers["content-type"] == "application/zip"
    assert "bundle.zip" in r.headers["content-disposition"] and r.headers["x-zip-files"] == "3"
    names = set(zipfile.ZipFile(io.BytesIO(r.content)).namelist())
    assert "etc/hosts" in names and "tmp/b.txt" in names

    # 会话不存在 → 400 {"error": "会话不存在或已断开"}
    r = client.post("/api/sftp/list", json={"session_id": "nope", "path": "/"})
    assert r.status_code == 400 and r.json()["error"] == "会话不存在或已断开"


def test_readonly_audit_and_stats(client, fake_session):
    sid = fake_session.id
    r = client.post("/api/audit/readonly", json={"readonly": True}).json()
    assert r == {"ok": True, "readonly": True}
    assert client.get("/api/settings").json()["readonly"] is True

    r = client.post("/api/sftp/mkdir", json={"session_id": sid, "path": "/tmp/x"})
    assert r.status_code == 400 and "只读模式已开启" in r.json()["error"] and "拦截" in r.json()["error"]
    r = client.post("/api/sftp/write-text", json={"session_id": sid, "path": "/tmp/a.txt", "text": "x"})
    assert r.status_code == 400

    # v1.1.19 只读模式语义统一：拦截 SSH 执行命令与 HTTP 非只读方法；放行纯读取的打包下载
    fake_session.client = object()  # 只读拦截发生在真正使用 client 之前
    try:
        r = client.post("/api/ssh/exec", json={"session_id": sid, "cmd": "rm -rf /tmp/x", "timeout": 3})
    finally:
        fake_session.client = None
    assert r.status_code == 400 and "只读模式已开启" in r.json()["error"] and "SSH 执行命令" in r.json()["error"]
    r = client.post("/api/http/send", json={"method": "POST", "url": "http://127.0.0.1:1/api", "body": "x"})
    assert r.status_code == 400 and "只读模式已开启" in r.json()["error"] and "HTTP POST" in r.json()["error"]
    r = client.post("/api/sftp/zip", json={"session_id": sid, "paths": ["/etc/hosts"], "archive_name": "ro"})
    assert r.status_code == 200 and r.headers["content-type"] == "application/zip"
    assert "etc/hosts" in zipfile.ZipFile(io.BytesIO(r.content)).namelist()

    client.post("/api/audit/readonly", json={"readonly": False})
    assert client.post("/api/sftp/mkdir", json={"session_id": sid, "path": "/tmp/x"}).json() == {"ok": True}
    assert client.post("/api/sftp/chmod", json={"session_id": sid, "path": "/tmp/x", "mode": 493}).json() == {"ok": True}

    payload = client.get("/api/audit/logs").json()
    assert set(payload) == {"logs", "stats", "hosts"}
    logs = payload["logs"]
    assert {"id", "ts", "proto", "action", "target", "old_value", "new_value", "ok", "error", "host"} <= set(logs[0])
    blocked = [l for l in logs if l["proto"] == "sftp" and l["action"] == "mkdir" and not l["ok"]]
    assert blocked and "只读模式已开启" in blocked[0]["error"]
    ok_mkdir = [l for l in logs if l["proto"] == "sftp" and l["action"] == "mkdir" and l["ok"]]
    assert ok_mkdir and ok_mkdir[0]["host"] == "10.0.0.5:22"
    chmod_ok = [l for l in logs if l["action"] == "chmod" and l["ok"]][0]
    assert chmod_ok["new_value"] == "755"

    stats = client.get("/api/audit/stats").json()
    assert set(stats) == {"total", "today", "failed", "readonly"}
    assert stats["total"] == len(logs) and stats["failed"] >= 1 and stats["readonly"] is False

    # 关键字只匹配 proto/target/old/new/error/host（不匹配 action）
    assert client.get("/api/audit/logs", params={"keyword": "mkdir"}).json()["logs"] == []
    assert len(client.get("/api/audit/logs", params={"keyword": "/tmp/x"}).json()["logs"]) >= 2
    assert len(client.get("/api/audit/logs", params={"proto": "sftp", "only_failed": "true"}).json()["logs"]) >= 1

    # 时间筛选：把一条日志改成 2 小时前，最近 1 小时应被过滤
    rows = store.audit_logs()
    rows[0]["ts"] = time.time() - 7200
    store.save_audit_logs(rows)
    recent = audit.query(minutes=60)
    assert all(float(r["ts"]) >= time.time() - 3660 for r in recent)
    assert len(recent) == len(rows) - 1

    csv = client.get("/api/audit/export")
    assert csv.status_code == 200 and "时间" in csv.content.decode("utf-8-sig")


def test_backup_export_import(client):
    from app import store

    client.post("/api/settings", json={"autoSftp": False, "serialHistory": ["AT"]})
    client.post("/api/records", json={"host": "10.0.0.9", "port": 22, "username": "u", "password": "p", "label": "PLC"})
    store.save_kb_custom([{"id": "k1", "slug": "s1", "title": "T", "protocol": "ssh", "symptoms": "",
                           "cause": "", "remedy": "", "tags": [], "builtin": False, "updated": 1}])
    store.save_scenarios([{"id": "s1", "name": "场景", "steps": []}])
    store.http_history_add({"ts": 1, "method": "GET", "url": "http://x"})
    store.append_scenario_run({"id": "r1", "started": 1, "steps": []})
    store.append_audit({"proto": "ssh", "action": "write", "ok": True})
    store.set_http_form({"url": "http://example/api", "method": "POST"})

    b = client.get("/api/backup/export").json()
    assert b["app"] == "调试工具" and b["version"] == "1.1.24" and "exported_at" in b
    assert set(b) == {"app", "version", "exported_at", "settings", "records", "http_form", "kb_custom",
                      "scenarios", "http_history", "scenario_runs", "audit_logs"}
    assert b["settings"]["autoSftp"] is False and "password" not in b["records"][0]
    assert b["http_form"] == {"url": "http://example/api", "method": "POST"}
    assert len(b["kb_custom"]) == 1 and len(b["scenarios"]) == 1 and len(b["http_history"]) == 1
    assert len(b["scenario_runs"]) == 1 and len(b["audit_logs"]) == 1

    # 清空新表后导入备份应全部恢复
    store.save_kb_custom([])
    store.save_scenarios([])
    store.http_history_clear()
    store.save_scenario_runs([])
    store.save_audit_logs([])
    store.set_http_form({})
    res = client.post("/api/backup/import", json={
        "settings": {"autoSftp": True}, "records": b["records"], "http_form": b["http_form"],
        "kb_custom": b["kb_custom"], "scenarios": b["scenarios"], "http_history": b["http_history"],
        "scenario_runs": b["scenario_runs"], "audit_logs": b["audit_logs"],
    }).json()
    assert res == {"ok": True, "settings_applied": True, "records_imported": 0, "records_skipped": 1,
                   "restored": {"http_form": 2, "kb_custom": 1, "scenarios": 1, "http_history": 1,
                                "scenario_runs": 1, "audit_logs": 1}}
    assert store.http_form() == {"url": "http://example/api", "method": "POST"}
    assert len(store.kb_custom()) == 1 and len(store.scenarios()) == 1 and len(store.http_history_rows()) == 1
    assert len(store.scenario_runs()) == 1 and len(store.audit_logs()) == 1
    assert client.get("/api/settings").json()["autoSftp"] is True


def test_backup_import_old_payload_compatible(client):
    """旧版备份（只有 settings + records）导入返回值不含 restored，保持兼容。"""
    res = client.post("/api/backup/import", json={
        "settings": {"autoSftp": True},
        "records": [{"host": "10.0.0.9", "port": 22, "username": "u"}],
    }).json()
    assert res == {"ok": True, "settings_applied": True, "records_imported": 1, "records_skipped": 0}
