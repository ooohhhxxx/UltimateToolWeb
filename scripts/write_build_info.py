# -*- coding: utf-8 -*-
"""构建后生成 dist/build-info.json：记录版本号、安装包大小与 SHA256，供发布/更新清单引用。"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PATHS = ROOT / "backend" / "app" / "paths.py"
SETUP = ROOT / "dist" / "UltimateToolWeb-Setup.exe"
EXE = ROOT / "dist" / "UltimateToolWeb" / "UltimateToolWeb.exe"
OUT = ROOT / "dist" / "build-info.json"


def main() -> int:
    m = re.search(r'APP_VERSION\s*=\s*"([^"]+)"', PATHS.read_text(encoding="utf-8"))
    if not m:
        print("找不到 APP_VERSION", file=sys.stderr)
        return 1
    version = m.group(1)
    if not SETUP.is_file():
        print(f"找不到安装包：{SETUP}", file=sys.stderr)
        return 1
    h = hashlib.sha256()
    with open(SETUP, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    info = {
        "version": version,
        "setup": SETUP.name,
        "size": SETUP.stat().st_size,
        "sha256": h.hexdigest(),
        "exe_size": EXE.stat().st_size if EXE.is_file() else 0,
        "source_date_epoch": os.environ.get("SOURCE_DATE_EPOCH", ""),
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    OUT.write_text(json.dumps(info, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"build-info: v{version} size={info['size']} sha256={info['sha256']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
