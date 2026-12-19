# -*- coding: utf-8 -*-
"""协议模块测试：用假客户端验证 Modbus / S7 / 串口 的完整业务链路。"""
from __future__ import annotations

import struct
import time
from types import SimpleNamespace

import pytest

from app.services import modbus as modbus_mod
from app.services import s7 as s7_mod
from app.services import serial_service as serial_mod


# ---------------- 假客户端 ----------------
class FakeModbus:
    def __init__(self, cfg):
        self.cfg = cfg
        self.regs: dict[int, int] = {}
        self.inputs: dict[int, int] = {}
        self.coils: dict[int, bool] = {}
        self.discrete: dict[int, bool] = {}
        self.closed = False

    def connect(self):
        return True

    def close(self):
        self.closed = True

    @staticmethod
    def _resp(values):
        return SimpleNamespace(values=values, isError=lambda: False)

    def read_holding_registers(self, address, count=1, device_id=1):
        return self._resp([self.regs.get(address + i, 0) for i in range(count)])

    def read_input_registers(self, address, count=1, device_id=1):
        return self._resp([self.inputs.get(address + i, 0) for i in range(count)])

    def read_coils(self, address, count=1, device_id=1):
        return self._resp([self.coils.get(address + i, False) for i in range(count)])

    def read_discrete_inputs(self, address, count=1, device_id=1):
        return self._resp([self.discrete.get(address + i, False) for i in range(count)])

    def write_register(self, address, value, device_id=1):
        self.regs[address] = int(value)
        return self._resp([value])

    def write_coil(self, address, value, device_id=1):
        self.coils[address] = bool(value)
        return self._resp([bool(value)])


@pytest.fixture()
def mb(client, monkeypatch):
    fake = FakeModbus({})
    monkeypatch.setattr(modbus_mod.manager, "_factory", lambda cfg: fake)
    yield fake
    modbus_mod.manager._factory = None
    modbus_mod.manager.disconnect()


def test_modbus_tcp_roundtrip(client, mb):
    r = client.post("/api/modbus/connect", json={"mode": "tcp", "host": "10.0.0.5", "port": 502, "timeout": 2})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["ok"] and d["mode"] == "tcp" and d["host"] == "10.0.0.5" and d["port"] == 502

    mb.regs[10], mb.regs[11] = 1234, 65535
    mb.coils[3] = True
    mb.discrete[3] = False

    d = client.post("/api/modbus/read", json={"kind": "holding", "addr": 10, "count": 2}).json()
    assert d["ok"] and d["values"] == [1234, 65535]
    d = client.post("/api/modbus/read", json={"kind": "coil", "addr": 3, "count": 1}).json()
    assert d["values"] == [True]

    d = client.post("/api/modbus/write", json={"kind": "holding", "addr": 5, "value": 4321}).json()
    assert d["ok"] and mb.regs[5] == 4321
    d = client.post("/api/modbus/write", json={"kind": "coil", "addr": 2, "value": True}).json()
    assert d["ok"] and mb.coils[2] is True

    st = client.get("/api/modbus/status").json()
    assert st["ok"] and st["connected"] is True and st["mode"] == "tcp"

    # 非法输入
    assert client.post("/api/modbus/read", json={"kind": "bogus", "addr": 0}).status_code == 400
    assert client.post("/api/modbus/read", json={"kind": "holding", "addr": -1}).status_code == 400
    assert client.post("/api/modbus/read", json={"kind": "holding", "addr": 0, "count": 126}).status_code == 400
    assert client.post("/api/modbus/write", json={"kind": "holding", "addr": 0, "value": 70000}).status_code == 400
    assert client.post("/api/modbus/write", json={"kind": "input", "addr": 0, "value": 1}).status_code == 400

    client.post("/api/modbus/disconnect")
    assert mb.closed is True
    assert client.get("/api/modbus/status").json()["connected"] is False
    assert client.post("/api/modbus/read", json={"kind": "holding", "addr": 0}).status_code == 400


def test_modbus_points_persist(client):
    body = {
        "points": [
            {"addr": 0, "kind": "holding", "note": "温度"},
            {"addr": 1, "kind": "coil", "note": ""},
            {"addr": 99999, "kind": "holding", "note": "越界丢弃"},
            {"addr": "x", "kind": "holding", "note": "非法丢弃"},
        ],
        "form": {"host": "127.0.0.1", "port": 502, "timeout": 3, "mode": "tcp"},
        "displayMode": "hex",
    }
    d = client.post("/api/modbus/points", json=body).json()
    assert d["ok"] and len(d["points"]) == 2 and d["displayMode"] == "hex"
    d = client.get("/api/modbus/points").json()
    assert d["ok"] and d["points"] == body["points"][:2]
    assert d["form"]["host"] == "127.0.0.1" and d["displayMode"] == "hex"


# ---------------- S7 ----------------
class FakeS7:
    def __init__(self, cfg):
        self.cfg = cfg
        self.mem: dict[tuple[int, int], bytearray] = {}
        self.connected = False

    def connect(self, host, rack, slot, port):
        if host == "bad-host":
            raise OSError("connection refused")
        self.connected = True
        return self

    def disconnect(self):
        self.connected = False

    def get_pdu_length(self):
        return 240

    def _buf(self, area, db):
        key = (getattr(area, "value", area), db)
        return self.mem.setdefault(key, bytearray(256))

    def read_area(self, area, db, start, size, word_len=None):
        return bytearray(self._buf(area, db)[start:start + size])

    def write_area(self, area, db, start, data, word_len=None):
        buf = self._buf(area, db)
        buf[start:start + len(data)] = bytes(data)
        return len(data)


@pytest.fixture()
def plc(client, monkeypatch):
    fake = FakeS7({})
    monkeypatch.setattr(s7_mod.manager, "_factory", lambda cfg: fake)
    yield fake
    s7_mod.manager._factory = None
    s7_mod.manager.disconnect()


def test_s7_connect_and_read_write(client, plc):
    r = client.post("/api/s7/connect", json={"host": "192.168.0.1", "port": 102, "rack": 0, "slot": 1})
    d = r.json()
    assert r.status_code == 200 and d["ok"] and d["pdu"] == 240 and d["rack"] == 0

    # WORD（AUTO 由 DBW 推导）大端
    d = client.post("/api/s7/write", json={"address": "DB1.DBW0", "value": 4660, "value_type": "AUTO", "count": 1}).json()
    assert d["ok"] and d["type"] == "WORD"
    d = client.post("/api/s7/read", json={"address": "DB1.DBW0", "count": 1, "value_type": "AUTO"}).json()
    assert d["ok"] and d["type"] == "WORD" and d["values"] == [4660]

    # REAL
    d = client.post("/api/s7/write", json={"address": "DB1.DBD4", "value": 1.5, "value_type": "REAL", "count": 1}).json()
    assert d["ok"]
    d = client.post("/api/s7/read", json={"address": "DB1.DBD4", "count": 1, "value_type": "REAL"}).json()
    assert d["values"] == pytest.approx([1.5])

    # BOOL 位写入（读改写）：DBX0.0..DBX0.7 → 0b10001101 = 0x8D
    bits = [1, 0, 1, 1, 0, 0, 0, 1]
    d = client.post("/api/s7/write", json={"address": "DB1.DBX0.0", "value": bits, "value_type": "AUTO", "count": 8}).json()
    assert d["ok"] and d["type"] == "BOOL"
    d = client.post("/api/s7/read", json={"address": "DB1.DBX0.0", "count": 8, "value_type": "AUTO"}).json()
    assert d["values"] == bits
    # 位写入不能破坏同字节之外的数据：byte0=0x8D, byte1=0x34
    raw = client.post("/api/s7/read-bytes", json={"address": "DB1.DBB0", "length": 4}).json()
    assert raw["ok"] and raw["raw"] == "8D340000" and raw["length"] == 4

    # 批量
    d = client.post("/api/s7/read-many", json={"items": [
        {"address": "DB1.DBW0", "count": 1, "value_type": "AUTO"},
        {"address": "DB1.DBD4", "count": 1, "value_type": "REAL"},
        {"address": "BAD", "count": 1, "value_type": "AUTO"},
    ]}).json()
    assert d["ok"] and len(d["results"]) == 3
    assert d["results"][0]["ok"] and d["results"][0]["values"] == [0x8D34]
    assert d["results"][1]["ok"] and d["results"][1]["values"] == pytest.approx([1.5])
    assert d["results"][2]["ok"] is False and d["results"][2]["error"]

    # 非法写入
    assert client.post("/api/s7/write", json={"address": "DB1.DBW0", "value": 70000, "count": 1}).status_code == 400
    assert client.post("/api/s7/write", json={"address": "DB1.DBW0", "value": [1, 2], "count": 2}).status_code == 200
    assert client.post("/api/s7/write", json={"address": "DB1.DBW0", "value": [1, 2], "count": 1}).status_code == 400
    assert client.post("/api/s7/read", json={"address": "DB1.DBX0", "count": 1}).status_code == 400
    assert client.post("/api/s7/read", json={"address": "DB1.DBW0", "value_type": "NOPE"}).status_code == 400

    st = client.get("/api/s7/status").json()
    assert st["connected"] is True and st["slot"] == 1
    client.post("/api/s7/disconnect")
    assert client.get("/api/s7/status").json()["connected"] is False


def test_s7_connect_failure_and_points(client, plc):
    d = client.post("/api/s7/connect", json={"host": "bad-host"}).json()
    assert d["ok"] is False and "S7 连接失败" in d["error"]
    assert client.post("/api/s7/connect", json={"host": ""}).status_code == 400

    body = {
        "points": [
            {"address": "DB1.DBW0", "type": "AUTO", "count": 1, "note": "速度"},
            {"address": "", "type": "WORD", "count": 1},
        ],
        "form": {"host": "192.168.0.1", "port": 102, "rack": 0, "slot": 1, "timeout": 3},
        "displayMode": "bits",
        "intervalMs": 500,
    }
    d = client.post("/api/s7/points", json=body).json()
    assert d["ok"] and len(d["points"]) == 1 and d["intervalMs"] == 500
    d = client.get("/api/s7/points").json()
    assert d["ok"] and d["points"][0]["address"] == "DB1.DBW0" and d["displayMode"] == "bits"


# ---------------- 串口 ----------------
class FakeSerial:
    def __init__(self, **kw):
        self.kw = kw
        self.written: list[bytes] = []
        self.chunks: list[bytes] = []
        self.closed = False
        self.fail = False
        self.in_waiting = 0

    def read(self, n=1):
        if self.fail:
            raise OSError("device removed")
        if self.chunks:
            return self.chunks.pop(0)
        return b""

    def write(self, data):
        self.written.append(bytes(data))
        return len(data)

    def flush(self):
        pass

    def close(self):
        self.closed = True


@pytest.fixture()
def sport(client, monkeypatch):
    holder: dict = {}

    def factory(**kw):
        s = FakeSerial(**kw)
        holder["ser"] = s
        return s

    monkeypatch.setattr(serial_mod.manager, "_factory", factory)
    yield holder
    serial_mod.manager._factory = None
    serial_mod.manager.disconnect()


def test_serial_connect_send_status(client, sport):
    d = client.post("/api/serial/connect", json={
        "port": "COM9", "baudrate": 115200, "bytesize": 8, "parity": "N", "stopbits": 1, "encoding": "utf-8"
    }).json()
    assert d["ok"] and d["port"] == "COM9" and d["baudrate"] == 115200

    d = client.post("/api/serial/send", json={"text": "AT", "hex": False, "newline": True}).json()
    assert d["ok"] and d["bytes"] == 4 and sport["ser"].written == [b"AT\r\n"]

    d = client.post("/api/serial/send", json={"text": "01 03 00 00 00 0A C5 CD", "hex": True, "newline": False}).json()
    assert d["ok"] and d["bytes"] == 8 and sport["ser"].written[-1] == bytes.fromhex("01030000000AC5CD")

    d = client.post("/api/serial/encoding", json={"encoding": "gbk"}).json()
    assert d["ok"] and d["encoding"] == "gbk"
    d = client.post("/api/serial/send", json={"text": "中文", "hex": False, "newline": False}).json()
    assert d["ok"] and sport["ser"].written[-1] == "中文".encode("gbk")

    st = client.get("/api/serial/status").json()
    assert st["ok"] and st["connected"] is True and st["meta"]["encoding"] == "gbk"
    assert st["stats"]["tx"] == 4 + 8 + 4

    # 非法参数
    assert client.post("/api/serial/connect", json={"port": ""}).status_code == 400
    assert client.post("/api/serial/connect", json={"port": "COM9", "parity": "X"}).status_code == 400
    assert client.post("/api/serial/encoding", json={"encoding": "no-such-codec"}).status_code == 400
    assert client.post("/api/serial/send", json={"text": "ABC", "hex": True}).status_code == 400

    client.post("/api/serial/disconnect")
    assert sport["ser"].closed is True
    assert client.post("/api/serial/send", json={"text": "x"}).status_code == 400


def test_serial_websocket_stream(client, sport):
    d = client.post("/api/serial/connect", json={"port": "COM9", "baudrate": 9600}).json()
    assert d["ok"]
    with client.websocket_connect("/api/serial/stream") as ws:
        sport["ser"].chunks.append(b"hello ")
        assert ws.receive_bytes() == b"hello "
        sport["ser"].chunks.append(b"\x01\x02")
        assert ws.receive_bytes() == b"\x01\x02"
        # 读线程异常 → 广播 closed JSON
        sport["ser"].fail = True
        ev = ws.receive_json()
        assert ev["type"] == "closed" and "串口已断开" in ev["message"]
    st = client.get("/api/serial/status").json()
    assert st["connected"] is False
