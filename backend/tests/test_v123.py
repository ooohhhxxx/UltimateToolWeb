# -*- coding: utf-8 -*-
"""v1.1.23 能力测试：终端 `sz` 命令下载后端（SSH 命令通道 exec-download，不依赖 SFTP / ZMODEM）。"""
from __future__ import annotations

import base64
from urllib.parse import quote

import pytest

from app.services import ssh as ssh_mod  # noqa: F401
from app.services.ssh import MAX_EXEC_DOWNLOAD_BYTES, SSHSession, manager as ssh


def _add_session(sid: str, client=None):
    sess = SSHSession(id=sid, host="10.0.0.9", port=22, username="root", encoding="utf-8",
                      label="10.0.0.9:22", connected=True, client=client or object(), sftp=None, chan=None)
    ssh._sessions[sid] = sess
    return sess


def _fake_exec(payload: bytes, calls: list, overrides: dict | None = None):
    """模拟 SSHManager.exec：按命令前缀返回 wc / base64 输出，记录调用参数。"""
    overrides = overrides or {}

    def fake(sid, cmd, timeout=15, stop_evt=None, allow_readonly=False):
        calls.append({"sid": sid, "cmd": cmd, "timeout": timeout, "allow_readonly": allow_readonly})
        if cmd.startswith("wc -c < "):
            if "wc" in overrides:
                return overrides["wc"]
            return {"status": 0, "out": f"{len(payload)}\n", "err": ""}
        if cmd.startswith("base64 < "):
            if "b64" in overrides:
                return overrides["b64"]
            return {"status": 0, "out": base64.b64encode(payload).decode() + "\n", "err": ""}
        return {"status": 1, "out": "", "err": "unexpected command"}

    return fake


def test_exec_download_success_via_api_and_binary_headers(client, monkeypatch):
    sid = "e" * 32
    payload = '{"solar": 42}\n'.encode("utf-8")
    calls: list = []
    _add_session(sid)
    monkeypatch.setattr(ssh, "exec", _fake_exec(payload, calls))
    try:
        # 中文 + 空格路径：命令里用 POSIX 单引号包住；文件名 URI 编码
        r = client.post("/api/ssh/exec-download", json={"session_id": sid, "path": "/devinfo/太阳能 数据.json"})
        assert r.status_code == 200
        assert r.content == payload
        assert r.headers["content-type"].startswith("application/octet-stream")
        assert r.headers["content-length"] == str(len(payload))
        enc = quote("太阳能 数据.json", safe="")
        assert r.headers["x-filename"] == enc
        assert f"filename*=UTF-8''{enc}" in r.headers["content-disposition"]
        assert "attachment" in r.headers["content-disposition"]
        q = "'/devinfo/太阳能 数据.json'"
        assert [c["cmd"] for c in calls] == [f"wc -c < {q}", f"base64 < {q}"]
        assert all(c["allow_readonly"] is True for c in calls)
        logs = [l for l in client.get("/api/audit/logs", params={"proto": "ssh"}).json()["logs"] if l["action"] == "exec-download"]
        assert logs and logs[0]["target"] == "/devinfo/太阳能 数据.json" and logs[0]["new_value"] == f"{len(payload)} bytes"

        # 不传 session_id：回落到当前活动会话
        ssh._active_id = sid
        r2 = client.post("/api/ssh/exec-download", json={"path": "/data/a.bin"})
        assert r2.status_code == 200 and r2.content == payload and r2.headers["x-filename"] == "a.bin"
    finally:
        ssh._sessions.pop(sid, None)
        ssh._active_id = None


def test_exec_download_shell_quotes_and_filename(monkeypatch):
    sid = "f" * 32
    payload = b"\x00\x01binary\xff"
    calls: list = []
    _add_session(sid)
    monkeypatch.setattr(ssh, "exec", _fake_exec(payload, calls))
    try:
        name, data = ssh.exec_download(sid, "/tmp/it's a file.txt")
        assert name == "it's a file.txt" and data == payload
        # 单引号按 POSIX 规则 '\'' 转义
        q = "'/tmp/it'\\''s a file.txt'"
        assert calls[0]["cmd"] == f"wc -c < {q}" and calls[1]["cmd"] == f"base64 < {q}"
        # 二进制内容原样往返（含 NUL / 非 UTF-8 字节）
        assert MAX_EXEC_DOWNLOAD_BYTES == 16 * 1024 * 1024
    finally:
        ssh._sessions.pop(sid, None)


def test_exec_download_error_paths(client, monkeypatch):
    sid = "g" * 32
    _add_session(sid)
    calls: list = []
    try:
        # 会话不存在
        r = client.post("/api/ssh/exec-download", json={"session_id": "nope", "path": "/x"})
        assert r.status_code == 404 and "会话不存在" in r.json()["error"]
        # 空路径
        r = client.post("/api/ssh/exec-download", json={"session_id": sid, "path": "   "})
        assert r.status_code == 400 and "请填写远端文件路径" in r.json()["error"]
        # 含 NUL 的路径
        with pytest.raises(Exception) as ei:
            ssh.exec_download(sid, "/x\x00y")
        assert "请填写远端文件路径" in str(ei.value)

        payload = b"abc"
        # wc 失败：文件不存在 / 无权限
        monkeypatch.setattr(ssh, "exec", _fake_exec(payload, calls, {"wc": {"status": 1, "out": "", "err": "No such file or directory"}}))
        r = client.post("/api/ssh/exec-download", json={"session_id": sid, "path": "/nope"})
        assert r.status_code == 400 and "远端文件无法读取" in r.json()["error"] and "No such file" in r.json()["error"]
        # wc 输出非数字
        monkeypatch.setattr(ssh, "exec", _fake_exec(payload, calls, {"wc": {"status": 0, "out": "abc\n", "err": ""}}))
        r = client.post("/api/ssh/exec-download", json={"session_id": sid, "path": "/nope"})
        assert r.status_code == 400 and "远端文件无法读取" in r.json()["error"]
        # 超过 16MB 上限
        monkeypatch.setattr(ssh, "exec", _fake_exec(payload, calls, {"wc": {"status": 0, "out": f"{MAX_EXEC_DOWNLOAD_BYTES + 1}\n", "err": ""}}))
        r = client.post("/api/ssh/exec-download", json={"session_id": sid, "path": "/big.iso"})
        assert r.status_code == 400 and "文件过大" in r.json()["error"] and "16 MB" in r.json()["error"]
        # 远端不支持 base64
        monkeypatch.setattr(ssh, "exec", _fake_exec(payload, calls, {"b64": {"status": 1, "out": "", "err": "base64: not found"}}))
        r = client.post("/api/ssh/exec-download", json={"session_id": sid, "path": "/x"})
        assert r.status_code == 400 and "远端 base64 读取失败" in r.json()["error"] and "not found" in r.json()["error"]
        # 输出非法 base64
        monkeypatch.setattr(ssh, "exec", _fake_exec(payload, calls, {"b64": {"status": 0, "out": "!!!not-base64!!!\n", "err": ""}}))
        r = client.post("/api/ssh/exec-download", json={"session_id": sid, "path": "/x"})
        assert r.status_code == 400 and "无法解码" in r.json()["error"]
        # 长度不一致（输出被截断）
        monkeypatch.setattr(ssh, "exec", _fake_exec(payload, calls, {"b64": {"status": 0, "out": base64.b64encode(b"ab").decode(), "err": ""}}))
        r = client.post("/api/ssh/exec-download", json={"session_id": sid, "path": "/x"})
        assert r.status_code == 400 and "下载校验失败" in r.json()["error"] and "3 字节" in r.json()["error"] and "2 字节" in r.json()["error"]
    finally:
        ssh._sessions.pop(sid, None)


class _CmdStream:
    """exec 用最小 stdout 通道：一次给出全部输出与退出码。"""

    def __init__(self, data: bytes = b"", rc: int = 0):
        self.channel = self
        self._data = data
        self._rc = rc
        self.closed = False

    def recv_ready(self):
        return bool(self._data)

    def recv(self, n=32768):
        d, self._data = self._data[:n], self._data[n:]
        return d

    def recv_stderr_ready(self):
        return False

    def recv_stderr(self, n=32768):
        return b""

    def exit_status_ready(self):
        return True

    def recv_exit_status(self):
        return self._rc

    def close(self):
        self.closed = True


class _FakeDownloadClient:
    def __init__(self, payload: bytes):
        self.payload = payload
        self.cmds: list[str] = []

    def exec_command(self, raw, timeout=None):
        cmd = raw.decode("utf-8", "replace")
        self.cmds.append(cmd)
        if cmd.startswith("wc -c < "):
            return _CmdStream(), _CmdStream(f"{len(self.payload)}\n".encode()), _CmdStream()
        if cmd.startswith("base64 < "):
            return _CmdStream(), _CmdStream(base64.b64encode(self.payload) + b"\n"), _CmdStream()
        return _CmdStream(), _CmdStream(b"", 1), _CmdStream()


def test_exec_download_allowed_in_readonly_while_exec_blocked(client, monkeypatch):
    sid = "h" * 32
    payload = b"readonly-download-ok"
    cli = _FakeDownloadClient(payload)
    _add_session(sid, client=cli)
    client.post("/api/audit/readonly", json={"readonly": True})
    try:
        # 普通 exec 仍被只读模式拦截
        r = client.post("/api/ssh/exec", json={"session_id": sid, "cmd": "id"})
        assert r.status_code == 400 and "只读模式" in r.json()["error"]
        # 内部只读下载放行
        r = client.post("/api/ssh/exec-download", json={"session_id": sid, "path": "/devinfo/a.json"})
        assert r.status_code == 200 and r.content == payload and r.headers["x-filename"] == "a.json"
        assert len(cli.cmds) == 2 and cli.cmds[0].startswith("wc -c < ") and cli.cmds[1].startswith("base64 < ")
        # 审计：普通 exec 被拦截的记录 + exec-download 成功记录
        logs = client.get("/api/audit/logs", params={"proto": "ssh"}).json()["logs"]
        assert any(l["action"] == "exec-download" and l["ok"] for l in logs)
        assert any(l["action"] == "exec" and not l["ok"] and "只读" in (l.get("error") or "") for l in logs)
    finally:
        client.post("/api/audit/readonly", json={"readonly": False})
        ssh._sessions.pop(sid, None)
