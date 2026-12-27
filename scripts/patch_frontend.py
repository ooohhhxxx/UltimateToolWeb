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
H. 版本号字面量：自动读取 backend/app/paths.py 的 APP_VERSION，替换侧栏页脚与设置页默认 local_version（升版无需改本脚本）。
I. SFTP 下载统一：去掉 showSaveFilePicker（小文件内存流式 + 大文件浏览器下载两套路径），
   所有文件统一走 <a download> → WebView2 系统另存为；提示文案同步调整。
J. index.html：引入 assets/utw-v115-fix.js（设置页「备份数据库」按钮、官网打开失败提示）与
   assets/utw-ui-fix.js（原 utw-v116-fix.js：日志说明文案、恢复「最小化到托盘」选项与说明；
   v1.1.19 起统一命名为 utw-ui-fix.js，旧标签会自动迁移）。
L. 场景「导出场景」改走 GET /api/scenario/{id}/export（已保存场景，敏感键值脱敏），未保存或后端失败时回退
   原版本地导出并提示不脱敏；「导入场景」改走 POST /api/scenario/import（同名自动改名入库、非法步骤计数、
   兼容旧版 utweb-scenario 文件），导入后刷新列表并载入首个场景（v1.1.21）。
M. 批量 / 循环运行面板由 assets/utw-ui-fix.js 以纯 DOM 方式注入场景页（不改 Vue 模板），本脚本不涉及。
N. SFTP 单文件下载改调 POST /api/sftp/download-save（按设置「下载路径」/ 系统另存为对话框保存，无对话框环境回退原 <a download>）；打包下载结果改由 utw-ui-fix.js 的 __utwSaveBlob 调 POST /api/download/save 保存（v1.1.24）。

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

# ---------- H. 版本号字面量：读取 APP_VERSION 做正则替换（与版本号解耦，升版无需改本文件；v1.1.22 起） ----------
def _app_version() -> str:
    m = re.search(r'APP_VERSION\s*=\s*"(\d+\.\d+\.\d+)"', (ROOT / "backend" / "app" / "paths.py").read_text(encoding="utf-8"))
    if not m:
        raise SystemExit("无法从 backend/app/paths.py 读取 APP_VERSION")
    return m.group(1)


CUR_VERSION = _app_version()
MARK_H = f'"桌面版 · v{CUR_VERSION}"'
RE_H1 = re.compile(r'local_version:"\d+\.\d+\.\d+"')
RE_H2 = re.compile(r'"桌面版 · v\d+\.\d+\.\d+"')

# ---------- L. 场景导出 / 导入接后端（v1.1.21） ----------
# ce()：原版是纯客户端导出（含原始 headers/凭据，不脱敏）。改为：已保存场景走脱敏导出接口，否则/失败回退原逻辑。
MARK_L = '"/api/scenario/"+encodeURIComponent(n.id)+"/export"'
OLD_L = (
    'function ce(){if(!n.steps.length){_("当前场景没有步骤","err");return}'
    'const L={kind:"utweb-scenario",version:1,name:n.name||"未命名场景",description:n.description||"",steps:n.steps};'
    'Vr(L,`${r_(n.name,"scenario")}.json`),_(`已导出 ${n.steps.length} 个步骤`,"ok")}'
    'async function q(L){var H;const O=(H=L.target.files)==null?void 0:H[0];if(L.target.value="",!!O)try{'
    'const ae=JSON.parse(await O.text());'
    'if((ae==null?void 0:ae.kind)!=="utweb-scenario"||!Array.isArray(ae.steps)){'
    '_("不是有效的场景文件（需用本工具导出的 JSON）","err");return}'
    'n.id="",n.name=ae.name||"导入的场景",n.description=ae.description||"",'
    'n.steps=ae.steps.map(U=>({id:Math.random().toString(36).slice(2,10),'
    'type:typeof(U==null?void 0:U.type)=="string"&&U.type?U.type:"ssh_exec",'
    'name:(U==null?void 0:U.name)||J((U==null?void 0:U.type)||"ssh_exec"),'
    'params:U!=null&&U.params&&typeof U.params=="object"?{...U.params}:{},'
    'save_as:(U==null?void 0:U.save_as)||"",'
    'expect:{op:"",value:"",value2:"",...U!=null&&U.expect&&typeof U.expect=="object"?U.expect:{}},'
    'retries:Number(U==null?void 0:U.retries)||0,timeout:Number(U==null?void 0:U.timeout)||10,'
    'continue_on_fail:!!(U!=null&&U.continue_on_fail),enabled:(U==null?void 0:U.enabled)!==!1,'
    'note:(U==null?void 0:U.note)||""})),c.value=null,C.value="",'
    '_(`已导入 ${n.steps.length} 个步骤，确认后点保存`,"ok")}catch(ae){_("导入失败："+ae.message,"err")}}'
)
NEW_L = (
    # ce()：保留原「导出」入口；已保存场景走后端脱敏导出，拿到包后仍用原下载函数 Vr 与同款文件名（v1.1.22 加固见下）
    #  - 未保存场景或后端不可用：必须 window.confirm 二次确认才本地导出（本地导出不清敏感字段），并明确提示"未脱敏"
    #  - 导出成功 toast 显示后端清空的敏感字段数量 secrets_scrubbed
    'function ce(){if(!n.steps.length){_("当前场景没有步骤","err");return}'
    'const L=()=>{const t={kind:"utweb-scenario",version:1,name:n.name||"未命名场景",'
    'description:n.description||"",steps:n.steps};Vr(t,`${r_(n.name,"scenario")}.json`),'
    '_(`已导出 ${n.steps.length} 个步骤（本地导出，未脱敏）`,"ok")};'
    'if(!n.id){if(!window.confirm("当前场景尚未保存，无法使用后端脱敏导出。本地导出的 JSON 不会清除密码/令牌等敏感字段，仍要导出吗？"))return;L();return}'
    'fetch("/api/scenario/"+encodeURIComponent(n.id)+"/export").then(async t=>{'
    'const e=await t.json().catch(()=>({}));if(!t.ok)throw new Error(e.error||("HTTP "+t.status));return e})'
    '.then(t=>{const e={kind:"utweb-scenario",version:1,schema:t.schema||"utw.scenario/1",'
    'name:t.name||n.name||"未命名场景",description:t.description||"",steps:t.steps||[],'
    'dataset:t.dataset||[],secrets_removed:!!t.secrets_removed,secrets_scrubbed:Number(t.secrets_scrubbed)||0};'
    'Vr(e,`${r_(n.name||t.name,"scenario")}.json`),'
    '_(`已导出 ${e.steps.length} 个步骤（敏感字段已脱敏 ${e.secrets_scrubbed} 项，导出的是已保存版本）`,"ok")})'
    '.catch(t=>{if(!window.confirm("后端脱敏导出不可用（"+t.message+"）。本地导出的 JSON 不会清除密码/令牌等敏感字段，仍要导出吗？")){_(`已取消导出：${t.message}`,"err");return}'
    'L(),_(`后端脱敏导出不可用，已回退本地导出（未脱敏）：${t.message}`,"err")})}'
    # q()：文件 → 后端导入（默认 rename 冲突策略、非法步骤计数）→ 刷新列表并载入首个导入结果
    'async function q(L){var H;const O=(H=L.target.files)==null?void 0:H[0];if(L.target.value="",!!O)try{'
    'const ae=JSON.parse(await O.text());'
    'if(!ae||typeof ae!="object"){_("不是有效的场景文件（需用本工具导出的 JSON）","err");return}'
    'const R=await fetch("/api/scenario/import",{method:"POST",headers:{"Content-Type":"application/json"},'
    'body:JSON.stringify({data:ae,policy:"rename"})}),V=await R.json().catch(()=>({}));'
    'if(!R.ok)throw new Error(V.error||("HTTP "+R.status));'
    'if(!V.created&&!V.updated){const F=(V.items||[])[0]||{};throw new Error(F.error||"没有可导入的场景")}'
    'await D();'
    'const ge=(V.items||[]).find(item=>item.action==="created"||item.action==="updated");'
    'if(ge&&ge.id){g.value=ge.id;await M()}'
    '_(`已导入场景库：新增 ${V.created||0} 个${V.updated?`、覆盖 ${V.updated} 个`:""}'
    '${V.invalid_steps?`，忽略 ${V.invalid_steps} 个无效步骤`:""}${V.failed?`，${V.failed} 个失败`:""}`,"ok")'
    '}catch(ae){_("导入失败："+ae.message,"err")}}'
)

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

# ---------- N. SFTP 下载保存位置（v1.1.24） ----------
MARK_N = "/api/sftp/download-save"
OLD_N1 = (
    'function qe(Me){const De=document.createElement("a");De.href=$t.downloadUrl(U,O.path),'
    'De.download=O.name,document.body.appendChild(De),De.click(),De.remove(),'
    'ae.dlProgress=0,ae.dlNative=!1,r(Me,"ok")}'
)
NEW_N1 = (
    'function qe(Me){ae.__utwBusy=!0;fetch("/api/sftp/download-save",{method:"POST",'
    'headers:{"Content-Type":"application/json"},'
    'body:JSON.stringify({session_id:U,path:O.path})})'
    '.then(function(x){return x.json().catch(function(){return{}}).then(function(j){'
    'if(!x.ok)throw new Error(j.error||("HTTP "+x.status));return j})})'
    '.then(function(j){'
    'if(j.fallback){const De=document.createElement("a");De.href=$t.downloadUrl(U,O.path);'
    'De.download=O.name;document.body.appendChild(De);De.click();De.remove();r(Me,"ok");return}'
    'if(j.canceled){r("已取消下载 "+O.name,"info");return}'
    'r("已保存 "+j.name+" → "+j.path+"（"+j.size+" 字节）","ok")})'
    '.catch(function(e){r(e&&e.message||"下载失败","err")})'
    '.then(function(){ae.__utwBusy=!1;ae.downloading=!1;ae.dlProgress=0;ae.dlNative=!1;ae.dlCtrl=null})}'
)
OLD_N2 = 'finally{ae.downloading=!1,ae.dlCtrl=null}'
NEW_N2 = 'finally{!ae.__utwBusy&&(ae.downloading=!1),ae.dlCtrl=null}'
OLD_N3 = 'Ui(await $t.zipBlob(H,L,ge,U.dlCtrl.signal),ge),r(`已打包下载 ${L.length} 项`,"ok"),te.value=[]'
MARK_N3 = "window.__utwSaveBlob?"
NEW_N3 = (
    '(window.__utwSaveBlob?await window.__utwSaveBlob(await $t.zipBlob(H,L,ge,U.dlCtrl.signal),ge)'
    ':(Ui(await $t.zipBlob(H,L,ge,U.dlCtrl.signal),ge),!0))&&(te.value=[])'
)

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
        msgs.append(f"H 版本号字面量: 已是 v{CUR_VERSION}，跳过")
    elif len(RE_H1.findall(s)) == 1 and len(RE_H2.findall(s)) == 1:
        old_h = f"{RE_H1.findall(s)[0]} / {RE_H2.findall(s)[0]}"
        s = RE_H1.sub(f'local_version:"{CUR_VERSION}"', s)
        s = RE_H2.sub(f'"桌面版 · v{CUR_VERSION}"', s)
        msgs.append(f"H 版本号字面量: {old_h} → {CUR_VERSION}（侧栏页脚 + 设置页默认 local_version）")
    else:
        raise SystemExit(
            f"[H] 未找到唯一的补丁锚点（local_version={len(RE_H1.findall(s))} footer={len(RE_H2.findall(s))}），前端产物版本不符"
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

    # I2（N 段替换 qe 后原 MARK_I2 不再存在，以 MARK_N 判断已应用）
    if MARK_I2 in s or MARK_N in s:
        msgs.append("I2 SFTP 下载状态条: 已是补丁版本，跳过")
    elif s.count(OLD_I4) == 1:
        s = s.replace(OLD_I4, NEW_I4)
        msgs.append("I2 SFTP 下载状态条: 下载后不再显示常驻「已交给浏览器下载」提示条")
    else:
        raise SystemExit(f"[I2] 未找到唯一的补丁锚点（count={s.count(OLD_I4)}），前端产物版本不符")

    # L
    if MARK_L in s:
        msgs.append("L 场景导出/导入接后端: 已是补丁版本，跳过")
    elif s.count(OLD_L) == 1:
        s = s.replace(OLD_L, NEW_L)
        msgs.append("L 场景导出/导入接后端: 导出走脱敏接口、导入走后端入库（兼容旧版客户端文件）")
    else:
        raise SystemExit(f"[L] 未找到唯一的补丁锚点（count={s.count(OLD_L)}），前端产物版本不符")

    # N
    if MARK_N in s:
        msgs.append("N SFTP 下载保存位置: 已是补丁版本，跳过")
    elif s.count(OLD_N1) == 1 and s.count(OLD_N2) == 1 and s.count(OLD_N3) == 1:
        s = s.replace(OLD_N1, NEW_N1).replace(OLD_N2, NEW_N2).replace(OLD_N3, NEW_N3)
        msgs.append("N SFTP 下载保存位置: 单文件走 /api/sftp/download-save、打包下载走 __utwSaveBlob（另存为/下载路径）")
    else:
        raise SystemExit(
            f"[N] 未找到唯一的补丁锚点（qe={s.count(OLD_N1)} finally={s.count(OLD_N2)} zip={s.count(OLD_N3)}），"
            "前端产物版本不符"
        )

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
