# -*- coding: utf-8 -*-
"""协议层契约测试：Modbus / S7 / 串口 / SSH 终端 WS（全部使用假客户端，不依赖真实设备）。"""
from __future__ import annotations

import json
import queue
import threading
import time

import pytest

from app.services import audit
from app.services.modbus import manager as mb
from app.services.s7 import manager as s7
from app.services.serial_service import manager as serial
from app.services.ssh import SSHSession, manager as ssh


# ---------------- Modbus ----------------
class _MBResp:
    def __init__(self, registers=None, bits=None):
        self.registers = registers or []
        self.bits = bits or []

    def isError(self):
        return False


class FakeModbus:
    def __init__(self):
        self.regs = {0: 11, 1: 22, 2: 33, 3: 44, 5: 66, 6: 77}
        self.coils = {0: False, 1: True, 2: False, 3: True, 4: False}
        self.closed = False

    def connect(self):
        return True

    def close(self):
        self.closed = True

    def read_holding_registers(self, address, count, device_id=1):
        return _MBResp(registers=[self.regs.get(address + i, 0) for i in range(count)])

    def read_input_registers(self, address, count, device_id=1):
        vals = [7, 8, 9, 10]
        return _MBResp(registers=vals[:count])

    def read_coils(self, address, count, device_id=1):
        return _MBResp(bits=[self.coils.get(address + i, False) for i in range(count)])

    def read_discrete_inputs(self, address, count, device_id=1):
        return _MBResp(bits=[i % 2 == 0 for i in range(count)])

    def write_register(self, address, value, device_id=1):
        self.regs[address] = value
        return _MBResp()

    def write_coil(self, address, value, device_id=1):
        self.coils[address] = bool(value)
        return _MBResp()


@pytest.fixture()
def fake_mb(monkeypatch):
    c = FakeModbus()
    monkeypatch.setattr(mb, "_factory", lambda cfg: c)
    yield c
    mb.disconnect()


def test_modbus_contract_and_audit(client, fake_mb):
    r = client.post("/api/modbus/connect", json={"mode": "tcp", "host": "127.0.0.1", "port": 1502, "timeout": 3})
    assert r.json() == {"connected": True, "mode": "tcp", "host": "127.0.0.1", "port": 1502}
    assert client.get("/api/modbus/status").json() == {"connected": True, "meta": {"mode": "tcp", "host": "127.0.0.1", "port": 1502}}

    r = client.post("/api/modbus/read", json={"kind": "holding", "addr": 0, "count": 4})
    assert r.json() == {"values": [11, 22, 33, 44]}
    assert client.post("/api/modbus/read", json={"kind": "input", "addr": 0, "count": 4}).json() == {"values": [7, 8, 9, 10]}
    assert client.post("/api/modbus/read", json={"kind": "coil", "addr": 0, "count": 4}).json() == {"values": [0, 1, 0, 1]}
    assert client.post("/api/modbus/read", json={"kind": "discrete", "addr": 0, "count": 4}).json() == {"values": [1, 0, 1, 0]}

    assert client.post("/api/modbus/write", json={"kind": "holding", "addr": 5, "value": "1234"}).json() == {"ok": True}
    assert fake_mb.regs[5] == 1234
    assert client.post("/api/modbus/read", json={"kind": "holding", "addr": 5, "count": 1}).json() == {"values": [1234]}
    assert client.post("/api/modbus/write", json={"kind": "coil", "addr": 4, "value": 1}).json() == {"ok": True}
    assert client.post("/api/modbus/read", json={"kind": "coil", "addr": 4, "count": 1}).json() == {"values": [1]}

    logs = client.get("/api/audit/logs", params={"proto": "modbus"}).json()["logs"]
    w = [l for l in logs if l["action"] == "write" and l["ok"]][0]
    assert w["proto"] == "modbus" and w["target"] == "coil:4" and w["new_value"] == "1" and w["host"] == "127.0.0.1:1502"
    w5 = [l for l in logs if l["action"] == "write" and l["ok"] and l["target"] == "holding:5"][0]
    assert w5["old_value"] == "[66]" and w5["new_value"] == "1234"

    # 写入非数字 → 400 且记失败审计
    r = client.post("/api/modbus/write", json={"kind": "holding", "addr": 6, "value": [1, 2]})
    assert r.status_code == 400 and "寄存器值必须是数字" in r.json()["error"]
    bad = [l for l in client.get("/api/audit/logs", params={"proto": "modbus", "only_failed": "true"}).json()["logs"] if l["target"] == "holding:6"]
    assert bad and bad[0]["new_value"] == "[1, 2]"

    # 只读模式拦截写入并记审计
    client.post("/api/audit/readonly", json={"readonly": True})
    r = client.post("/api/modbus/write", json={"kind": "holding", "addr": 5, "value": 1})
    assert r.status_code == 400 and "只读模式已开启" in r.json()["error"] and fake_mb.regs[5] == 1234
    client.post("/api/audit/readonly", json={"readonly": False})

    # 点位表默认值 + 保存
    pts = client.get("/api/modbus/points").json()
    assert pts["displayMode"] == "hex" and len(pts["points"]) == 12 and pts["form"]["port"] == 1502
    body = {"points": [{"addr": 7, "kind": "coil", "note": "n7"}],
            "form": {**pts["form"], "pollInterval": 800}, "displayMode": "dec"}
    assert client.post("/api/modbus/points", json=body).json() == {"ok": True}
    pts2 = client.get("/api/modbus/points").json()
    assert pts2["points"] == [{"addr": 7, "kind": "coil", "note": "n7"}] and pts2["displayMode"] == "dec"
    assert pts2["form"]["pollInterval"] == 800
    # 点位表存设置里，/api/settings 同步可见
    s = client.get("/api/settings").json()
    assert s["modbusDisplay"] == "dec" and s["modbusPoints"] == pts2["points"]

    assert client.post("/api/modbus/disconnect", json={}).json() == {"ok": True}
    assert client.get("/api/modbus/status").json() == {"connected": False, "meta": {}}
    r = client.post("/api/modbus/read", json={"kind": "holding", "addr": 0, "count": 1})
    assert r.status_code == 400 and r.json()["error"] == "Modbus 未连接"


# ---------------- S7 ----------------
class FakeS7:
    def __init__(self):
        self.db = bytearray(64)
        self.db[0:2] = (1234).to_bytes(2, "big")
        self.db[4:6] = (4321).to_bytes(2, "big")
        self.mem = {("MK", 0): bytearray(32), ("PE", 0): bytearray(32), ("PA", 0): bytearray(32)}
        self.meta = {}

    def connect(self, host, rack, slot, port=102):
        self.meta = {"host": host, "rack": rack, "slot": slot, "port": port}

    def get_pdu_length(self):
        return 480

    def disconnect(self):
        self.meta = {}

    def destroy(self):
        pass

    def _buf(self, area, db):
        name = getattr(area, "name", str(area))
        if "DB" in name.upper() and db:
            return self.db
        for k in self.mem:
            if k[0] in name.upper():
                return self.mem[k]
        return self.db

    def read_area(self, area, db, start, size):
        b = self._buf(area, db)
        return bytearray(b[start:start + size])

    def write_area(self, area, db, start, data):
        b = self._buf(area, db)
        b[start:start + len(data)] = bytes(data)


@pytest.fixture()
def fake_s7(monkeypatch):
    c = FakeS7()
    monkeypatch.setattr(s7, "_factory", lambda cfg: c)
    yield c
    s7.disconnect()


def test_s7_contract_and_points(client, fake_s7):
    r = client.post("/api/s7/connect", json={"host": "127.0.0.1", "port": 1102, "rack": 0, "slot": 1})
    assert r.json() == {"connected": True, "host": "127.0.0.1", "port": 1102, "rack": 0, "slot": 1, "pdu": 480}
    assert client.get("/api/s7/status").json()["meta"]["pdu"] == 480

    r = client.post("/api/s7/read", json={"address": "DB1.DBW0", "count": 1, "value_type": "AUTO"}).json()
    assert r == {"address": "DB1.DBW0", "type": "WORD", "values": [1234], "raw": "04d2"}
    r = client.post("/api/s7/read", json={"address": "M0.0", "count": 8, "value_type": "AUTO"}).json()
    assert r["type"] == "BOOL" and r["values"] == [0] * 8 and r["raw"] == "00"

    assert client.post("/api/s7/write", json={"address": "DB1.DBW0", "value": 4321, "value_type": "AUTO", "count": 1}).json() == {"ok": True}
    assert client.post("/api/s7/read", json={"address": "DB1.DBW0", "count": 1, "value_type": "AUTO"}).json()["values"] == [4321]

    many = client.post("/api/s7/read-many", json={"items": [
        {"address": "DB1.DBW0", "count": 1, "value_type": "AUTO"},
        {"address": "XX9", "count": 1},
    ]}).json()
    res = many["results"]
    assert res[0]["ok"] is True and res[0]["values"] == [4321] and res[0]["raw"] == "10e1"
    assert res[1] == {"address": "XX9", "ok": False, "error": res[1]["error"]}
    assert "无法识别的 S7 地址" in res[1]["error"]

    rb = client.post("/api/s7/read-bytes", json={"address": "DB1.DBB0", "length": 4}).json()
    assert rb == {"address": "DB1.DBB0", "type": "BYTE", "values": [16, 225, 0, 0], "raw": "10e10000"}

    r = client.post("/api/s7/read", json={"address": "XX9", "count": 1})
    assert r.status_code == 400 and "无法识别的 S7 地址" in r.json()["error"]

    logs = [l for l in client.get("/api/audit/logs", params={"proto": "s7"}).json()["logs"] if l["action"] == "write" and l["ok"]]
    assert logs and logs[0]["target"] == "DB1.DBW0" and logs[0]["new_value"] == "4321" and logs[0]["host"] == "127.0.0.1:1102"

    pts = client.get("/api/s7/points").json()
    assert [p["address"] for p in pts["points"]] == ["DB1.DBW0", "M0.0"]
    assert pts["displayMode"] == "hex" and pts["intervalMs"] == 1000 and pts["form"]["port"] == 1102
    assert client.post("/api/s7/points", json={"points": [{"address": "DB1.DBW0", "type": "AUTO", "count": 1, "note": ""}],
                                               "displayMode": "dec", "intervalMs": 1500}).json() == {"ok": True}
    pts2 = client.get("/api/s7/points").json()
    assert len(pts2["points"]) == 1 and pts2["displayMode"] == "dec" and pts2["intervalMs"] == 1500
    assert client.get("/api/settings").json()["s7Interval"] == 1500
    assert client.post("/api/s7/disconnect", json={}).json() == {"ok": True}
    assert client.get("/api/s7/status").json() == {"connected": False, "meta": {}}


# ---------------- 串口 ----------------
class FakeSerial:
    def __init__(self, **kw):
        self.kw = kw
        self.closed = False
        self.written = b""
        self.in_waiting = 0
        self._rx = b""

    def read(self, n=1):
        if self._rx:
            data, self._rx = self._rx[:n], self._rx[n:]
            return data
        time.sleep(0.01)
        return b""

    def write(self, data):
        self.written += bytes(data)
        return len(data)

    def flush(self):
        pass

    def close(self):
        self.closed = True


def test_serial_contract(client, monkeypatch):
    ports = client.get("/api/serial/ports").json()
    assert "ports" in ports
    for p in ports["ports"]:
        assert set(p) == {"device", "description", "label"} and p["label"].startswith(p["device"])

    monkeypatch.setattr(serial, "_factory", None)
    r = client.post("/api/serial/connect", json={"port": ""})
    assert r.status_code == 400 and r.json()["error"].startswith("打开串口失败")

    def fail_factory(**kw):
        raise RuntimeError(f"could not open port {kw.get('port')}")

    monkeypatch.setattr(serial, "_factory", fail_factory)
    r = client.post("/api/serial/connect", json={"port": "COM4", "baudrate": 115200})
    assert r.status_code == 400 and r.json()["error"] == "打开串口失败: could not open port COM4"

    r = client.post("/api/serial/send", json={"text": "hello", "hex": False, "newline": False})
    assert r.status_code == 400 and r.json()["error"] == "串口未打开"

    holder = {}

    def ok_factory(**kw):
        ser = FakeSerial(**kw)
        holder["ser"] = ser
        return ser

    monkeypatch.setattr(serial, "_factory", ok_factory)
    r = client.post("/api/serial/connect", json={"port": "COM9", "baudrate": 115200, "bytesize": 8, "parity": "N", "stopbits": 1})
    j = r.json()
    assert j["connected"] is True and j["port"] == "COM9" and j["baudrate"] == 115200 and j["encoding"] == "utf-8"
    st = client.get("/api/serial/status").json()
    assert st["connected"] is True and st["meta"]["port"] == "COM9" and st["stats"] == {"tx": 0, "rx": 0}

    r = client.post("/api/serial/send", json={"text": "AT", "hex": False, "newline": True})
    assert r.json()["bytes"] == 4 and r.json()["hex"] == "41 54 0D 0A"
    assert holder["ser"].written == b"AT\r\n"
    assert client.post("/api/serial/send", json={"text": "01 0A", "hex": True}).json()["bytes"] == 2
    assert client.get("/api/serial/status").json()["stats"]["tx"] == 6
    assert client.post("/api/serial/encoding", json={"encoding": "gbk"}).json() == {"ok": True, "encoding": "gbk"}
    logs = [l for l in client.get("/api/audit/logs", params={"proto": "serial"}).json()["logs"] if l["ok"]]
    assert logs and logs[0]["action"] == "send" and logs[0]["target"] == "01 0A"

    # WebSocket 串口流：二进制帧 = 收到的原始字节
    with client.websocket_connect("/api/serial/stream") as ws:
        serial._broadcast(b"\x01\x02\x03")
        assert ws.receive_bytes() == b"\x01\x02\x03"
        serial._broadcast({"type": "closed", "message": "串口已断开"})
        assert json.loads(ws.receive_text())["type"] == "closed"

    assert client.post("/api/serial/disconnect", json={}).json() == {"ok": True}
    assert client.get("/api/serial/status").json()["connected"] is False


# ---------------- SSH 终端 WS / exec ----------------
class FakeChan:
    def __init__(self, welcome: bytes):
        self.out: list[bytes] = [welcome]
        self.sent: list[bytes] = []
        self.resizes: list[tuple[int, int]] = []
        self.closed = False

    def recv_ready(self):
        return bool(self.out)

    def recv(self, n=65536):
        return self.out.pop(0) if self.out else b""

    def recv_stderr_ready(self):
        return False

    def recv_stderr(self, n=65536):
        return b""

    def exit_status_ready(self):
        return False

    def send(self, data):
        if isinstance(data, str):
            data = data.encode()
        self.sent.append(bytes(data))

    def resize_pty(self, width=80, height=24):
        self.resizes.append((width, height))

    def close(self):
        self.closed = True


class _Stream:
    def __init__(self, data: bytes):
        self._data = data
        self.channel = self
        self.closed = False

    def read(self, n=-1):
        d, self._data = self._data, b""
        return d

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
        return not self._data

    def recv_exit_status(self):
        return 0

    def close(self):
        self.closed = True


class FakeSSHClient:
    def __init__(self, chan: FakeChan, out: bytes = b""):
        self.chan = chan
        self.out = out
        self.execs: list[bytes] = []

    def invoke_shell(self, term="xterm", width=80, height=24):
        return self.chan

    def exec_command(self, raw, timeout=None):
        self.execs.append(raw)
        return _Stream(b""), _Stream(self.out), _Stream(b"")

    def get_transport(self):
        return None

    def close(self):
        pass


def test_ssh_terminal_ws_binary_protocol_and_exec(client):
    chan = FakeChan(b"Welcome\r\nuser@host:~$ ")
    client_obj = FakeSSHClient(chan, out=b"hi\r\n")
    sess = SSHSession(id="b" * 32, host="10.0.0.5", port=22, username="root", encoding="utf-8",
                      label="10.0.0.5:22", connected=True, client=client_obj, sftp=None, chan=chan)
    ssh._sessions[sess.id] = sess
    ssh._active_id = sess.id
    try:
        # exec
        r = client.post("/api/ssh/exec", json={"session_id": sess.id, "cmd": "echo hi", "timeout": 5}).json()
        assert r == {"status": 0, "out": "hi\r\n", "err": ""}
        logs = [l for l in client.get("/api/audit/logs", params={"proto": "ssh"}).json()["logs"] if l["action"] == "exec"]
        assert logs and logs[0]["target"] == "echo hi" and logs[0]["new_value"] == "exit=0"

        with client.websocket_connect(f"/api/ssh/terminal?session_id={sess.id}") as ws:
            assert ws.receive_bytes() == b"Welcome\r\nuser@host:~$ "
            ws.send_text("ls -l\r")                       # 纯文本 = 键盘输入
            ws.send_text(json.dumps({"type": "resize", "cols": 120, "rows": 40}))
            chan.out.append(b"file.txt\r\n")
            assert ws.receive_bytes() == b"file.txt\r\n"
            deadline = time.time() + 2
            while time.time() < deadline and (not chan.sent or not chan.resizes):
                time.sleep(0.02)
            assert b"".join(chan.sent) == b"ls -l\r"
            assert chan.resizes == [(120, 40)]
        # 会话元信息 / 列表契约
        ss = client.get("/api/ssh/sessions").json()
        item = ss["sessions"][0]
        assert set(item) == {"session_id", "connected", "meta", "sftp", "sftp_error", "sftp_mode"}
        assert item["meta"] == {"host": "10.0.0.5", "port": 22, "username": "root", "encoding": "utf-8"}
        assert ss["active"] == sess.id
        assert client.post("/api/ssh/activate", json={"session_id": sess.id}).json() == {"ok": True}
        r = client.post("/api/ssh/encoding", json={"session_id": sess.id, "encoding": "gbk"}).json()
        assert r == {"ok": True, "encoding": "gbk"}
    finally:
        ssh._sessions.pop(sess.id, None)
        ssh._active_id = None
