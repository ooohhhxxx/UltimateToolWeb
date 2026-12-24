# -*- coding: utf-8 -*-
"""虚拟桌面测试直播服务：右侧预览面板打开 http://localhost:8900/ 观看测试过程。

端点：
    /             直播页面（窗口画面 + 进度 + 日志）
    /state.json   当前状态（来自 live/status.json、live/current.png 的 mtime、live/log.txt 末尾）
    /latest.png   最新一帧窗口截图（shot_stream.py 持续写入 live/current.png）
"""
from __future__ import annotations

import http.server
import json
import os
import socketserver
import sys
import time
from urllib.parse import urlsplit

BASE = os.path.dirname(os.path.abspath(__file__))
LIVE = os.path.join(BASE, "live")
os.makedirs(LIVE, exist_ok=True)

PAGE = r"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>调试工具 · 虚拟桌面实况</title>
<style>
  :root { color-scheme: dark; }
  * { box-sizing: border-box; }
  body { margin: 0; background: #0b1220; color: #e2e8f0;
         font: 13px/1.55 -apple-system, "Segoe UI", "Microsoft YaHei", sans-serif; }
  .wrap { padding: 12px 12px 18px; max-width: 1100px; margin: 0 auto; }
  .hd { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; margin-bottom: 10px; }
  .hd h1 { font-size: 15px; margin: 0; font-weight: 650; letter-spacing: .3px; }
  .pill { font-size: 11px; padding: 2px 9px; border-radius: 999px; background: #1e293b; color: #93c5fd; }
  .pill.done { background: #064e3b; color: #6ee7b7; }
  .pill.run { background: #3b2f0b; color: #fbbf24; }
  .pill.err { background: #450a0a; color: #fca5a5; }
  .sub { color: #64748b; font-size: 11px; margin-left: auto; }

  .win { border-radius: 10px; overflow: hidden; border: 1px solid #1e293b;
         box-shadow: 0 12px 40px rgba(0,0,0,.5); background: #111827; }
  .bar { height: 30px; display: flex; align-items: center; gap: 6px; padding: 0 10px;
         background: linear-gradient(#1f2937, #161f2e); border-bottom: 1px solid #0f172a; }
  .bar i { width: 10px; height: 10px; border-radius: 50%; display: inline-block; }
  .bar i:nth-child(1) { background: #f87171; } .bar i:nth-child(2) { background: #fbbf24; } .bar i:nth-child(3) { background: #34d399; }
  .bar span { margin-left: 6px; font-size: 12px; color: #94a3b8; }
  .bar em { margin-left: auto; font-style: normal; font-size: 11px; color: #64748b; }
  .screen { display: block; width: 100%; height: auto; min-height: 180px; background: #0f172a; }
  .nolive { padding: 46px 16px; text-align: center; color: #64748b; }

  .progress { height: 6px; background: #1e293b; border-radius: 999px; overflow: hidden; margin: 12px 0 10px; }
  .progress > div { height: 100%; width: 0%; background: linear-gradient(90deg,#3b82f6,#22d3ee); transition: width .3s; }

  .grid { display: grid; grid-template-columns: 1fr 1fr; gap: 10px; }
  @media (max-width: 620px) { .grid { grid-template-columns: 1fr; } }
  .card { background: #0f172a; border: 1px solid #1e293b; border-radius: 8px; padding: 8px 10px; }
  .card h2 { font-size: 12px; margin: 0 0 6px; color: #94a3b8; font-weight: 600; }
  ol.steps { list-style: none; margin: 0; padding: 0; }
  ol.steps li { display: flex; align-items: center; gap: 6px; padding: 2px 0; font-size: 12px; color: #cbd5e1; }
  ol.steps li .dot { width: 16px; text-align: center; flex: none; }
  ol.steps li.done .dot { color: #34d399; } ol.steps li.fail .dot { color: #f87171; }
  ol.steps li.run { color: #fbbf24; font-weight: 600; }
  ol.steps li.pend { color: #64748b; }
  ol.steps li .sum { margin-left: auto; font-size: 11px; color: #64748b; }
  ol.steps li.done .sum { color: #6ee7b7; } ol.steps li.fail .sum { color: #fca5a5; }
  pre.log { margin: 0; max-height: 190px; overflow: auto; font: 11px/1.5 Consolas, "Cascadia Mono", monospace;
            color: #94a3b8; white-space: pre-wrap; word-break: break-all; }
  .foot { margin-top: 8px; color: #475569; font-size: 11px; }
</style>
</head>
<body>
<div class="wrap">
  <div class="hd">
    <h1>🖥 调试工具 · 虚拟桌面实况</h1>
    <span id="pill" class="pill">连接中…</span>
    <span class="sub" id="clock"></span>
  </div>

  <div class="win">
    <div class="bar"><i></i><i></i><i></i><span id="wtitle">调试工具 — 虚拟桌面 UTWVDesk</span><em id="wtime"></em></div>
    <img id="screen" class="screen" alt="虚拟桌面画面" src="/latest.png">
    <div id="nolive" class="nolive" style="display:none">等待虚拟桌面窗口画面…</div>
  </div>

  <div class="progress"><div id="bar"></div></div>

  <div class="grid">
    <div class="card">
      <h2>测试进度</h2>
      <ol class="steps" id="steps"></ol>
    </div>
    <div class="card">
      <h2>实时日志</h2>
      <pre class="log" id="log"></pre>
    </div>
  </div>
  <div class="foot">安装版 v1.1.14 · 真实 WebView2 窗口（CreateDesktop 独立虚拟桌面）· 画面约每秒刷新 · 截图来自 CDP Page.captureScreenshot</div>
</div>
<script>
const $ = (id) => document.getElementById(id);
let lastShot = '', started = 0, t0 = 0;

function fmtDur(sec) {
  sec = Math.max(0, Math.round(sec));
  const m = Math.floor(sec / 60), s = sec % 60;
  return (m ? m + ' 分 ' : '') + s + ' 秒';
}

function render(s) {
  const pill = $('pill');
  if (s.phase === 'done') { pill.textContent = '测试完成'; pill.className = 'pill done'; }
  else if (s.phase === 'running') { pill.textContent = '测试进行中…'; pill.className = 'pill run'; }
  else if (s.phase === 'preparing') { pill.textContent = '准备中…'; pill.className = 'pill run'; }
  else { pill.textContent = '等待开始'; pill.className = 'pill'; }
  t0 = s.started_ts || 0;
  if (s.current) $('wtitle').textContent = '调试工具 — ' + s.current;

  const steps = $('steps');
  const results = s.results || [];
  let html = '';
  const total = s.total || 12;
  for (let i = 0; i < total; i++) {
    const r = results[i];
    if (r) {
      const cls = r.ok ? 'done' : 'fail';
      html += '<li class="' + cls + '"><span class="dot">' + (r.ok ? '✓' : '✗') + '</span><span>' + i + 1 + '. ' + r.name +
              '</span><span class="sum">' + (r.summary || '') + '</span></li>';
    } else if (s.phase === 'running' && i === (s.index || 1) - 1) {
      html += '<li class="run"><span class="dot">▶</span><span>' + i + 1 + '. ' + (s.current || '') + '</span><span class="sum">测试中…</span></li>';
    } else if (s.names && s.names[i]) {
      html += '<li class="pend"><span class="dot">○</span><span>' + i + 1 + '. ' + s.names[i] + '</span></li>';
    }
  }
  steps.innerHTML = html;

  const done = results.length;
  $('bar').style.width = Math.round(done / total * 100) + '%';
  if (s.log) { const el = $('log'); el.textContent = s.log; el.scrollTop = el.scrollHeight; }

  if (s.shot && s.shot !== lastShot) {
    lastShot = s.shot;
    const img = $('screen');
    img.style.display = 'block'; $('nolive').style.display = 'none';
    img.src = '/latest.png?ts=' + s.shot;
  } else if (!s.shot) {
    $('screen').style.display = 'none'; $('nolive').style.display = 'block';
  }
  if (s.shot_ts) {
    const d = new Date(s.shot_ts * 1000);
    $('wtime').textContent = d.toLocaleTimeString('zh-CN', { hour12: false });
  }
  if (t0) {
    const end = s.phase === 'done' ? (s.updated_ts || Date.now() / 1000) : Date.now() / 1000;
    $('clock').textContent = (s.phase === 'done' ? '总耗时 ' : '已用时 ') + fmtDur(end - t0);
  }
}

async function tick() {
  try {
    const r = await fetch('/state.json?ts=' + Date.now(), { cache: 'no-store' });
    if (r.ok) render(await r.json());
  } catch (e) {
    $('pill').textContent = '连接中断，重试中…'; $('pill').className = 'pill err';
  }
  setTimeout(tick, 500);
}
tick();
</script>
</body>
</html>
"""


def _read_json(path: str, default):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def _log_tail(max_chars: int = 2400) -> str:
    try:
        with open(os.path.join(LIVE, "log.txt"), "r", encoding="utf-8", errors="replace") as f:
            text = f.read()
        return text[-max_chars:]
    except Exception:
        return ""


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):  # 静默访问日志
        pass

    def _send(self, code: int, body: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store, max-age=0")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        try:
            self.wfile.write(body)
        except Exception:
            pass

    def do_GET(self):  # noqa: N802
        path = urlsplit(self.path).path
        if path in ("/", "/index.html"):
            self._send(200, PAGE.encode("utf-8"), "text/html; charset=utf-8")
        elif path == "/state.json":
            st = _read_json(os.path.join(LIVE, "status.json"), {})
            st["log"] = _log_tail()
            shot = os.path.join(LIVE, "current.png")
            try:
                mt = os.path.getmtime(shot)
                st["shot"] = str(int(mt * 1000))
                st["shot_ts"] = mt
            except OSError:
                st["shot"] = ""
            st["updated_ts"] = time.time()
            data = json.dumps(st, ensure_ascii=False).encode("utf-8")
            self._send(200, data, "application/json; charset=utf-8")
        elif path == "/latest.png":
            try:
                with open(os.path.join(LIVE, "current.png"), "rb") as f:
                    data = f.read()
                self._send(200, data, "image/png")
            except OSError:
                self._send(404, b"no frame", "text/plain; charset=utf-8")
        else:
            self._send(404, b"not found", "text/plain; charset=utf-8")


class Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def main() -> int:
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8900
    srv = Server(("127.0.0.1", port), Handler)
    print(f"live server -> http://localhost:{port}/", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
