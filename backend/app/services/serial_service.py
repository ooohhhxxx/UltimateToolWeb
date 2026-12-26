# -*- coding: utf-8 -*-
"""串口管理：打开/关闭、后台读线程、WebSocket 广播、发送与统计。

契约对齐 v1.1.9：
- GET  /api/serial/ports   → {"ports": [{"device", "description", "label"}]}
- POST /api/serial/connect → {"connected": true, "port", "baudrate", "bytesize", "parity", "stopbits", "encoding"}
- GET  /api/serial/status  → {"connected": bool, "meta": {...}, "stats": {"tx", "rx"}}
- POST /api/serial/send    → {"bytes": n, "hex": "..."}（写审计日志）
- WS   /api/serial/stream  → 二进制帧为收到的原始字节；文本帧 {"type":"closed","message":...}
"""
from __future__ import annotations

import asyncio
import codecs
import queue
import threading
import time

from ..contract import ApiError
from . import audit

PARITIES = ("N", "E", "O", "M", "S")
BYTESIZES = (5, 6, 7, 8)
STOPBITS = (1, 1.5, 2)


class AsyncSub:
    """WebSocket 等 asyncio 消费者的订阅句柄：读线程通过 call_soon_threadsafe 投递到 aq。"""

    __slots__ = ("loop", "queue")

    def __init__(self, loop: asyncio.AbstractEventLoop, maxsize: int = 1024):
        self.loop = loop
        self.queue: asyncio.Queue = asyncio.Queue(maxsize=maxsize)


def _offer_async(aq: asyncio.Queue, item) -> None:
    """在事件循环线程里入队；队列满时丢弃最旧一条（实时串口流宁可丢旧数据也不阻塞读线程）。"""
    try:
        aq.put_nowait(item)
    except asyncio.QueueFull:
        try:
            aq.get_nowait()
        except asyncio.QueueEmpty:
            pass
        try:
            aq.put_nowait(item)
        except asyncio.QueueFull:
            pass


class SerialManager:
    def __init__(self):
        self._lock = threading.RLock()
        self._ser = None
        self._meta: dict = {}
        self._connected = False
        self._tx = 0
        self._rx = 0
        self._rx_buf = bytearray()
        self._rx_total = 0
        self._encoding = "utf-8"
        self._subs: list[queue.Queue] = []
        self._reader: threading.Thread | None = None
        self._stop: threading.Event | None = None
        # 测试钩子：callable(**kwargs) -> 具备 read/write/close/in_waiting 的串口对象
        self._factory = None

    # ---------- 串口枚举 ----------
    def ports(self) -> dict:
        try:
            from serial.tools import list_ports

            items = []
            for p in list_ports.comports():
                desc = getattr(p, "description", "") or ""
                items.append({
                    "device": p.device,
                    "description": desc,
                    "label": f"{p.device} · {desc}" if desc else p.device,
                })
            return {"ports": items}
        except Exception as e:  # noqa: BLE001
            raise ApiError(f"枚举串口失败：{e}") from None

    # ---------- 连接 ----------
    def _build(self, cfg: dict):
        port = str(cfg.get("port") or "").strip()
        if not port:
            raise ValueError("请选择串口")
        try:
            baudrate = int(cfg.get("baudrate") or 115200)
        except (TypeError, ValueError):
            raise ValueError("波特率必须是整数") from None
        if baudrate <= 0:
            raise ValueError("波特率必须大于 0")
        try:
            bytesize = int(cfg.get("bytesize") or 8)
        except (TypeError, ValueError):
            raise ValueError("数据位必须是整数") from None
        if bytesize not in BYTESIZES:
            raise ValueError("数据位只能是 5/6/7/8")
        parity = str(cfg.get("parity") or "N").upper()
        if parity not in PARITIES:
            raise ValueError("校验位只能是 N/E/O/M/S")
        try:
            stopbits = float(cfg.get("stopbits") or 1)
        except (TypeError, ValueError):
            raise ValueError("停止位必须是数字") from None
        if stopbits not in STOPBITS:
            raise ValueError("停止位只能是 1/1.5/2")
        encoding = str(cfg.get("encoding") or "utf-8")
        try:
            codecs.lookup(encoding)
        except LookupError:
            raise ValueError(f"不支持的编码：{encoding}") from None
        kwargs = dict(
            port=port, baudrate=baudrate, bytesize=bytesize, parity=parity,
            stopbits=stopbits, timeout=0.1,
        )
        if self._factory is not None:
            ser = self._factory(**kwargs)
        else:
            import serial

            ser = serial.Serial(**kwargs)
        return ser, {
            "port": port, "baudrate": baudrate, "bytesize": bytesize,
            "parity": parity, "stopbits": stopbits, "encoding": encoding,
        }

    def _close_locked(self) -> None:
        ser = self._ser
        stop = self._stop
        reader = self._reader
        self._ser = None
        self._connected = False
        self._meta = {}
        self._stop = None
        self._reader = None
        if stop is not None:
            stop.set()
        if ser is not None:
            try:
                ser.close()
            except Exception:
                pass
        if reader is not None and reader is not threading.current_thread():
            try:
                reader.join(timeout=1.0)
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
            try:
                ser, meta = self._build(cfg)
            except Exception as e:  # noqa: BLE001
                msg = f"打开串口失败: {e}"
                audit.log("serial", "connect", target=str(cfg.get("port") or ""), ok=False, error=msg)
                raise ApiError(msg) from None
            self._ser = ser
            self._meta = meta
            self._connected = True
            self._encoding = meta["encoding"]
            self._tx = 0
            self._rx = 0
            self._rx_buf.clear()
            stop = threading.Event()
            self._stop = stop
            t = threading.Thread(target=self._reader_loop, args=(ser, stop), name="serial-reader", daemon=True)
            self._reader = t
            t.start()
            return {"connected": True, **meta}

    # ---------- 读线程 ----------
    def _broadcast(self, item) -> None:
        with self._lock:
            subs = list(self._subs)
        for q in subs:
            if isinstance(q, AsyncSub):
                # 读线程 → 事件循环线程；loop 已关闭（连接刚断开）时忽略
                try:
                    q.loop.call_soon_threadsafe(_offer_async, q.queue, item)
                except RuntimeError:
                    pass
                continue
            try:
                q.put_nowait(item)
            except queue.Full:
                pass

    def _reader_loop(self, ser, stop: threading.Event) -> None:
        while not stop.is_set():
            try:
                n = getattr(ser, "in_waiting", 0) or 0
                data = ser.read(n or 1)
            except Exception as e:  # noqa: BLE001
                if stop.is_set():
                    return
                with self._lock:
                    if ser is not self._ser:
                        return
                    self._ser = None
                    self._connected = False
                    self._meta = {}
                try:
                    ser.close()
                except Exception:
                    pass
                self._broadcast({"type": "closed", "message": f"串口已断开：{e}"})
                return
            if data:
                with self._lock:
                    if ser is not self._ser:
                        return
                    self._rx += len(data)
                    self._rx_buf.extend(data)
                    if len(self._rx_buf) > 65536:
                        del self._rx_buf[: len(self._rx_buf) - 65536]
                    self._rx_total += len(data)
                self._broadcast(bytes(data))
            elif not n:
                time.sleep(0.01)

    def status(self) -> dict:
        with self._lock:
            return {"connected": self._connected, "meta": dict(self._meta), "stats": {"tx": self._tx, "rx": self._rx}}

    # ---------- 发送 / 编码 ----------
    def send(self, body: dict) -> dict:
        if not isinstance(body, dict):
            raise ApiError("参数格式不正确")
        text = body.get("text")
        if text is None:
            text = ""
        as_hex = bool(body.get("hex"))
        newline = bool(body.get("newline"))
        port = str((self._meta or {}).get("port") or "")
        target = str(text)[:120]
        audit.block_if_readonly("serial", "send", "发送数据", target=target, host=port)
        with self._lock:
            ser = self._ser
            if ser is None or not self._connected:
                audit.log("serial", "send", target=target, ok=False, error="串口未打开", host=port)
                raise ApiError("串口未打开")
            enc = self._encoding
        try:
            if as_hex:
                cleaned = "".join(str(text).split())
                if cleaned.lower().startswith("0x"):
                    cleaned = cleaned[2:]
                if len(cleaned) % 2:
                    raise ValueError("十六进制字节数必须为偶数")
                data = bytes.fromhex(cleaned)
            else:
                data = str(text).encode(enc)
                if newline and not as_hex:
                    data += b"\r\n"
        except ValueError as e:
            msg = f"发送内容格式不正确：{e}"
            audit.log("serial", "send", target=target, ok=False, error=msg, host=port)
            raise ApiError(msg) from None
        except Exception as e:  # noqa: BLE001
            msg = f"编码失败：{e}"
            audit.log("serial", "send", target=target, ok=False, error=msg, host=port)
            raise ApiError(msg) from None
        try:
            with self._lock:
                if ser is not self._ser:
                    raise RuntimeError("串口未打开")
                ser.write(data)
                try:
                    ser.flush()
                except Exception:
                    pass
                self._tx += len(data)
            audit.log("serial", "send", target=target, new_value=data.hex(" ").upper()[:400], ok=True, host=port)
            return {"bytes": len(data), "hex": data.hex(" ").upper()}
        except Exception as e:  # noqa: BLE001
            msg = str(e) or e.__class__.__name__
            err = msg if msg == "串口未打开" else f"串口发送失败：{msg}"
            audit.log("serial", "send", target=target, ok=False, error=err, host=port)
            raise ApiError(err) from None

    def set_encoding(self, body: dict) -> dict:
        enc = str((body or {}).get("encoding") or "utf-8")
        try:
            codecs.lookup(enc)
        except LookupError:
            raise ApiError(f"不支持的编码：{enc}") from None
        with self._lock:
            self._encoding = enc
            if self._meta:
                self._meta["encoding"] = enc
        return {"ok": True, "encoding": enc}

    # ---------- 接收游标（供场景编排做「发一条、等回包」） ----------
    def rx_mark(self) -> int:
        with self._lock:
            return self._rx_total

    def rx_since(self, mark: int) -> bytes:
        with self._lock:
            if not self._rx_buf:
                return b""
            start = self._rx_total - len(self._rx_buf)
            if mark <= start:
                return bytes(self._rx_buf)
            if mark >= self._rx_total:
                return b""
            return bytes(self._rx_buf[mark - start:])

    # ---------- WebSocket 订阅 ----------
    def subscribe(self) -> queue.Queue:
        q: queue.Queue = queue.Queue(maxsize=1024)
        with self._lock:
            self._subs.append(q)
        return q

    def unsubscribe(self, q: queue.Queue) -> None:
        with self._lock:
            if q in self._subs:
                self._subs.remove(q)

    def subscribe_async(self, loop: asyncio.AbstractEventLoop, maxsize: int = 1024) -> AsyncSub:
        """注册 asyncio.Queue 订阅（v1.1.20）：WS 用 await queue.get() 直达，不再每 0.5s 轮询线程。"""
        sub = AsyncSub(loop, maxsize)
        with self._lock:
            self._subs.append(sub)
        return sub

    def unsubscribe_async(self, sub: AsyncSub) -> None:
        with self._lock:
            if sub in self._subs:
                self._subs.remove(sub)


manager = SerialManager()
