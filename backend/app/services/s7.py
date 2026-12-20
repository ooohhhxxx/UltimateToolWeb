# -*- coding: utf-8 -*-
"""西门子 S7 协议（snap7）：连接管理、地址解析、按类型读写、批量读取、点位表。

契约对齐 v1.1.9：
- connect → {"connected", "host", "port", "rack", "slot", "pdu"}
- status  → {"connected", "meta": {...}}
- read    → {"address", "type", "values", "raw"}；raw 为读取字节的小写十六进制
- read-many → {"results": [{"address", "type", "ok", "values", "raw"} | {"address", "ok": false, "error"}]}
- read-bytes → {"address", "type": "BYTE", "values": [...], "raw"}
- write   → {"ok": true}（审计日志记录改前/改后）
"""
from __future__ import annotations

import json
import re
import struct
import threading

from .. import store
from ..contract import ApiError
from . import audit

VALUE_TYPES = ("AUTO", "BOOL", "BYTE", "WORD", "INT", "DWORD", "DINT", "REAL")
SIZES = {"BYTE": 1, "WORD": 2, "INT": 2, "DWORD": 4, "DINT": 4, "REAL": 4}
FMTS = {"BYTE": ">B", "WORD": ">H", "INT": ">h", "DWORD": ">I", "DINT": ">i", "REAL": ">f"}
RANGES = {
    "BYTE": (0, 255),
    "WORD": (0, 65535),
    "INT": (-32768, 32767),
    "DWORD": (0, 4294967295),
    "DINT": (-2147483648, 2147483647),
}
DISPLAY_MODES = ("dec", "hex", "bits", "signed")


def parse_address(address) -> dict:
    """解析 S7 地址，返回区域/DB号/字节偏移/位号/类型提示。"""
    a = re.sub(r"\s+", "", str(address or "")).upper()
    if not a:
        raise ValueError("S7 地址不能为空（示例 DB1.DBW0、M10.0、I0.0、Q2.1）")
    m = re.match(r"^DB(\d+)\.DB([XBWD])(\d+)(?:\.(\d+))?$", a)
    if m:
        db = int(m.group(1))
        if not (1 <= db <= 65535):
            raise ValueError(f"DB 块号需在 1~65535 之间：{address}")
        width, off, bit = m.group(2), int(m.group(3)), m.group(4)
        if width == "X":
            if bit is None:
                raise ValueError(f"位地址缺少位号：{address}（示例 DB1.DBX0.0）")
            bit_i = int(bit)
            if not (0 <= bit_i <= 7):
                raise ValueError(f"位号需在 0~7 之间：{address}")
            return {"area": "DB", "db": db, "offset": off, "bit": bit_i, "hint": "BOOL"}
        if bit is not None:
            raise ValueError(f"地址格式不正确：{address}")
        hint = {"B": "BYTE", "W": "WORD", "D": "DWORD"}[width]
        return {"area": "DB", "db": db, "offset": off, "bit": None, "hint": hint}

    m = re.match(r"^([IQM])([BWD]?)(\d+)(?:\.(\d+))?$", a)
    if m:
        letter, width, off, bit = m.group(1), m.group(2), int(m.group(3)), m.group(4)
        area = {"I": "PE", "Q": "PA", "M": "MK"}[letter]
        if width == "":
            bit_i = int(bit) if bit is not None else 0
            if not (0 <= bit_i <= 7):
                raise ValueError(f"位号需在 0~7 之间：{address}")
            return {"area": area, "db": 0, "offset": off, "bit": bit_i, "hint": "BOOL"}
        if bit is not None:
            raise ValueError(f"地址格式不正确：{address}")
        hint = {"B": "BYTE", "W": "WORD", "D": "DWORD"}[width]
        return {"area": area, "db": 0, "offset": off, "bit": None, "hint": hint}

    raise ValueError(f"无法识别的 S7 地址: {address}（示例 DB1.DBW0、M10.0、I0.0、Q2.1）")


def resolve_type(hint: str, value_type) -> str:
    vt = str(value_type or "AUTO").upper()
    if vt == "AUTO":
        return hint
    if vt not in VALUE_TYPES or vt == "AUTO":
        raise ValueError(f"不支持的数据类型：{value_type}（可选 AUTO/BOOL/BYTE/WORD/INT/DWORD/DINT/REAL）")
    return vt


def _as_bit(v) -> int:
    if isinstance(v, bool):
        return 1 if v else 0
    if isinstance(v, (int, float)):
        return 1 if v else 0
    return 1 if str(v).strip().lower() in ("1", "true", "on", "yes") else 0


def _pack(vt: str, v) -> bytes:
    if vt == "REAL":
        try:
            fv = float(v)
        except (TypeError, ValueError):
            raise ValueError(f"值格式不正确：{v}") from None
        try:
            return struct.pack(">f", fv)
        except struct.error:
            raise ValueError(f"值超出 REAL 范围：{v}") from None
    if isinstance(v, bool):
        raise ValueError(f"{vt} 需要整数，不能是布尔值")
    try:
        if isinstance(v, float) and not v.is_integer():
            raise ValueError(f"{vt} 需要整数：{v}")
        iv = int(v)
    except ValueError:
        raise
    except Exception:
        raise ValueError(f"值格式不正确：{v}") from None
    lo, hi = RANGES[vt]
    if not (lo <= iv <= hi):
        raise ValueError(f"值超出 {vt} 范围（{lo}~{hi}）：{v}")
    return struct.pack(FMTS[vt], iv)


class S7Manager:
    def __init__(self):
        self._lock = threading.RLock()
        self._client = None
        self._meta: dict = {}
        self._connected = False
        # 测试钩子：callable(cfg) -> 具备 connect/read_area/write_area/disconnect 的客户端
        self._factory = None

    @staticmethod
    def _area(name: str):
        from snap7.type import Area

        return {"DB": Area.DB, "PE": Area.PE, "PA": Area.PA, "MK": Area.MK}[name]

    def host_label(self) -> str:
        m = self._meta or {}
        return f"{m.get('host', '')}:{m.get('port', '')}" if m else ""

    # ---------- 连接 ----------
    def _close_locked(self) -> None:
        c = self._client
        self._client = None
        self._connected = False
        self._meta = {}
        if c is not None:
            for fn in ("disconnect", "destroy"):
                f = getattr(c, fn, None)
                if callable(f):
                    try:
                        f()
                    except Exception:
                        pass

    def disconnect(self) -> dict:
        with self._lock:
            self._close_locked()
        return {"ok": True}

    def connect(self, cfg: dict) -> dict:
        if not isinstance(cfg, dict):
            raise ApiError("参数格式不正确")
        with self._lock:
            self._close_locked()
            host = str(cfg.get("host") or "").strip()
            if not host:
                raise ApiError("S7 连接失败：缺少 PLC 地址")
            try:
                port = int(cfg.get("port") or 102)
                rack = int(cfg.get("rack") or 0)
                slot = int(cfg.get("slot") or 1)
            except (TypeError, ValueError):
                raise ApiError("S7 连接失败：端口/机架/槽位必须是整数") from None
            if not (1 <= port <= 65535):
                raise ApiError("S7 连接失败：端口需在 1~65535 之间")
            if not (0 <= rack <= 7):
                raise ApiError("S7 连接失败：机架号需在 0~7 之间")
            if not (0 <= slot <= 31):
                raise ApiError("S7 连接失败：槽位号需在 0~31 之间")
            client = None
            try:
                if self._factory is not None:
                    client = self._factory(cfg)
                else:
                    from snap7.client import Client

                    client = Client()
                client.connect(host, rack, slot, port)
            except Exception as e:  # noqa: BLE001
                if client is not None:
                    for fn in ("disconnect", "destroy"):
                        f = getattr(client, fn, None)
                        if callable(f):
                            try:
                                f()
                            except Exception:
                                pass
                msg = f"S7 连接失败：{e}"
                audit.log("s7", "connect", target=f"{host}:{port}", ok=False, error=msg, host=f"{host}:{port}")
                raise ApiError(msg) from None
            pdu = 0
            getter = getattr(client, "get_pdu_length", None)
            if callable(getter):
                try:
                    pdu = int(getter())
                except Exception:
                    pdu = 0
            self._client = client
            self._connected = True
            self._meta = {"host": host, "port": port, "rack": rack, "slot": slot, "pdu": pdu}
            audit.log("s7", "connect", target=f"{host}:{port}", ok=True, host=f"{host}:{port}")
            return {"connected": True, **self._meta}

    def status(self) -> dict:
        with self._lock:
            return {"connected": self._connected, "meta": dict(self._meta)}

    def _client_or_raise(self):
        c = self._client
        if c is None or not self._connected:
            raise RuntimeError("S7 未连接")
        return c

    # ---------- 读取 ----------
    def _read_values(self, c, p: dict, vt: str, count: int) -> tuple[list, bytes]:
        area = self._area(p["area"])
        if vt == "BOOL":
            bit = p["bit"] if p["bit"] is not None else 0
            start = p["offset"] * 8 + bit
            first = start // 8
            last = (start + count - 1) // 8
            data = bytes(c.read_area(area, p["db"], first, last - first + 1))
            if len(data) < last - first + 1:
                raise RuntimeError("设备返回数据长度不足")
            vals = [(data[(start + i) // 8 - first] >> ((start + i) % 8)) & 1 for i in range(count)]
            return vals, data
        es = SIZES[vt]
        data = bytes(c.read_area(area, p["db"], p["offset"], es * count))
        if len(data) < es * count:
            raise RuntimeError("设备返回数据长度不足")
        fmt = FMTS[vt]
        vals = [struct.unpack_from(fmt, data, i * es)[0] for i in range(count)]
        return vals, data[: es * count]

    def read(self, address, count=1, value_type="AUTO") -> dict:
        try:
            p = parse_address(address)
            vt = resolve_type(p["hint"], value_type)
            try:
                count = int(count)
            except (TypeError, ValueError):
                raise ValueError("count 必须是整数") from None
            if count < 1:
                raise ValueError("读取数量必须大于 0")
            if count > 2000:
                raise ValueError("单次读取数量过大（上限 2000）")
            with self._lock:
                c = self._client_or_raise()
                vals, raw = self._read_values(c, p, vt, count)
            return {"address": str(address), "type": vt, "values": vals, "raw": raw.hex()}
        except ApiError:
            raise
        except Exception as e:  # noqa: BLE001
            msg = str(e) or e.__class__.__name__
            if msg == "S7 未连接":
                raise ApiError(msg) from None
            if msg.startswith("无法识别的 S7 地址"):
                raise ApiError(msg) from None
            raise ApiError(f"S7 读取失败：{msg}") from None

    def read_many(self, items) -> dict:
        if not isinstance(items, list):
            raise ApiError("items 必须是数组")
        results = []
        for it in items[:200]:
            if not isinstance(it, dict):
                results.append({"address": "", "ok": False, "error": "点位格式不正确"})
                continue
            addr = it.get("address")
            try:
                r = self.read(addr, it.get("count", 1), it.get("value_type", it.get("type", "AUTO")))
                results.append({"address": r["address"], "type": r["type"], "ok": True,
                                "values": r["values"], "raw": r["raw"]})
            except ApiError as e:
                results.append({"address": str(addr or ""), "ok": False, "error": e.message})
        return {"results": results}

    def read_bytes(self, address, length=32) -> dict:
        try:
            p = parse_address(address)
            try:
                length = int(length)
            except (TypeError, ValueError):
                raise ValueError("length 必须是整数") from None
            if not (1 <= length <= 4096):
                raise ValueError("读取长度需在 1~4096 之间")
            with self._lock:
                c = self._client_or_raise()
                data = bytes(c.read_area(self._area(p["area"]), p["db"], p["offset"], length))
            if len(data) < length:
                raise RuntimeError("设备返回数据长度不足")
            data = data[:length]
            return {"address": str(address), "type": "BYTE", "values": list(data), "raw": data.hex()}
        except ApiError:
            raise
        except Exception as e:  # noqa: BLE001
            msg = str(e) or e.__class__.__name__
            raise ApiError(msg if msg == "S7 未连接" else f"S7 读块失败：{msg}") from None

    # ---------- 写入 ----------
    def write(self, address, value, value_type="AUTO", count=1) -> dict:
        target = str(address or "")
        host = self.host_label()
        audit.block_if_readonly("s7", "write", "写入变量", target=target, host=host)
        new_text = json.dumps(value, ensure_ascii=False) if isinstance(value, (list, tuple)) else str(value)
        old_text = ""
        try:
            p = parse_address(address)
            vt = resolve_type(p["hint"], value_type)
            try:
                count = int(count)
            except (TypeError, ValueError):
                raise ValueError("count 必须是整数") from None
            if count < 1:
                raise ValueError("写入数量必须大于 0")
            vals = list(value) if isinstance(value, (list, tuple)) else [value]
            if count == 1 and len(vals) > 1:
                raise ValueError("count 为 1 时只能写一个值")
            if len(vals) == 1 and count > 1:
                vals = vals * count
            if len(vals) != count:
                raise ValueError(f"提供的值数量（{len(vals)}）与 count（{count}）不一致")
            with self._lock:
                c = self._client_or_raise()
                area = self._area(p["area"])
                # 记录改前值（尽力而为）
                try:
                    old_vals, _ = self._read_values(c, p, vt, count)
                    old_text = json.dumps(old_vals)
                except Exception:
                    old_text = ""
                if vt == "BOOL":
                    bits = [_as_bit(v) for v in vals]
                    bit = p["bit"] if p["bit"] is not None else 0
                    start = p["offset"] * 8 + bit
                    first = start // 8
                    last = (start + count - 1) // 8
                    data = bytearray(c.read_area(area, p["db"], first, last - first + 1))
                    if len(data) < last - first + 1:
                        raise RuntimeError("设备返回数据长度不足")
                    for i, b in enumerate(bits):
                        idx = start + i
                        pos = idx // 8 - first
                        mask = 1 << (idx % 8)
                        if b:
                            data[pos] |= mask
                        else:
                            data[pos] &= ~mask & 0xFF
                    c.write_area(area, p["db"], first, data)
                else:
                    buf = bytearray()
                    for v in vals:
                        buf += _pack(vt, v)
                    c.write_area(area, p["db"], p["offset"], buf)
            audit.log("s7", "write", target=target, old_value=old_text, new_value=new_text, ok=True, host=host)
            return {"ok": True}
        except ApiError:
            raise
        except Exception as e:  # noqa: BLE001
            msg = str(e) or e.__class__.__name__
            if msg == "S7 未连接":
                err = msg
            elif msg.startswith("无法识别的 S7 地址") or msg.startswith("值") or msg.startswith("S7 写入失败"):
                err = msg if msg.startswith(("无法识别", "值")) else msg
            else:
                err = f"S7 写入失败：{msg}"
            audit.log("s7", "write", target=target, old_value=old_text, new_value=new_text,
                      ok=False, error=err, host=host)
            raise ApiError(err) from None

    # ---------- 点位表（存设置里） ----------
    def points(self) -> dict:
        s = store.settings()
        return {
            "points": s.get("s7Points") if isinstance(s.get("s7Points"), list) else [],
            "form": s.get("s7Form") if isinstance(s.get("s7Form"), dict) else {},
            "displayMode": s.get("s7Display") or "hex",
            "intervalMs": int(s.get("s7Interval") or 1000),
        }

    def save_points(self, body: dict) -> dict:
        if not isinstance(body, dict):
            raise ApiError("参数格式不正确")
        pts = []
        for p in body.get("points") or []:
            if not isinstance(p, dict):
                continue
            addr = str(p.get("address") or "").strip()
            if not addr:
                continue
            vt = str(p.get("type") or "AUTO").upper()
            if vt not in VALUE_TYPES:
                vt = "AUTO"
            try:
                cnt = max(1, int(p.get("count") or 1))
            except (TypeError, ValueError):
                cnt = 1
            pts.append({"address": addr[:64], "type": vt, "count": cnt, "note": str(p.get("note") or "")[:120]})
        cur = store.settings()
        form = body.get("form") if isinstance(body.get("form"), dict) else (cur.get("s7Form") or {})
        display = body.get("displayMode")
        if display not in DISPLAY_MODES:
            display = "hex"
        try:
            interval = max(200, int(body.get("intervalMs") or 1000))
        except (TypeError, ValueError):
            interval = 1000
        store.save_settings({"s7Points": pts, "s7Form": form, "s7Display": display, "s7Interval": interval})
        return {"ok": True}


manager = S7Manager()
