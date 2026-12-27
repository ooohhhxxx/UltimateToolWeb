# -*- coding: utf-8 -*-
"""v1.1.23 能力测试：终端 `sz` 命令下载后端（SSH 命令通道 exec-download，不依赖 SFTP / ZMODEM）。

v1.1.26 起读取阶段改为 ``cat`` 流式（不再依赖远端 base64），本文件同步按新命令形态断言。
"""
from __future__ import annotations

from urllib.parse import quote

import pytest

from app.contract import ApiError
from app.services.ssh import MAX_EXEC_DOWNLOAD_BYTES, SSHSession, manager as ssh


def _add_session(sid: str, client=None):
    sess = SSHSession(id=sid, host="10.0.0.9", port=22, username="root", encoding="utf-8",
                      label="10.0.0.9:22", connected=True, client=client or object(), sftp=None, chan=None)
    ssh._sessions[sid] = sess
    return sess


def _fake_dl(payload: bytes, calls: list, overrides: dict | None = None):
    """模拟 SSHManager.exec / exec_bytes：``wc -c`` 探测走 exec，``cat`` 流式读取走 exec_bytes。"""
    overrides = overrides or {}

    def fake_exec(sid, cmd, timeout=15, stop_evt=None, allow_readonly=False):
        calls.append({"sid": sid, "cmd": cmd, "timeout": timeout, "allow_readonly": allow_readonly})
        if cmd.startswith("wc -c < "):
            if "wc" in overrides:
                return overrides["wc"]
            return {"status": 0, "out": f"{len(payload)}\n", "err": ""}
        return {"status": 1, "out": "", "err": "unexpected command"}

    def fake_bytes(sid, cmd, timeout=60.0, stop_evt=None, max_bytes=None):
        calls.append({"sid": sid, "cmd": cmd, "timeout": timeout, "max_bytes": max_bytes})
        if not cmd.startswith("cat < "):
            raise AssertionError("unexpected exec_bytes command: " + cmd)
        if "cat" in overrides:
            return overrides["cat"]
        return 0, payload, b""

    return fake_exec, fake_bytes


def _use(monkeypatch, payload: bytes, calls: list, overrides: dict | None = None) -> None:
    fake_exec, fake_bytes = _fake_dl(payload, calls, overrides)
    monkeypatch.setattr(ssh, "exec", fake_exec)
    monkeypatch.setattr(ssh, "exec_bytes", fake_bytes)


def test_exec_download_success_via_api_and_binary_headers(client, monkeypatch):
    sid = "e" * 32
    payload = '{"solar": 42}\n'.encode("utf-8")
    calls: list = []
    _add_session(sid)
    _use(monkeypatch, payload, calls)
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
        assert [c["cmd"] for c in calls] == [f"wc -c < {q}", f"cat < {q}"]
        assert calls[0]["allow_readonly"] is True and calls[1]["max_bytes"] == MAX_EXEC_DOWNLOAD_BYTES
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
    _use(monkeypatch, payload, calls)
    try:
        name, data = ssh.exec_download(sid, "/tmp/it's a file.txt")
        assert name == "it's a file.txt" and data == payload
        # 单引号按 POSIX 规则 '\'' 转义
        q = "'/tmp/it'\\''s a file.txt'"
        assert calls[0]["cmd"] == f"wc -c < {q}" and calls[1]["cmd"] == f"cat < {q}"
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
        with pytest.raises(ApiError) as ei:
            ssh.exec_download(sid, "/x\x00y")
        assert "请填写远端文件路径" in ei.value.message

        payload = b"abc"
        # wc 失败：文件不存在 / 无权限
        _use(monkeypatch, payload, calls, {"wc": {"status": 1, "out": "", "err": "No such file or directory"}})
        r = client.post("/api/ssh/exec-download", json={"session_id": sid, "path": "/nope"})
        assert r.status_code == 400 and "远端文件无法读取" in r.json()["error"] and "No such file" in r.json()["error"]
        # 超过 16MB 上限
        _use(monkeypatch, payload, calls, {"wc": {"status": 0, "out": f"{MAX_EXEC_DOWNLOAD_BYTES + 1}\n", "err": ""}})
        r = client.post("/api/ssh/exec-download", json={"session_id": sid, "path": "/big.iso"})
        assert r.status_code == 400 and "文件过大" in r.json()["error"] and "16 MB" in r.json()["error"]
        # v1.1.26：wc 输出非数字 / 设备没有 wc（127）——不阻断，直接 cat 流式读取
        _use(monkeypatch, payload, calls, {"wc": {"status": 0, "out": "abc\n", "err": ""}})
        r = client.post("/api/ssh/exec-download", json={"session_id": sid, "path": "/x"})
        assert r.status_code == 200 and r.content == payload
        _use(monkeypatch, payload, calls, {"wc": {"status": 127, "out": "", "err": "sh: wc: not found"}})
        r = client.post("/api/ssh/exec-download", json={"session_id": sid, "path": "/x"})
        assert r.status_code == 200 and r.content == payload
        # 全程只用 wc / cat：设备没有 base64 也不受影响
        assert calls and not any("base64" in c["cmd"] for c in calls)
        # cat 读取失败（无权限 / 远端 cat 缺失）
        _use(monkeypatch, payload, calls, {"cat": (1, b"", b"cat: read error: Permission denied")})
        r = client.post("/api/ssh/exec-download", json={"session_id": sid, "path": "/x"})
        assert r.status_code == 400 and "远端读取失败" in r.json()["error"] and "Permission denied" in r.json()["error"]
        # 长度不一致（输出被截断）
        _use(monkeypatch, payload, calls, {"cat": (0, b"ab", b"")})
        r = client.post("/api/ssh/exec-download", json={"session_id": sid, "path": "/x"})
        assert r.status_code == 400 and "下载校验失败" in r.json()["error"]
        assert "3 字节" in r.json()["error"] and "2 字节" in r.json()["error"]
        # 流式读取超出输出上限
        def too_big(sid_, cmd, timeout=60.0, stop_evt=None, max_bytes=None):
            raise ApiError(f"文件过大：输出超过上限 {max_bytes // (1024 * 1024)} MB，已中止")
        monkeypatch.setattr(ssh, "exec_bytes", too_big)
        r = client.post("/api/ssh/exec-download", json={"session_id": sid, "path": "/x"})
        assert r.status_code == 400 and "文件过大" in r.json()["error"]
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
    """模拟精简 BusyBox 设备：有 wc / cat，没有 base64（base64 一律 127）。"""

    def __init__(self, payload: bytes):
        self.payload = payload
        self.cmds: list[str] = []

    def exec_command(self, raw, timeout=None):
        cmd = raw.decode("utf-8", "replace")
        self.cmds.append(cmd)
        if cmd.startswith("wc -c < "):
            return _CmdStream(), _CmdStream(f"{len(self.payload)}\n".encode()), _CmdStream()
        if cmd.startswith("cat < "):
            return _CmdStream(), _CmdStream(self.payload), _CmdStream()
        if cmd.startswith("base64 < "):
            return _CmdStream(), _CmdStream(b""), _CmdStream(b"base64: not found\n", 127)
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
        assert len(cli.cmds) == 2 and cli.cmds[0].startswith("wc -c < ") and cli.cmds[1].startswith("cat < ")
        # 审计：普通 exec 被拦截的记录 + exec-download 成功记录
        logs = client.get("/api/audit/logs", params={"proto": "ssh"}).json()["logs"]
        assert any(l["action"] == "exec-download" and l["ok"] for l in logs)
        assert any(l["action"] == "exec" and not l["ok"] and "只读" in (l.get("error") or "") for l in logs)
    finally:
        client.post("/api/audit/readonly", json={"readonly": False})
        ssh._sessions.pop(sid, None)
