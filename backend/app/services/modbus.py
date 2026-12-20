# -*- coding: utf-8 -*-
"""Modbus TCP / RTU / ASCII 主站：单连接管理、读写、点位表（存设置里）。

契约对齐 v1.1.9：
- POST /api/modbus/connect → {"connected": true, "mode", "host", "port"}（串口模式为串口参数）
- GET  /api/modbus/status  → {"connected": bool, "meta": {...}}
- POST /api/modbus/read    → {"values": [...]}
- POST /api/modbus/write   → {"ok": true}，并写审计日志（含改前/改后）
- 点位表/表单/显示模式保存在 settings 的 modbusPoints / modbusForm / modbusDisplay
"""
from __future__ import annotations

import json
import threading

from .. import store
from ..contract import ApiError
from . import audit

KINDS = ("holding", "coil", "input", "discrete")
MODES = ("tcp", "rtu", "ascii")
MAX_REGS = 125
MAX_BITS = 2000
DISPLAY_MODES = ("dec", "hex", "signed")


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
        try:
            timeout = float(cfg.get("timeout") or 3)
        except (TypeError, ValueError):
            timeout = 3.0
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
            serial_port = str(cfg.get("serial_port") or cfg.get("port") or "").strip()
            if not serial_port:
                raise ValueError("缺少串口")
            bytesize = int(cfg.get("bytesize") or 8)
            if bytesize not in (5, 6, 7, 8):
                raise ValueError("数据位只能是 5/6/7/8")
            parity = str(cfg.get("parity") or "N").upper()
            if parity not in ("N", "E", "O", "M", "S"):
                raise ValueError("校验位只能是 N/E/O/M/S")
            try:
                stopbits = float(cfg.get("stopbits") or 1)
            except (TypeError, ValueError):
                stopbits = 1.0
            if stopbits not in (1, 1.5, 2):
                raise ValueError("停止位只能是 1/1.5/2")
            baudrate = int(cfg.get("baudrate") or 9600)
            if baudrate <= 0:
                raise ValueError("波特率必须大于 0")
            framer = FramerType.RTU if mode == "rtu" else FramerType.ASCII
            return ModbusSerialClient(
                port=serial_port, framer=framer, baudrate=baudrate, bytesize=bytesize,
                parity=parity, stopbits=stopbits, timeout=timeout,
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

    def host_label(self) -> str:
        m = self._meta or {}
        if m.get("mode") == "tcp":
            return f"{m.get('host', '')}:{m.get('port', '')}"
        return str(m.get("serial_port") or "")

    def disconnect(self) -> dict:
        with self._lock:
            self._close_locked()
        return {"ok": True}

    def connect(self, cfg: dict) -> dict:
        if not isinstance(cfg, dict):
            raise ApiError("参数格式不正确")
        with self._lock:
            was_connected = self._connected
            prev = dict(self._meta)
            self._close_locked()
            mode = str(cfg.get("mode") or "tcp").lower()
            try:
                client = self._build(cfg)
                ok_conn = client.connect()
                if ok_conn is False:
                    try:
                        client.close()
                    except Exception:
                        pass
                    raise RuntimeError("无法建立连接")
            except Exception as e:  # noqa: BLE001
                msg = f"Modbus 连接失败：{e}"
                audit.log("modbus", "connect", target=str(cfg.get("host") or cfg.get("serial_port") or ""),
                          ok=False, error=msg, host=f"{cfg.get('host', '')}:{cfg.get('port', '')}")
                raise ApiError(msg) from None
            self._client = client
            self._connected = True
            if mode == "tcp":
                self._meta = {
                    "mode": "tcp",
                    "host": str(cfg.get("host") or ""),
                    "port": int(cfg.get("port") or 502),
                }
            else:
                self._meta = {
                    "mode": mode,
                    "serial_port": str(cfg.get("serial_port") or cfg.get("port") or ""),
                    "baudrate": int(cfg.get("baudrate") or 9600),
                    "bytesize": int(cfg.get("bytesize") or 8),
                    "parity": str(cfg.get("parity") or "N").upper(),
                    "stopbits": float(cfg.get("stopbits") or 1),
                }
            audit.log("modbus", "connect", target=str(self._meta.get("host") or self._meta.get("serial_port") or ""),
                      ok=True, host=self.host_label())
            return {"connected": True, **self._meta}

    def status(self) -> dict:
        with self._lock:
            return {"connected": self._connected, "meta": dict(self._meta)}

    # ---------- 读写 ----------
    @staticmethod
    def _check_addr(addr) -> int:
        if isinstance(addr, bool):
            raise ValueError("地址必须是整数")
        try:
            iv = int(addr)
        except (TypeError, ValueError):
            raise ValueError("地址必须是整数") from None
        if not (0 <= iv <= 65535):
            raise ValueError("地址需在 0~65535 之间")
        return iv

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

    def _read_raw(self, c, kind: str, addr: int, count: int, unit_id: int = 1) -> list[int]:
        if kind == "holding":
            resp = c.read_holding_registers(address=addr, count=count, device_id=unit_id)
        elif kind == "input":
            resp = c.read_input_registers(address=addr, count=count, device_id=unit_id)
        elif kind == "coil":
            resp = c.read_coils(address=addr, count=count, device_id=unit_id)
        else:
            resp = c.read_discrete_inputs(address=addr, count=count, device_id=unit_id)
        self._check_response(resp)
        if kind in ("coil", "discrete"):
            raw = getattr(resp, "bits", None)
            if raw is None:
                raw = getattr(resp, "values", None) or []
            return [1 if bool(v) else 0 for v in list(raw)[:count]]
        raw = getattr(resp, "registers", None)
        if raw is None:
            raw = getattr(resp, "values", None) or []
        return [int(v) for v in list(raw)[:count]]

    def read(self, kind: str, addr, count=1, unit_id: int = 1) -> dict:
        kind = str(kind or "").lower()
        if kind not in KINDS:
            raise ApiError(f"不支持的点位类型：{kind}")
        try:
            addr = self._check_addr(addr)
            count = int(count)
            if count < 1:
                raise ValueError("读取数量必须大于 0")
            limit = MAX_REGS if kind in ("holding", "input") else MAX_BITS
            if count > limit:
                raise ValueError(f"单次最多读取 {limit} 个")
            try:
                unit_id = int(unit_id or 1)
            except (TypeError, ValueError):
                unit_id = 1
            with self._lock:
                c = self._client_or_raise()
                values = self._read_raw(c, kind, addr, count, unit_id)
            return {"values": values}
        except ApiError:
            raise
        except Exception as e:  # noqa: BLE001
            msg = str(e) or e.__class__.__name__
            if msg == "Modbus 未连接":
                raise ApiError(msg) from None
            raise ApiError(f"Modbus 读取失败：{msg}") from None

    @staticmethod
    def _norm_new_value(kind: str, value) -> str:
        if kind == "coil":
            if isinstance(value, str):
                b = value.strip().lower() in ("1", "true", "on", "yes")
            else:
                b = bool(value)
            return "1" if b else "0"
        if isinstance(value, (list, tuple, dict)):
            return json.dumps(list(value) if not isinstance(value, dict) else value, ensure_ascii=False)
        return str(value)

    def write(self, kind: str, addr, value, unit_id: int = 1) -> dict:
        kind = str(kind or "").lower()
        target = f"{kind}:{addr}"
        if kind not in ("holding", "coil"):
            raise ApiError("只支持写保持寄存器(holding)或线圈(coil)")
        host = self.host_label()
        audit.block_if_readonly("modbus", "write", "写入寄存器", target=target, host=host)
        new_text = self._norm_new_value(kind, value)
        old_text = ""
        try:
            addr = self._check_addr(addr)
            try:
                unit_id = int(unit_id or 1)
            except (TypeError, ValueError):
                unit_id = 1
            with self._lock:
                c = self._client_or_raise()
                if kind == "coil":
                    if isinstance(value, str):
                        val_bool = value.strip().lower() in ("1", "true", "on", "yes")
                    else:
                        val_bool = bool(value)
                    try:
                        old = self._read_raw(c, "coil", addr, 1, unit_id)
                        old_text = json.dumps(old)
                    except Exception:
                        old_text = ""
                    resp = c.write_coil(address=addr, value=val_bool, device_id=unit_id)
                    self._check_response(resp)
                    audit.log("modbus", "write", target=target, old_value=old_text, new_value=new_text,
                              ok=True, host=host)
                    return {"ok": True}

                if isinstance(value, (list, tuple, dict)):
                    raise ValueError(
                        "寄存器值必须是数字: int() argument must be a string, a bytes-like object or a real number, not 'list'"
                    )
                if isinstance(value, bool):
                    raise ValueError("寄存器值必须是数字")
                try:
                    ival = int(value)
                except (TypeError, ValueError):
                    raise ValueError("寄存器值必须是数字") from None
                if not (0 <= ival <= 65535):
                    raise ValueError("寄存器值需在 0~65535 之间")
                try:
                    old = self._read_raw(c, "holding", addr, 1, unit_id)
                    old_text = json.dumps(old)
                except Exception:
                    old_text = ""
                resp = c.write_register(address=addr, value=ival, device_id=unit_id)
                self._check_response(resp)
            audit.log("modbus", "write", target=target, old_value=old_text, new_value=new_text,
                      ok=True, host=host)
            return {"ok": True}
        except ApiError:
            raise
        except Exception as e:  # noqa: BLE001
            msg = str(e) or e.__class__.__name__
            if msg == "Modbus 未连接":
                err = msg
            elif msg.startswith("寄存器值") or msg.startswith("地址"):
                err = msg
            else:
                err = f"Modbus 写入失败：{msg}"
            audit.log("modbus", "write", target=target, old_value=old_text, new_value=new_text,
                      ok=False, error=err, host=host)
            raise ApiError(err) from None

    # ---------- 点位表（存设置里） ----------
    @staticmethod
    def _default_points() -> dict:
        s = store.settings()
        return {
            "points": s.get("modbusPoints") if isinstance(s.get("modbusPoints"), list) else [],
            "form": s.get("modbusForm") if isinstance(s.get("modbusForm"), dict) else {},
            "displayMode": s.get("modbusDisplay") or "hex",
        }

    def points(self) -> dict:
        return self._default_points()

    def save_points(self, body: dict) -> dict:
        if not isinstance(body, dict):
            raise ApiError("参数格式不正确")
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
        form = body.get("form") if isinstance(body.get("form"), dict) else store.settings().get("modbusForm") or {}
        display = body.get("displayMode")
        if display not in DISPLAY_MODES:
            display = "hex"
        store.save_settings({"modbusPoints": pts, "modbusForm": form, "modbusDisplay": display})
        return {"ok": True}


manager = ModbusManager()
