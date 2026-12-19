# -*- coding: utf-8 -*-
"""Modbus TCP / RTU / ASCII 主站：单连接管理、读写、点位表持久化。"""
from __future__ import annotations

import threading

from .. import store
from ..contract import fail, ok

KINDS = ("holding", "coil", "input", "discrete")
MODES = ("tcp", "rtu", "ascii")
MAX_REGS = 125
MAX_BITS = 2000


class ModbusManager:
    def __init__(self):
        self._lock = threading.RLock()
        self._client = None
        self._meta: dict = {}
        self._connected = False
        # 测试钩子：callable(cfg) -> 具备 connect/close/read_*/write_* 的客户端
        self._factory = None

    # ---------- 连接 ----------
    def _build(self, cfg: dict):
        if self._factory is not None:
            return self._factory(cfg)
        from pymodbus import FramerType
        from pymodbus.client import ModbusSerialClient, ModbusTcpClient

        mode = str(cfg.get("mode") or "tcp").lower()
        timeout = float(cfg.get("timeout") or 3)
        if timeout <= 0:
            timeout = 3.0
        if mode == "tcp":
            host = str(cfg.get("host") or "").strip()
            if not host:
                raise ValueError("缺少主机地址")
            port = int(cfg.get("port") or 502)
            if not (1 <= port <= 65535):
                raise ValueError("端口需在 1~65535 之间")
            return ModbusTcpClient(host, port=port, timeout=timeout)
        if mode in ("rtu", "ascii"):
            serial_port = str(cfg.get("serial_port") or "").strip()
            if not serial_port:
                raise ValueError("缺少串口")
            bytesize = int(cfg.get("bytesize") or 8)
            if bytesize not in (5, 6, 7, 8):
                raise ValueError("数据位只能是 5/6/7/8")
            parity = str(cfg.get("parity") or "N").upper()
            if parity not in ("N", "E", "O", "M", "S"):
                raise ValueError("校验位只能是 N/E/O/M/S")
            stopbits = float(cfg.get("stopbits") or 1)
            if stopbits not in (1, 1.5, 2):
                raise ValueError("停止位只能是 1/1.5/2")
            baudrate = int(cfg.get("baudrate") or 9600)
            if baudrate <= 0:
                raise ValueError("波特率必须大于 0")
            framer = FramerType.RTU if mode == "rtu" else FramerType.ASCII
            return ModbusSerialClient(
                port=serial_port,
                framer=framer,
                baudrate=baudrate,
                bytesize=bytesize,
                parity=parity,
                stopbits=stopbits,
                timeout=timeout,
            )
        raise ValueError("连接模式只支持 tcp / rtu / ascii")

    def _close_locked(self) -> None:
        c = self._client
        self._client = None
        self._connected = False
        self._meta = {}
        if c is not None:
            try:
                c.close()
            except Exception:
                pass

    def disconnect(self) -> dict:
        with self._lock:
            self._close_locked()
        return ok(connected=False)

    def connect(self, cfg: dict) -> dict:
        if not isinstance(cfg, dict):
            return fail("参数格式不正确")
        with self._lock:
            self._close_locked()
            mode = str(cfg.get("mode") or "tcp").lower()
            try:
                client = self._build(cfg)
                if not client.connect():
                    try:
                        client.close()
                    except Exception:
                        pass
                    return fail("Modbus 连接失败：无法建立连接")
            except Exception as e:  # noqa: BLE001
                return fail(f"Modbus 连接失败：{e}")
            self._client = client
            self._connected = True
            if mode == "tcp":
                self._meta = {
                    "mode": "tcp",
                    "host": str(cfg.get("host") or ""),
                    "port": int(cfg.get("port") or 502),
                    "timeout": float(cfg.get("timeout") or 3),
                }
            else:
                self._meta = {
                    "mode": mode,
                    "serial_port": str(cfg.get("serial_port") or ""),
                    "baudrate": int(cfg.get("baudrate") or 9600),
                    "bytesize": int(cfg.get("bytesize") or 8),
                    "parity": str(cfg.get("parity") or "N").upper(),
                    "stopbits": float(cfg.get("stopbits") or 1),
                    "timeout": float(cfg.get("timeout") or 3),
                }
            return ok(connected=True, **self._meta)

    def status(self) -> dict:
        with self._lock:
            return ok(connected=self._connected, **self._meta)

    # ---------- 读写 ----------
    @staticmethod
    def _check_addr(addr) -> int:
        if isinstance(addr, bool) or not isinstance(addr, int):
            raise ValueError("地址必须是整数")
        if not (0 <= addr <= 65535):
            raise ValueError("地址需在 0~65535 之间")
        return addr

    @staticmethod
    def _check_response(resp) -> None:
        if resp is None:
            raise RuntimeError("设备无响应")
        is_err = getattr(resp, "isError", None)
        if callable(is_err) and is_err():
            raise RuntimeError(f"设备返回异常：{resp}")

    def _client_or_raise(self):
        c = self._client
        if c is None or not self._connected:
            raise RuntimeError("Modbus 未连接")
        return c

    def read(self, kind: str, addr, count=1, unit_id: int = 1) -> dict:
        kind = str(kind or "").lower()
        if kind not in KINDS:
            return fail(f"不支持的点位类型：{kind}")
        try:
            addr = self._check_addr(addr)
            count = int(count)
            if count < 1:
                raise ValueError("读取数量必须大于 0")
            limit = MAX_REGS if kind in ("holding", "input") else MAX_BITS
            if count > limit:
                raise ValueError(f"单次最多读取 {limit} 个")
            unit_id = int(unit_id or 1)
            with self._lock:
                c = self._client_or_raise()
                if kind == "holding":
                    resp = c.read_holding_registers(address=addr, count=count, device_id=unit_id)
                elif kind == "input":
                    resp = c.read_input_registers(address=addr, count=count, device_id=unit_id)
                elif kind == "coil":
                    resp = c.read_coils(address=addr, count=count, device_id=unit_id)
                else:
                    resp = c.read_discrete_inputs(address=addr, count=count, device_id=unit_id)
                self._check_response(resp)
                values = list(resp.values)[:count]
            if kind in ("coil", "discrete"):
                values = [bool(v) for v in values]
            return ok(values=values, kind=kind, addr=addr, count=len(values))
        except Exception as e:  # noqa: BLE001
            return fail(f"Modbus 读取失败：{e}")

    def write(self, kind: str, addr, value, unit_id: int = 1) -> dict:
        kind = str(kind or "").lower()
        if kind not in ("holding", "coil"):
            return fail("只支持写保持寄存器(holding)或线圈(coil)")
        try:
            addr = self._check_addr(addr)
            unit_id = int(unit_id or 1)
            if kind == "coil":
                if isinstance(value, str):
                    val_bool = value.strip().lower() in ("1", "true", "on")
                else:
                    val_bool = bool(value)
                with self._lock:
                    c = self._client_or_raise()
                    resp = c.write_coil(address=addr, value=val_bool, device_id=unit_id)
                    self._check_response(resp)
                return ok(addr=addr, kind=kind, value=val_bool)

            if isinstance(value, bool):
                raise ValueError("寄存器值必须是整数")
            try:
                ival = int(value)
            except (TypeError, ValueError):
                raise ValueError("寄存器值必须是整数") from None
            if not (0 <= ival <= 65535):
                raise ValueError("寄存器值需在 0~65535 之间")
            with self._lock:
                c = self._client_or_raise()
                resp = c.write_register(address=addr, value=ival, device_id=unit_id)
                self._check_response(resp)
            return ok(addr=addr, kind=kind, value=ival)
        except Exception as e:  # noqa: BLE001
            return fail(f"Modbus 写入失败：{e}")

    # ---------- 点位表 ----------
    @staticmethod
    def _unpack_points(raw) -> dict:
        if isinstance(raw, dict):
            return {
                "points": raw.get("points") if isinstance(raw.get("points"), list) else [],
                "form": raw.get("form") if isinstance(raw.get("form"), dict) else {},
                "displayMode": raw.get("displayMode") or "dec",
            }
        return {"points": raw if isinstance(raw, list) else [], "form": {}, "displayMode": "dec"}

    def points(self) -> dict:
        data = self._unpack_points(store.modbus_points())
        return ok(**data)

    def save_points(self, body: dict) -> dict:
        if not isinstance(body, dict):
            return fail("参数格式不正确")
        pts = []
        for p in body.get("points") or []:
            if not isinstance(p, dict):
                continue
            try:
                addr = int(p.get("addr"))
            except (TypeError, ValueError):
                continue
            if not (0 <= addr <= 65535):
                continue
            kind = str(p.get("kind") or "holding").lower()
            if kind not in KINDS:
                kind = "holding"
            pts.append({"addr": addr, "kind": kind, "note": str(p.get("note") or "")[:120]})
        form = body.get("form") if isinstance(body.get("form"), dict) else {}
        display = body.get("displayMode")
        if display not in ("dec", "hex", "signed"):
            display = "dec"
        data = {"points": pts, "form": form, "displayMode": display}
        store.save_modbus_points(data)
        return ok(**data)


manager = ModbusManager()
