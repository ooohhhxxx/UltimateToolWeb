# -*- coding: utf-8 -*-
"""v1.1.27 能力测试：Modbus 错误提示中文化（异常码 / 断线重连 / 无响应 / 连接失败）与真实 socket 设备联调。"""
from __future__ import annotations

import socket
import struct
import threading

import pytest

from app.services.modbus import manager as mb


@pytest.fixture()
def modbus_env(monkeypatch):
    """每个用例结束后断开并还原工厂钩子。"""
    yield monkeypatch
    mb.disconnect()
    monkeypatch.setattr(mb, "_factory", None)


def _connect(client, host="10.0.0.5", port=502):
    r = client.post("/api/modbus/connect", json={"mode": "tcp", "host": host, "port": port, "timeout": 1})
    assert r.status_code == 200, r.text
    return r.json()


class _ExcResp:
    def __init__(self, code: int, fc: int = 3):
        self.exception_code = code
        self.function_code = fc | 0x80

    def isError(self):
        return True


class _BaseClient:
    connected = True

    def __init__(self):
        self.closed = False
        self.connect_calls = 0
        self.connect_ok = True

    def connect(self):
        self.connect_calls += 1
        self.connected = bool(self.connect_ok)
        return self.connect_ok

    def close(self):
        self.closed = True
        self.connected = False

    def write_register(self, address, value, device_id=1):
        return _ExcResp(2, 6)


# --------------------------------------------------------------------------- 异常码翻译
@pytest.mark.parametrize("code,name,hint", [
    (1, "非法功能", "不支持该功能码"),
    (2, "非法数据地址", "03:读保持寄存器"),
    (3, "非法数据值", "超出设备允许范围"),
    (4, "从站设备故障", "设备内部故障"),
    (5, "确认", "正在处理"),
    (6, "从站设备忙", "设备忙"),
    (8, "存储奇偶性差错", "存储校验"),
    (10, "网关路径不可用", "网关路径"),
    (11, "网关目标设备响应失败", "目标设备"),
])
def test_exception_codes_translated(client, modbus_env, code, name, hint):
    class Fake(_BaseClient):
        def read_holding_registers(self, address, count, device_id=1):
            return _ExcResp(code, 3)

    modbus_env.setattr(mb, "_factory", lambda cfg: Fake())
    _connect(client)
    r = client.post("/api/modbus/read", json={"kind": "holding", "addr": 0, "count": 2})
    assert r.status_code == 400
    err = r.json()["error"]
    assert f"设备返回异常码 {code:02d}（{name}）" in err and hint in err
    assert "ExceptionResponse" not in err


def test_unknown_exception_code_fallback(client, modbus_env):
    class Fake(_BaseClient):
        def read_holding_registers(self, address, count, device_id=1):
            return _ExcResp(99, 3)

    modbus_env.setattr(mb, "_factory", lambda cfg: Fake())
    _connect(client)
    err = client.post("/api/modbus/read", json={"kind": "holding", "addr": 0, "count": 1}).json()["error"]
    assert "设备返回异常码 99（未知异常）" in err and "设备手册" in err


# --------------------------------------------------------------------------- 断线 / 重连
_CLOSED_MSG = ("Modbus Error: [Connection] ModbusTcpClient 10.0.0.5:502: Connection unexpectedly closed "
               "0.000 seconds into read of unbounded read bytes without response from device before it closed connection")


class _ClosedClient(_BaseClient):
    def read_input_registers(self, address, count, device_id=1):
        self.connected = False  # 对端关闭连接后 pymodbus 的 connected 变为 False
        raise RuntimeError(_CLOSED_MSG)


def test_device_closed_connection_auto_reconnects(client, modbus_env):
    fake = _ClosedClient()
    modbus_env.setattr(mb, "_factory", lambda cfg: fake)
    _connect(client)
    r = client.post("/api/modbus/read", json={"kind": "input", "addr": 40000, "count": 120})
    assert r.status_code == 400
    err = r.json()["error"]
    assert "设备关闭了连接" in err and "读输入寄存器(04) @40000 × 120" in err and "已自动重连" in err
    assert "40001→0" in err and "30001→0" in err
    assert "ModbusTcpClient" not in err and "unbounded" not in err
    assert fake.connect_calls == 2  # 首次连接 1 次 + 断线后自动重连 1 次
    # 重连成功后连接状态保持已连接
    assert client.get("/api/modbus/status").json()["connected"] is True


def test_device_closed_without_addr_hint_for_small_addr(client, modbus_env):
    fake = _ClosedClient()
    modbus_env.setattr(mb, "_factory", lambda cfg: fake)
    _connect(client)
    err = client.post("/api/modbus/read", json={"kind": "input", "addr": 1, "count": 10}).json()["error"]
    assert "设备关闭了连接" in err and "已自动重连" in err and "40001→0" not in err


def test_reconnect_failed_marks_disconnected(client, modbus_env):
    fake = _ClosedClient()
    modbus_env.setattr(mb, "_factory", lambda cfg: fake)
    _connect(client)  # 首次连接成功
    fake.connect_ok = False  # 之后的自动重连失败
    r = client.post("/api/modbus/read", json={"kind": "input", "addr": 40000, "count": 120})
    assert r.status_code == 400
    err = r.json()["error"]
    assert err == "Modbus 连接已断开：无法重新连接 10.0.0.5:502，请检查设备与网络后重新连接"
    assert fake.connect_calls == 2 and fake.closed is True
    assert client.get("/api/modbus/status").json() == {"connected": False, "meta": {}}
    r2 = client.post("/api/modbus/read", json={"kind": "holding", "addr": 0, "count": 1})
    assert r2.status_code == 400 and r2.json()["error"] == "Modbus 未连接"


def test_no_response_translated(client, modbus_env):
    class Fake(_BaseClient):
        def read_holding_registers(self, address, count, device_id=1):
            raise RuntimeError("Modbus Error: [Input/Output] No response received after 3 retries, continue with next request")

    modbus_env.setattr(mb, "_factory", lambda cfg: Fake())
    _connect(client)
    err = client.post("/api/modbus/read", json={"kind": "holding", "addr": 0, "count": 1}).json()["error"]
    assert "设备无响应（已重试）" in err and "站号" in err and "No response" not in err


def test_timeout_translated(client, modbus_env):
    class Fake(_BaseClient):
        def read_holding_registers(self, address, count, device_id=1):
            raise TimeoutError("timed out")

    modbus_env.setattr(mb, "_factory", lambda cfg: Fake())
    _connect(client)
    err = client.post("/api/modbus/read", json={"kind": "holding", "addr": 0, "count": 1}).json()["error"]
    assert "设备无响应（已重试）" in err


# --------------------------------------------------------------------------- 写入 / 连接失败
def test_write_exception_translated_and_audited(client, modbus_env):
    fake = _BaseClient()
    modbus_env.setattr(mb, "_factory", lambda cfg: fake)
    _connect(client)
    r = client.post("/api/modbus/write", json={"kind": "holding", "addr": 7, "value": 1})
    assert r.status_code == 400
    err = r.json()["error"]
    assert err.startswith("Modbus 写入失败：设备返回异常码 02（非法数据地址）")
    logs = client.get("/api/audit/logs", params={"proto": "modbus", "only_failed": "true"}).json()["logs"]
    w = [l for l in logs if l["target"] == "holding:7"][0]
    assert w["ok"] == 0 and "异常码 02" in (w["error"] or "")


def test_connect_failure_message_clean(client, modbus_env):
    class Fake(_BaseClient):
        def connect(self):
            return False

    modbus_env.setattr(mb, "_factory", lambda cfg: Fake())
    r = client.post("/api/modbus/connect", json={"mode": "tcp", "host": "10.0.0.9", "port": 502, "timeout": 1})
    assert r.status_code == 400
    err = r.json()["error"]
    assert err == "无法连接 10.0.0.9:502：请检查 IP/端口、设备电源与网络后重试"
    assert not err.startswith("Modbus 连接失败")
    logs = client.get("/api/audit/logs", params={"proto": "modbus", "only_failed": "true"}).json()["logs"]
    assert any("无法连接 10.0.0.9:502" in (l["error"] or "") for l in logs)


def test_connect_validation_message_kept(client, modbus_env):
    r = client.post("/api/modbus/connect", json={"mode": "tcp", "host": "", "port": 502})
    assert r.status_code == 400 and r.json()["error"] == "缺少主机地址"


# --------------------------------------------------------------------------- 真实 socket 联调（模拟用户设备）
def _start_device():
    """模拟现场设备：FC03 正常；FC04 地址>=1000 或数量>10 直接断开连接；其余 FC04 返回异常码 02。"""
    srv = socket.socket()
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", 0))
    srv.listen(5)
    port = srv.getsockname()[1]
    stop = threading.Event()
    conns: list[socket.socket] = []

    def handle(conn: socket.socket):
        try:
            while not stop.is_set():
                hdr = b""
                while len(hdr) < 7:
                    chunk = conn.recv(7 - len(hdr))
                    if not chunk:
                        return
                    hdr += chunk
                tid, _pid, ln, uid = struct.unpack(">HHHB", hdr)
                body = b""
                while len(body) < ln - 1:
                    chunk = conn.recv(ln - 1 - len(body))
                    if not chunk:
                        return
                    body += chunk
                fc = body[0]
                addr, qty = struct.unpack(">HH", body[1:5])
                if fc == 3:
                    out = bytes([3, qty * 2]) + b"\x00" * (qty * 2)
                    conn.sendall(struct.pack(">HHHB", tid, 0, len(out) + 1, uid) + out)
                elif fc == 4 and (addr >= 1000 or qty > 10):
                    conn.close()
                    return
                elif fc == 4:
                    conn.sendall(struct.pack(">HHHB", tid, 0, 3, uid) + bytes([0x84, 0x02]))
                else:
                    conn.sendall(struct.pack(">HHHB", tid, 0, 3, uid) + bytes([fc | 0x80, 0x01]))
        except OSError:
            pass

    def accept_loop():
        while not stop.is_set():
            try:
                srv.settimeout(0.3)
                c, _ = srv.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            conns.append(c)
            threading.Thread(target=handle, args=(c,), daemon=True).start()

    threading.Thread(target=accept_loop, daemon=True).start()
    return srv, port, stop, conns


def test_real_socket_device_end_to_end(client, modbus_env):
    srv, port, stop, conns = _start_device()
    try:
        r = client.post("/api/modbus/connect", json={"mode": "tcp", "host": "127.0.0.1", "port": port, "timeout": 2})
        assert r.status_code == 200 and r.json()["connected"] is True
        # 03 读保持寄存器正常
        r = client.post("/api/modbus/read", json={"kind": "holding", "addr": 0, "count": 10})
        assert r.status_code == 200 and r.json()["values"] == [0] * 10
        # 04 读输入寄存器 @1 → 设备异常码 02 → 中文说明
        r = client.post("/api/modbus/read", json={"kind": "input", "addr": 1, "count": 10})
        assert r.status_code == 400
        err = r.json()["error"]
        assert "设备返回异常码 02（非法数据地址）" in err and "03:读保持寄存器" in err
        # 04 读输入寄存器 @40000 × 120 → 设备关闭连接 → 中文说明 + 自动重连
        r = client.post("/api/modbus/read", json={"kind": "input", "addr": 40000, "count": 120})
        assert r.status_code == 400
        err = r.json()["error"]
        assert "设备关闭了连接" in err and "已自动重连" in err and "40001→0" in err
        assert client.get("/api/modbus/status").json()["connected"] is True
        # 自动重连后 03 读保持寄存器恢复可用
        r = client.post("/api/modbus/read", json={"kind": "holding", "addr": 0, "count": 4})
        assert r.status_code == 200 and r.json()["values"] == [0, 0, 0, 0]
    finally:
        mb.disconnect()
        stop.set()
        for c in conns:
            try:
                c.close()
            except OSError:
                pass
        try:
            srv.close()
        except OSError:
            pass
