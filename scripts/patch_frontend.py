# -*- coding: utf-8 -*-
"""对原版 v1.1.9 前端产物打最小补丁（幂等，可重复执行）：

1. index-DXWJOkhb.js：终端选中文字自动复制前读取 localStorage["utweb.term.autoCopy"]，
   值为 "0" 时不自动复制（默认/未设置仍为原版行为：自动复制）。
2. index.html：引入 assets/utw-settings-fix.js（设置 → 快捷键卡片里的「选中即复制」开关）。

用法：python scripts/patch_frontend.py [dist_dir]
默认 dist_dir = frontend/v1.1.9-dist
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DIST = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else ROOT / "frontend" / "v1.1.9-dist"
JS = DIST / "assets" / "index-DXWJOkhb.js"
HTML = DIST / "index.html"

MARK = "utweb.term.autoCopy"
OLD = (
    "f.onSelectionChange(()=>{const re=f.getSelection();!re||re===c||"
    "(clearTimeout(v),v=setTimeout(()=>{c=re,F(!0)},120))})"
)
NEW = (
    "f.onSelectionChange(()=>{const re=f.getSelection();!re||re===c||"
    "(clearTimeout(v),v=setTimeout(()=>{c=re,"
    "(function(){try{return localStorage.getItem(\"utweb.term.autoCopy\")!==\"0\"}catch(e){return!0}})()"
    "&&F(!0)},120))})"
)
SCRIPT_TAG = '    <script src="/assets/utw-settings-fix.js" defer></script>'


def patch_js() -> str:
    s = JS.read_text(encoding="utf-8")
    if MARK in s:
        return "js: 已是补丁版本，跳过"
    if s.count(OLD) != 1:
        raise SystemExit(f"未找到唯一的补丁锚点（count={s.count(OLD)}），前端产物版本不符")
    JS.write_text(s.replace(OLD, NEW), encoding="utf-8")
    return "js: 已加入选中即复制开关判断"


def patch_html() -> str:
    s = HTML.read_text(encoding="utf-8")
    if "utw-settings-fix.js" in s:
        return "html: 已引入 utw-settings-fix.js，跳过"
    if "</body>" not in s:
        raise SystemExit("index.html 缺少 </body>")
    s = s.replace("  </body>", SCRIPT_TAG + "\n  </body>")
    HTML.write_text(s, encoding="utf-8")
    return "html: 已引入 utw-settings-fix.js"


def main() -> None:
    if not JS.is_file():
        raise SystemExit(f"找不到前端产物：{JS}")
    helper = DIST / "assets" / "utw-settings-fix.js"
    if not helper.is_file():
        raise SystemExit(f"找不到补丁脚本：{helper}")
    print(f"patch_frontend: {DIST}")
    print(" ", patch_js())
    print(" ", patch_html())


if __name__ == "__main__":
    main()
