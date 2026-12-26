# -*- coding: utf-8 -*-
"""对原版 v1.1.9 前端产物打最小补丁（按补丁项幂等，可重复执行）：

A. index-DXWJOkhb.js：终端选中文字自动复制前读取 localStorage["utweb.term.autoCopy"]，
   值为 "0" 时不自动复制（默认/未设置仍为原版行为：自动复制）。
B. index.html：引入 assets/utw-settings-fix.js（设置 → 快捷键卡片里的「选中即复制」开关）。
C. HTTP 调试：点击「历史」回填时把完整 URL 拆回「主机 + 接口路径」，不再留下空主机。
D. 串口调试：未选择端口时「打开串口」仍可点击并提示「请先选择串口」（原为静默置灰）。
E. 状态栏提示：修正 9 个页面的 hint 事件处理器的错误包装，底部状态栏恢复正常显示
   「设置已保存」「已打开运行日志」「正在检查更新…」等提示（原版恒定显示「切换到 xx」）。
F. 场景编排：「···」菜单里置灰项补充悬停原因（先运行/先选中/无步骤）。
G. 轻提示 toast 停留时间 2600ms → 3200ms，便于看清。
H. 版本号字面量：侧栏页脚与设置页默认 local_version 更新为 1.1.20。
I. SFTP 下载统一：去掉 showSaveFilePicker（小文件内存流式 + 大文件浏览器下载两套路径），
   所有文件统一走 <a download> → WebView2 系统另存为；提示文案同步调整。
J. index.html：引入 assets/utw-v115-fix.js（设置页「备份数据库」按钮、官网打开失败提示）与
   assets/utw-ui-fix.js（原 utw-v116-fix.js：日志说明文案、恢复「最小化到托盘」选项与说明；
   v1.1.19 起统一命名为 utw-ui-fix.js，旧标签会自动迁移）。

用法：python scripts/patch_frontend.py [dist_dir]
默认 dist_dir = frontend/v1.1.9-dist
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DIST = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else ROOT / "frontend" / "v1.1.9-dist"
JS = DIST / "assets" / "index-DXWJOkhb.js"
HTML = DIST / "index.html"

# ---------- A. 选中即复制开关 ----------
MARK_A = "utweb.term.autoCopy"
OLD_A = (
    "f.onSelectionChange(()=>{const re=f.getSelection();!re||re===c||"
    "(clearTimeout(v),v=setTimeout(()=>{c=re,F(!0)},120))})"
)
NEW_A = (
    "f.onSelectionChange(()=>{const re=f.getSelection();!re||re===c||"
    "(clearTimeout(v),v=setTimeout(()=>{c=re,"
    "(function(){try{return localStorage.getItem(\"utweb.term.autoCopy\")!==\"0\"}catch(e){return!0}})()"
    "&&F(!0)},120))})"
)

# ---------- C. HTTP 历史回填：拆出主机与路径 ----------
MARK_C = 'v.value.host=(String(R.url||"").match(/^https?:\\/\\/[^\\/?#]+/i)||[""])[0]'
OLD_C = 'v.value.method=R.method||"POST",v.value.host="",v.value.basePath="",v.value.path=R.url||""'
NEW_C = (
    'v.value.method=R.method||"POST",'
    'v.value.host=(String(R.url||"").match(/^https?:\\/\\/[^\\/?#]+/i)||[""])[0],'
    'v.value.basePath="",'
    'v.value.path=(String(R.url||"").replace(/^https?:\\/\\/[^\\/?#]+/i,"")||"/")'
)

# ---------- D. 串口未选端口给出提示 ----------
MARK_D = "请先选择串口"
OLD_D1 = 'a("button",{class:"btn primary",disabled:h.value||!C.port,onClick:ge},"打开串口",8,mb)'
NEW_D1 = (
    'a("button",{class:"btn primary",disabled:h.value,'
    'title:C.port?"":"请先选择串口",onClick:ge},"打开串口",8,mb)'
)
OLD_D2 = 'async function ge(){l("connecting")'
NEW_D2 = 'async function ge(){if(!C.port){S("请先选择串口","err");return}l("connecting")'

# ---------- E. 状态栏 hint 处理器 ----------
MARK_E = '=ne=>Oe("'
RE_E = re.compile(r'=ne=>Oe\(("(?:ssh|modbus|s7|serial|audit|scenario|http|kb|settings)")\)')

# ---------- F. 场景「···」菜单置灰原因 ----------
MARK_F = "先运行一次场景，产生运行结果后才能导出报告"
OLD_F = (
    '{label:"删除这条场景",danger:!0,disabled:b.value||!g.value,action:re},'
    '{label:"导出报告",hint:"Markdown",disabled:!c.value||b.value,action:me},'
    '{label:"导出场景",hint:"JSON，可备份/分享",disabled:!n.steps.length,action:ce}'
)
NEW_F = (
    '{label:"删除这条场景",danger:!0,disabled:b.value||!g.value,'
    'title:b.value||!g.value?"请先选中一条已保存的场景":"",action:re},'
    '{label:"导出报告",hint:"Markdown",disabled:!c.value||b.value,'
    'title:!c.value||b.value?"先运行一次场景，产生运行结果后才能导出报告":"",action:me},'
    '{label:"导出场景",hint:"JSON，可备份/分享",disabled:!n.steps.length,'
    'title:!n.steps.length?"当前没有可导出的步骤":"",action:ce}'
)

# ---------- H. 版本号字面量 1.1.19 → 1.1.20 ----------
MARK_H = '"桌面版 · v1.1.20"'
OLD_H1 = 'local_version:"1.1.19"'
NEW_H1 = 'local_version:"1.1.20"'
OLD_H2 = '"桌面版 · v1.1.19"'
NEW_H2 = '"桌面版 · v1.1.20"'

# ---------- G. toast 停留时间 ----------
MARK_G = "M.value.filter(X=>X.id!==ne)},3200)"
OLD_G = "M.value.filter(X=>X.id!==ne)},2600)"
NEW_G = "M.value.filter(X=>X.id!==ne)},3200)"

# ---------- I. SFTP 下载统一（去掉 showSaveFilePicker） ----------
MARK_I = 'const We="文件已交给浏览器下载（进度与取消由系统下载管理）";'
OLD_I1 = (
    'if(typeof window.showSaveFilePicker=="function")try{ge=await(await '
    'window.showSaveFilePicker({suggestedName:O.name})).createWritable()}catch(X)'
    '{if((X==null?void 0:X.name)==="AbortError"){r("已取消保存");return}ge=null}'
)
NEW_I1 = ""
OLD_I2 = 'if(!ge&&(!Ne||Le>Oe)){qe(We);return}'
NEW_I2 = 'if(!ge){qe(We);return}'
OLD_I3 = 'const We="大文件已交给浏览器直接下载（不占用内存，进度与取消由浏览器管理）";'
NEW_I3 = MARK_I
MARK_I2 = 'De.click(),De.remove(),ae.dlProgress=0,ae.dlNative=!1,r(Me,"ok")'
OLD_I4 = 'De.click(),De.remove(),ae.dlProgress=0,ae.dlNative=!0,r(Me,"ok")'
NEW_I4 = MARK_I2

# ---------- K. 窗口置顶改走同进程后端接口（不依赖 pywebview js_api） ----------
MARK_K = "/api/window/always-on-top"
MARK_K2 = 'window.addEventListener("pywebviewready",()=>{i.value=!0},{once:!0})'
OLD_K2 = 'window.addEventListener("pywebviewready",()=>{i.value=!0,y()},{once:!0})'
NEW_K2 = MARK_K2
OLD_K = 'function y(){if(o)try{window.pywebview.api.setAlwaysOnTop(!!m.alwaysOnTop)}catch{}}'
NEW_K = ('function y(){if(o)try{fetch("/api/window/always-on-top",{method:"POST",'
         'headers:{"Content-Type":"application/json"},body:JSON.stringify({enabled:!!m.alwaysOnTop})})'
         '.catch(function(){})}catch(e){}}')

SCRIPT_TAGS = (
    ("utw-settings-fix.js", '    <script src="/assets/utw-settings-fix.js" defer></script>'),
    ("utw-v115-fix.js", '    <script src="/assets/utw-v115-fix.js" defer></script>'),
    ("utw-ui-fix.js", '    <script src="/assets/utw-ui-fix.js" defer></script>'),
)


def apply_js(s: str) -> tuple[str, list[str]]:
    msgs: list[str] = []

    # A
    if MARK_A in s:
        msgs.append("A 选中即复制: 已是补丁版本，跳过")
    elif s.count(OLD_A) == 1:
        s = s.replace(OLD_A, NEW_A)
        msgs.append("A 选中即复制: 已加入开关判断")
    else:
        raise SystemExit(f"[A] 未找到唯一的补丁锚点（count={s.count(OLD_A)}），前端产物版本不符")

    # C
    if MARK_C in s:
        msgs.append("C HTTP 历史回填主机: 已是补丁版本，跳过")
    elif s.count(OLD_C) == 1:
        s = s.replace(OLD_C, NEW_C)
        msgs.append("C HTTP 历史回填主机: 已拆回 主机 + 路径")
    else:
        raise SystemExit(f"[C] 未找到唯一的补丁锚点（count={s.count(OLD_C)}），前端产物版本不符")

    # D
    if MARK_D in s:
        msgs.append("D 串口未选端口提示: 已是补丁版本，跳过")
    elif s.count(OLD_D1) == 1 and s.count(OLD_D2) == 1:
        s = s.replace(OLD_D1, NEW_D1).replace(OLD_D2, NEW_D2)
        msgs.append("D 串口未选端口提示: 打开按钮可点并提示「请先选择串口」")
    else:
        raise SystemExit(
            f"[D] 未找到唯一的补丁锚点（btn={s.count(OLD_D1)} ge={s.count(OLD_D2)}），前端产物版本不符"
        )

    # E
    if MARK_E not in s:
        msgs.append("E 状态栏 hint: 已是补丁版本，跳过")
    else:
        s, n = RE_E.subn(r"=Oe(\1)", s)
        if n != 9 or MARK_E in s:
            raise SystemExit(f"[E] hint 处理器替换数量异常（replaced={n} remaining={s.count(MARK_E)}）")
        msgs.append(f"E 状态栏 hint: 已修正 {n} 个页面的 hint 处理器")

    # F
    if MARK_F in s:
        msgs.append("F 场景菜单置灰原因: 已是补丁版本，跳过")
    elif s.count(OLD_F) == 1:
        s = s.replace(OLD_F, NEW_F)
        msgs.append("F 场景菜单置灰原因: 已补充悬停原因")
    else:
        raise SystemExit(f"[F] 未找到唯一的补丁锚点（count={s.count(OLD_F)}），前端产物版本不符")

    # G
    if MARK_G in s:
        msgs.append("G toast 停留时间: 已是补丁版本，跳过")
    elif s.count(OLD_G) == 1:
        s = s.replace(OLD_G, NEW_G)
        msgs.append("G toast 停留时间: 2600ms → 3200ms")
    else:
        raise SystemExit(f"[G] 未找到唯一的补丁锚点（count={s.count(OLD_G)}），前端产物版本不符")

    # H
    if MARK_H in s:
        msgs.append("H 版本号字面量: 已是补丁版本，跳过")
    elif s.count(OLD_H1) == 1 and s.count(OLD_H2) == 1:
        s = s.replace(OLD_H1, NEW_H1).replace(OLD_H2, NEW_H2)
        msgs.append("H 版本号字面量: 1.1.19 → 1.1.20（侧栏页脚 + 设置页默认 local_version）")
    else:
        raise SystemExit(
            f"[H] 未找到唯一的补丁锚点（local_version={s.count(OLD_H1)} footer={s.count(OLD_H2)}），前端产物版本不符"
        )

    # I
    if MARK_I in s:
        msgs.append("I SFTP 下载统一: 已是补丁版本，跳过")
    elif (s.count(OLD_I1) == 1 and s.count(OLD_I2) == 1 and s.count(OLD_I3) == 1):
        s = s.replace(OLD_I1, NEW_I1).replace(OLD_I2, NEW_I2).replace(OLD_I3, NEW_I3)
        msgs.append("I SFTP 下载统一: 已去掉 showSaveFilePicker，所有文件走系统另存为下载")
    else:
        raise SystemExit(
            f"[I] 未找到唯一的补丁锚点（picker={s.count(OLD_I1)} cond={s.count(OLD_I2)} text={s.count(OLD_I3)}），"
            "前端产物版本不符"
        )

    # K
    if MARK_K in s:
        msgs.append("K 窗口置顶接口: 已是补丁版本，跳过")
    elif s.count(OLD_K) == 1:
        s = s.replace(OLD_K, NEW_K)
        msgs.append("K 窗口置顶接口: 改走 POST /api/window/always-on-top（进程内回调，无 js_api）")
    else:
        raise SystemExit(f"[K] 未找到唯一的补丁锚点（count={s.count(OLD_K)}），前端产物版本不符")

    # K2：启动时不再由前端触发置顶接口（桌面壳已按设置创建窗口；避免页面刚加载就跨线程切换置顶）
    if MARK_K2 in s:
        msgs.append("K2 启动置顶调用: 已是补丁版本，跳过")
    elif s.count(OLD_K2) == 1:
        s = s.replace(OLD_K2, NEW_K2)
        msgs.append("K2 启动置顶调用: 移除 pywebviewready 时的多余置顶请求")
    else:
        raise SystemExit(f"[K2] 未找到唯一的补丁锚点（count={s.count(OLD_K2)}），前端产物版本不符")

    # I2
    if MARK_I2 in s:
        msgs.append("I2 SFTP 下载状态条: 已是补丁版本，跳过")
    elif s.count(OLD_I4) == 1:
        s = s.replace(OLD_I4, NEW_I4)
        msgs.append("I2 SFTP 下载状态条: 下载后不再显示常驻「已交给浏览器下载」提示条")
    else:
        raise SystemExit(f"[I2] 未找到唯一的补丁锚点（count={s.count(OLD_I4)}），前端产物版本不符")

    return s, msgs


def patch_html() -> list[str]:
    s = HTML.read_text(encoding="utf-8")
    msgs: list[str] = []
    # 旧版补丁脚本名迁移（v1.1.19：utw-v116-fix.js → utw-ui-fix.js）
    if "utw-v116-fix.js" in s and "utw-ui-fix.js" not in s:
        s = s.replace("utw-v116-fix.js", "utw-ui-fix.js")
        msgs.append("index.html: 已将旧标签 utw-v116-fix.js 迁移为 utw-ui-fix.js")
    for name, tag in SCRIPT_TAGS:
        if name in s:
            msgs.append(f"index.html: {name} 已引入，跳过")
            continue
        if "  </body>" not in s:
            raise SystemExit("index.html 缺少 </body>")
        s = s.replace("  </body>", tag + "\n  </body>")
        msgs.append(f"index.html: 已引入 {name}")
    HTML.write_text(s, encoding="utf-8")
    return msgs


def main() -> None:
    if not JS.is_file():
        raise SystemExit(f"找不到前端产物：{JS}")
    for name, _tag in SCRIPT_TAGS:
        helper = DIST / "assets" / name
        if not helper.is_file():
            raise SystemExit(f"找不到补丁脚本：{helper}")
    print(f"patch_frontend: {DIST}")
    s = JS.read_text(encoding="utf-8")
    s2, msgs = apply_js(s)
    if s2 != s:
        JS.write_text(s2, encoding="utf-8")
    for m in msgs:
        print("  " + m)
    for m in patch_html():
        print("  " + m)


if __name__ == "__main__":
    main()
