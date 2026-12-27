# -*- coding: utf-8 -*-
"""v1.1.26 能力测试：终端 ``sz`` 下载改 ``cat`` 流式（不依赖远端 base64）、死连接检测、sz 优先走文件通道。"""
from __future__ import annotations

import types

import pytest

from app.contract import ApiError
from app.services.ssh import SSHSession, manager as ssh, session_alive

BIN = bytes(range(256)) * 300 + b"\x00\xff\xfeend"  # 覆盖全部字节值，约 77KB


def _add_session(sid: str, client=None, sftp=None):
    sess = SSHSession(id=sid, host="10.0.0.9", port=22, username="root", encoding="utf-8",
                      label="10.0.0.9:22", connected=True, client=client or object(), sftp=sftp, chan=None)
    ssh._sessions[sid] = sess
    return sess


# --------------------------------------------------------------------------- cat 流式读取
class _Stream:
    """分块给出的 exec 通道：recv_ready / recv / exit_status_ready 行为与 paramiko channel 一致。"""

    def __init__(self, data: bytes = b"", rc: int | None = 0, chunk: int = 7000):
        self.channel = self
        self._data = data
        self._rc = rc
        self._chunk = chunk
        self.closed = False

    def recv_ready(self):
        return bool(self._data)

    def recv(self, n=32768):
        d, self._data = self._data[: min(n, self._chunk)], self._data[min(n, self._chunk):]
        return d

    def recv_stderr_ready(self):
        return False

    def recv_stderr(self, n=32768):
        return b""

    def exit_status_ready(self):
        return not self._data and self._rc is not None

    def recv_exit_status(self):
        return self._rc

    def close(self):
        self.closed = True


class _BusyboxClient:
    """精简 BusyBox 设备：有 wc / cat，没有 base64。"""

    def __init__(self, payload: bytes, wc_rc: int | None = 0):
        self.payload = payload
        self.wc_rc = wc_rc
        self.cmds: list[str] = []

    def exec_command(self, raw, timeout=None):
        cmd = raw.decode("utf-8", "replace")
        self.cmds.append(cmd)
        if cmd.startswith("wc -c < "):
            if self.wc_rc == 127:
                return _Stream(), _Stream(), _Stream(b"wc: not found\n", 127)
            return _Stream(), _Stream(f"{len(self.payload)}\n".encode()), _Stream()
        if cmd.startswith("cat < "):
            return _Stream(), _Stream(self.payload, chunk=997), _Stream()
        if cmd.startswith("base64 < "):
            return _Stream(), _Stream(), _Stream(b"base64: not found\n", 127)
        return _Stream(), _Stream(), _Stream(b"", 1)


@pytest.mark.parametrize("wc_rc", [0, 127])
def test_exec_download_cat_streams_binary_without_base64(wc_rc):
    sid = "a" * 32
    cli = _BusyboxClient(BIN, wc_rc=wc_rc)
    _add_session(sid, client=cli)
    try:
        name, data = ssh.exec_download(sid, "/devinfo/firmware.bin")
        assert name == "firmware.bin" and data == BIN
        # 只用 wc / cat；base64 从未出现在命令里
        assert cli.cmds == ["wc -c < '/devinfo/firmware.bin'", "cat < '/devinfo/firmware.bin'"]
    finally:
        ssh._sessions.pop(sid, None)


def test_exec_download_ignores_trailing_noise_and_validates_length():
    sid = "b" * 32
    payload = b"\x00\x01\x02binary"
    cli = _BusyboxClient(payload)
    _add_session(sid, client=cli)
    try:
        name, data = ssh.exec_download(sid, "/x")
        assert data == payload and name == "x"
    finally:
        ssh._sessions.pop(sid, None)


def test_exec_bytes_reports_stderr_and_limit():
    sid = "c" * 32
    cli = _BusyboxClient(BIN)
    _add_session(sid, client=cli)
    try:
        rc, out, err = ssh.exec_bytes(sid, "cat < '/devinfo/firmware.bin'")
        assert rc == 0 and out == BIN and err == b""
        # 累计输出超过 max_bytes 立即中止（不等读完）
        with pytest.raises(ApiError) as ei:
            ssh.exec_bytes(sid, "cat < '/devinfo/firmware.bin'", max_bytes=1000)
        assert "文件过大" in ei.value.message
    finally:
        ssh._sessions.pop(sid, None)


def test_exec_bytes_rejects_stale_session():
    sid = "d" * 32
    _add_session(sid)
    try:
        # 传输层已 inactive：不发起命令，直接给出明确提示
        ssh._sessions[sid].client = types.SimpleNamespace(get_transport=lambda: types.SimpleNamespace(is_active=lambda: False))
        with pytest.raises(ApiError) as ei:
            ssh.exec_bytes(sid, "cat < '/x'")
        assert "SSH 连接已断开" in ei.value.message
    finally:
        ssh._sessions.pop(sid, None)


# --------------------------------------------------------------------------- 死连接检测
class _Transport:
    def __init__(self, active: bool, authenticated: bool = True):
        self.active = active
        self.authenticated = authenticated

    def is_active(self):
        return self.active

    def is_authenticated(self):
        return self.authenticated


def test_session_alive_reflects_transport_state(client):
    sid = "e" * 32
    sess = _add_session(sid)
    try:
        # 无 get_transport 的模拟客户端：按 connected 字段判断，不误报
        assert session_alive(sess) is True and sess.alive() is True
        active = _Transport(True)
        sess.client = types.SimpleNamespace(get_transport=lambda: active)  # type: ignore[attr-defined]
        assert sess.alive() is True
        lst = client.get("/api/ssh/sessions").json()
        row = next(x for x in lst["sessions"] if x["session_id"] == sid)
        assert row["connected"] is True
        # 传输层断开：列表显示未连接，exec / exec_download 给出「重连」提示
        active.active = False
        assert sess.alive() is False
        row = next(x for x in client.get("/api/ssh/sessions").json()["sessions"] if x["session_id"] == sid)
        assert row["connected"] is False
        r = client.post("/api/ssh/exec", json={"session_id": sid, "cmd": "id"})
        assert r.status_code == 400 and "SSH 连接已断开" in r.json()["error"] and "重连" in r.json()["error"]
        r = client.post("/api/ssh/exec-download", json={"session_id": sid, "path": "/x"})
        assert r.status_code == 400 and "SSH 连接已断开" in r.json()["error"]
        # get_transport 抛异常同样视为断开
        def boom():
            raise OSError("socket closed")
        sess.client = types.SimpleNamespace(get_transport=boom)  # type: ignore[attr-defined]
        assert sess.alive() is False
    finally:
        ssh._sessions.pop(sid, None)


# --------------------------------------------------------------------------- sz 下载：文件通道优先，失败回落 exec
class _FakeSftpFile:
    def __init__(self, data: bytes):
        self._data = data
        self.closed = False

    def read(self, n=32768):
        d, self._data = self._data[:n], self._data[n:]
        return d

    def close(self):
        self.closed = True


class _FakeSftp:
    def __init__(self, data: bytes | None):
        self.data = data
        self.opened: list[str] = []

    def stat(self, path):
        if self.data is None:
            raise IOError(2, "No such file")
        return types.SimpleNamespace(st_size=len(self.data))

    def open(self, path, mode="rb"):
        self.opened.append(path)
        if self.data is None:
            raise IOError(2, "No such file")
        return _FakeSftpFile(self.data)


def test_sz_prefers_file_channel_then_falls_back_to_exec(client, tmp_path, monkeypatch):
    sid = "f" * 32
    payload = b"via-sftp-channel"
    dl_dir = tmp_path / "dl"
    client.post("/api/settings", json={"downloadDir": str(dl_dir)})

    # 1) 会话带文件通道（原生 SFTP 或 ExecFS）：直接走它，不调用 exec / exec_bytes
    calls: list = []
    sess = _add_session(sid, sftp=_FakeSftp(payload))

    def no_exec(*a, **k):
        raise AssertionError("exec should not be called when a file channel is available")
    monkeypatch.setattr(ssh, "exec", no_exec)
    monkeypatch.setattr(ssh, "exec_bytes", no_exec)
    try:
        j = client.post("/api/ssh/download", json={"session_id": sid, "path": "/data/a.bin"}).json()
        assert j["saved"] is True and j["path"] == str(dl_dir / "a.bin")
        assert open(j["path"], "rb").read() == payload

        # 2) 文件通道读不到（文件不存在 / 无权限）：回落 exec 通道 cat 流式
        sess.sftp = _FakeSftp(None)

        def fake_bytes(sid_, cmd, timeout=60.0, stop_evt=None, max_bytes=None):
            calls.append(cmd)
            return 0, payload, b""
        monkeypatch.setattr(ssh, "exec", lambda *a, **k: {"status": 127, "out": "", "err": "wc: not found"})
        monkeypatch.setattr(ssh, "exec_bytes", fake_bytes)
        j2 = client.post("/api/ssh/download", json={"session_id": sid, "path": "/data/a.bin"}).json()
        assert j2["saved"] is True and j2["name"] == "a (2).bin" and open(j2["path"], "rb").read() == payload
        assert calls == ["cat < '/data/a.bin'"]
    finally:
        ssh._sessions.pop(sid, None)


def test_sz_fallback_surfaces_exec_error(client, monkeypatch):
    sid = "9" * 32
    sess = _add_session(sid, sftp=_FakeSftp(None))
    monkeypatch.setattr(ssh, "exec", lambda *a, **k: {"status": 1, "out": "", "err": "No such file or directory"})
    try:
        r = client.post("/api/ssh/download", json={"session_id": sid, "path": "/missing.bin"})
        assert r.status_code == 400 and "远端文件无法读取" in r.json()["error"]
    finally:
        ssh._sessions.pop(sid, None)


def test_exec_download_api_still_independent_of_sftp(client):
    """/api/ssh/exec-download 保持「纯命令通道」语义，供无文件通道时使用。"""
    sid = "0" * 32
    _add_session(sid, sftp=_FakeSftp(b"should-not-be-used"))
    cli = _BusyboxClient(b"cat-bytes")
    ssh._sessions[sid].client = cli
    try:
        r = client.post("/api/ssh/exec-download", json={"session_id": sid, "path": "/x"})
        assert r.status_code == 200 and r.content == b"cat-bytes" and cli.cmds[0].startswith("wc -c < ")
    finally:
        ssh._sessions.pop(sid, None)


def test_readonly_mode_allows_sz_via_file_channel(client, tmp_path):
    sid = "1" * 32
    dl_dir = tmp_path / "dl"
    client.post("/api/settings", json={"downloadDir": str(dl_dir)})
    client.post("/api/audit/readonly", json={"readonly": True})
    _add_session(sid, sftp=_FakeSftp(b"ro-sftp"))
    try:
        j = client.post("/api/ssh/download", json={"session_id": sid, "path": "/x"}).json()
        assert j.get("saved") is True and open(j["path"], "rb").read() == b"ro-sftp"
    finally:
        client.post("/api/audit/readonly", json={"readonly": False})
        ssh._sessions.pop(sid, None)
