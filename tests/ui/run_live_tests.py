# -*- coding: utf-8 -*-
"""顺序运行全部界面测试，并把进度/结果实时写入 live/status.json、live/log.txt（供直播页面显示）。

用法：python run_live_tests.py <应用地址如 http://127.0.0.1:PORT/> [CDP地址=http://127.0.0.1:9336]
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time

BASE = os.path.dirname(os.path.abspath(__file__))
LIVE = os.path.join(BASE, "live")
os.makedirs(LIVE, exist_ok=True)
BASE_URL = sys.argv[1]
CDP = sys.argv[2] if len(sys.argv) > 2 else "http://127.0.0.1:9336"

TESTS = [
    ("SSH 远程管理", "test_ssh.js"),
    ("SSH 命令通道文件管理", "test_ssh_execfs.js"),
    ("Modbus TCP", "test_modbus.js"),
    ("S7 PLC", "test_s7.js"),
    ("串口调试", "test_serial.js"),
    ("HTTP 调试", "test_http.js"),
    ("场景编排", "test_scenario.js"),
    ("诊断知识库", "test_kb.js"),
    ("审计日志", "test_audit.js"),
    ("设置", "test_settings.js"),
    ("选中即复制", "test_selectcopy.js"),
    ("专项探针（修复项）", "probe_fixes.js"),
    ("版本 / 检查更新", "probe_ver.js"),
]

status = {
    "phase": "preparing",
    "started_ts": time.time(),
    "updated_ts": time.time(),
    "total": len(TESTS),
    "index": 0,
    "current": "",
    "names": [n for n, _ in TESTS],
    "results": [],
}


def write_status() -> None:
    status["updated_ts"] = time.time()
    tmp = os.path.join(LIVE, "status.tmp.json")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(status, f, ensure_ascii=False)
    os.replace(tmp, os.path.join(LIVE, "status.json"))


def log(msg: str) -> None:
    with open(os.path.join(LIVE, "log.txt"), "a", encoding="utf-8") as f:
        f.write(time.strftime("%H:%M:%S ") + msg + "\n")


def main() -> None:
    for fn in ("log.txt", "status.json"):
        p = os.path.join(LIVE, fn)
        if os.path.exists(p):
            os.remove(p)
    status["phase"] = "running"
    status["started_ts"] = time.time()
    write_status()
    log(f"开始测试：v1.1.25 · 虚拟桌面窗口 · {len(TESTS)} 个模块")
    env = os.environ.copy()
    env["UTW_CDP"] = CDP
    total_pass = 0
    for i, (name, script) in enumerate(TESTS, 1):
        status["index"] = i
        status["current"] = f"{name}（{i}/{len(TESTS)}）"
        write_status()
        log(f"▶ [{i}/{len(TESTS)}] {name}")
        try:
            p = subprocess.run(
                ["node", script, BASE_URL],
                cwd=BASE, env=env, capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=300,
            )
            out, rc = p.stdout or "", p.returncode
        except Exception as e:  # noqa: BLE001
            out, rc = "", 1
            log(f"   运行异常：{e}")
        lines = out.splitlines()
        summary = next((l.strip() for l in lines if "SUMMARY:" in l), "")
        pass_lines = [l for l in lines if l.startswith("PASS")]
        fail_lines = [l for l in lines if l.startswith("FAIL")]
        if summary:
            m = re.search(r"(\d+)/(\d+) passed", summary)
            if m:
                total_pass += int(m.group(1))
        elif pass_lines or fail_lines:
            summary = f"{len(pass_lines)}/{len(pass_lines) + len(fail_lines)} passed"
            total_pass += len(pass_lines)
        else:
            check = next((l for l in lines if l.startswith("check text:")), "")
            summary = check.split(":", 1)[1].strip() if check else ("完成" if rc == 0 else "异常")
        ok = (rc == 0) and (not fail_lines)
        for l in fail_lines[:4]:
            log("   " + l[:160])
        for l in lines:
            if l.startswith("SUMMARY"):
                log("   " + l[:160])
        status["results"].append({
            "name": name, "ok": bool(ok), "summary": summary,
            "fails": [l[:200] for l in fail_lines[:3]],
        })
        log(("✓ " if ok else "✗ ") + f"{name}：{summary}")
        write_status()
        time.sleep(0.8)
    status["phase"] = "done"
    status["current"] = ""
    write_status()
    log(f"测试结束：共 {total_pass} 项断言通过")
    print(f"DONE total_pass={total_pass} results={json.dumps(status['results'], ensure_ascii=False)}", flush=True)


if __name__ == "__main__":
    main()
