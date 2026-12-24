# -*- coding: utf-8 -*-
"""持续抓取虚拟桌面窗口画面（CDP Page.captureScreenshot）写入 live/current.png。

用法：python shot_stream.py [调试端口=9336]
"""
from __future__ import annotations

import asyncio
import base64
import json
import os
import sys
import urllib.request

import websockets

BASE = os.path.dirname(os.path.abspath(__file__))
LIVE = os.path.join(BASE, "live")
os.makedirs(LIVE, exist_ok=True)
PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 9336


def find_page(port: int) -> str | None:
    with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/list", timeout=3) as r:
        targets = json.load(r)
    for t in targets:
        if t.get("type") == "page" and str(t.get("url", "")).startswith("http://127.0.0.1"):
            return t.get("webSocketDebuggerUrl")
    return None


async def main() -> None:
    ws_url = None
    for _ in range(120):
        try:
            ws_url = find_page(PORT)
        except Exception:
            ws_url = None
        if ws_url:
            break
        await asyncio.sleep(1)
    if not ws_url:
        print("no page target", flush=True)
        return
    print("streaming page:", ws_url[:90], flush=True)
    i = 0
    while True:
        try:
            async with websockets.connect(ws_url, max_size=32 * 1024 * 1024) as ws:
                while True:
                    i += 1
                    await ws.send(json.dumps({"id": i, "method": "Page.captureScreenshot", "params": {"format": "png"}}))
                    data = None
                    for _ in range(60):
                        msg = json.loads(await ws.recv())
                        if msg.get("id") == i:
                            data = (msg.get("result") or {}).get("data")
                            break
                    if data:
                        raw = base64.b64decode(data)
                        tmp = os.path.join(LIVE, "current.tmp.png")
                        with open(tmp, "wb") as f:
                            f.write(raw)
                        os.replace(tmp, os.path.join(LIVE, "current.png"))
                    await asyncio.sleep(0.7)
        except Exception as e:  # 窗口刷新/断开时自动重连
            print("stream retry:", repr(e)[:120], flush=True)
            await asyncio.sleep(1.0)
            try:
                ws_url = find_page(PORT) or ws_url
            except Exception:
                pass


if __name__ == "__main__":
    asyncio.run(main())
