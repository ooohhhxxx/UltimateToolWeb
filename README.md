# UltimateToolWeb — 调试工具（v1.1.27 Modbus 报错提示优化版）

> **当前发布版本：v1.1.27**（2026-12-30，Modbus 报错提示优化版：Modbus 读取/写入失败不再直接弹出 pymodbus 英文原始异常——设备返回的异常码（01 非法功能、02 非法数据地址、03 非法数据值、04 从站设备故障、06 从站设备忙等）翻译成中文说明与处理建议（如异常码 02 提示「设备可能只有保持寄存器，请改用 03:读保持寄存器」）；设备/网络关闭连接时给出原因提示（地址越界、数量过大或不支持该功能码）并自动重连，重连失败则标记连接已断开；无响应/超时与连接失败也有明确中文提示；「快速读写」地址栏下方新增地址换算提示（协议地址从 0 开始：40001→0、30001→0），避免把 4xxxx 编号直接当地址填写。
>
> **v1.1.26**（2026-12-27，终端 sz 下载修复版：修复部分设备（精简 BusyBox，没有 `base64` 命令）上终端 `sz` 下载报「base64: not found」或没有反应——命令通道下载改为 `wc -c` 探测大小 + `cat` 流式读取原始字节（`wc` 不可用时跳过），不再依赖远端 `base64`；会话已有文件通道（原生 SFTP 或 v1.1.25 的命令通道 ExecFS）时 `sz` 优先走文件通道、失败再回落 `cat`；终端接管增强：不带文件的 `sz` 直接给出用法提示（不再下发给设备，避免设备无 ZMODEM 时报错或卡住），用 ↑ 翻历史 / Home·End·Tab 等编辑键 / 括号粘贴后行缓冲追踪丢失时改从终端回显尾部识别，仍能接管；新增 SSH 死连接检测——传输层断开后会话列表显示未连接，执行命令 / 下载提示「SSH 连接已断开，请点击「重连」」，不再出现 paramiko「SSH session not active」。后端新增 `SSHManager.exec_bytes`、`session_alive`；tests/ui 的 SSH 模拟设备改为「有 wc/cat、无 base64」并新增无参 sz、Home 键、方向键历史等断言）。
>
> **v1.1.25**（2026-12-27，无 SFTP 命令通道文件管理版：当设备没有可用的 SFTP 子系统（`open_sftp` 报 `EOF during negotiation` / `Channel closed.` 等）时，自动改用 SSH `exec` 命令通道（`ls`/`stat`/`cat`/`mv`/`rm`/`mkdir`/`rmdir`/`chmod`）驱动文件面板——列目录、进入/返回、新建目录、重命名、改权限、上传、下载（沿用下载路径/另存为）、打包下载与文本编辑保存全部照常可用；原生 SFTP 失败会重试一次再降级，`stat` 不可用时回退解析 `ls -la`；只读模式仍拦截全部写操作；会话接口新增 `sftp_mode`（`sftp` / `exec`）。新增 `services/exec_fs.py`；tests/ui 新增第 13 个模块「SSH 命令通道文件管理」与无 SFTP 模拟 sshd（端口 2223）。
>
> **v1.1.24**（2026-12-27，下载保存位置版：移除远程文件面板的「SFTP 不可用也能下载」提示条；设置 →「日志与数据」新增「下载路径」——留空 = 每次下载弹出系统「另存为」对话框自选位置（记住上次目录），填写目录 = 直接保存到该目录（同名自动加序号，支持「选择…」文件夹对话框、手动输入与恢复「每次询问」）；终端 `sz`、SFTP 单文件与 SFTP 打包下载统一按此规则保存到本机并提示保存路径；无系统对话框环境自动回退浏览器下载；新增 `POST /api/ssh/download`、`POST /api/sftp/download-save`、`POST /api/download/save`、`POST /api/dialog/pick-folder` 与 `services/filedlg.py` / `downloads.py`）。
>
> **v1.1.23**（2026-12-27，终端 sz 接管下载版：在 SSH 终端里输入 `sz <文件>` 会被客户端接管——拦截回车并发送 Ctrl+U 清行，改调 `POST /api/ssh/exec-download` 经 SSH 命令通道（`wc -c` 校验大小 + `base64` 取回内容，上限 16MB、下载后字节数校验）生成浏览器下载，不依赖 SFTP 子系统或 ZMODEM，适合 sshd 无 SFTP 的嵌入式设备；相对路径按终端提示符里的当前目录解析，支持多文件与含空格/引号路径；SFTP 不可用时远程文件面板显示「sz 可用」提示。后端只读模式对命令下载放行（纯读取，记审计），对外 `POST /api/ssh/exec` 仍被只读拦截）。
>
> **v1.1.22**（2026-12-26，体验与发布防线版：场景导出在未保存或后端不可用时**必须二次确认**且提示不脱敏，导出 toast 显示清空的敏感字段数量 `secrets_scrubbed`；场景页「批量 / 循环」面板新增未保存修改提示、「保存并运行」按钮、面板运行期间禁用原「运行」按钮；更新清单验签支持**多公钥轮换**（`MANIFEST_PUBKEYS_B64`）与**口令加密私钥**（`UTW_SIGN_PASSPHRASE` / `--prompt-passphrase`），验签失败与网络故障分开提示；`scenario` 模块拆分为 `scenario_rules` / `scenario_engine` / `scenario.py` 门面；新增 `scripts/bump_version.py` 版本一键升级与 `--check` 自检；CI 扩展版本一致性校验与 `patch_frontend.py` 幂等自检）。
>
> **v1.1.21**（2026-12-26，场景页补全与更新清单签名版：场景编排页「导出场景」改走后端脱敏接口——已保存场景导出时清空 Authorization/password/token 等敏感键值并标记 `secrets_removed`，未保存/接口失败自动回退本地导出；「导入场景」改走后端入库——同名自动改名「（导入）」、非法步骤丢弃并计数、兼容旧版 `utweb-scenario` 文件、单事务落库；新增「批量 / 循环」运行面板——变量集 dataset（每行 `k=v, k=v` 或 JSON 数组）批量运行、循环轮次（0=持续运行）/轮间隔/失败即停、停止、保存变量集到场景、自绘每次执行汇总表；更新清单启用 Ed25519 签名——`version.json` 含 `alg/sig`，客户端内置公钥强制验签（未签名或篡改的源直接跳过，无跳过开关），新增 `scripts/sign_version.py` 签名/校验工具与 `services/update_sig.py`）。
>
> **v1.1.20**（2026-12-26，场景编排增强版（后端能力）：场景 JSON 导出（敏感键脱敏）与导入（冲突三策略 rename/overwrite/skip、非法步骤计数、兼容旧版 `utweb-scenario` 文件、单事务）；变量集 `dataset` 数据驱动批量运行与执行汇总；循环执行（固定轮次/持续运行、失败即停、上限 500 次）；场景「停止」即时打断 SSH 长命令；串口 WebSocket 广播改事件循环队列）。
>
> **v1.1.19**（2026-12-24，工程化整理版：拆分 `desktop.py` 与 `ssh.py` 热点——Win32 窗口/互斥量独立为 `app/winapi.py`，SFTP 操作拆为 `app/services/sftp_ops.py` 混入类；前端补充脚本统一命名为 `utw-ui-fix.js` 并修正补丁文档；UI 自动化测试与模拟对端迁入仓库 `tests/ui` 并接入 GitHub Actions CI（后端 pytest + 语法/版本一致性检查）；版本检查探针改为强断言；新增 `SECURITY.md` 代码签名与更新签名评估）。
>
> **v1.1.18**（2026-12-24，只读模式与数据安全修复版：统一只读模式语义——拦截 SSH 执行命令与 HTTP 非只读请求、放行纯读取的 SFTP 打包下载；备份导入改为单事务原子回滚；旧数据迁移失败写入告警日志；系统托盘在资源管理器重启后自动恢复图标；修正连接记录错误提示文案）。
>
> **v1.1.17**（2026-12-23，系统托盘与窗口行为完善版：实现真正的系统托盘——关闭窗口选择「最小化到托盘」后隐藏到托盘，单击图标恢复窗口、右键菜单可显示主窗口或退出程序；重复启动时能唤醒托盘中的已有窗口；「关闭窗口时」恢复两个选项并保留「直接退出」）。
>
> **v1.1.16**（2026-12-23，正确性与健壮性修复版：修复 SSH 执行命令超时实际不生效；HTTP 调试大响应改流式截断避免整包进内存；窗口置顶/记住位置大小设置真正生效；日志保留天数生效并按 2MB 轮转清理；备份补齐 HTTP 表单；SFTP 文本读取 8MB 上限、打包/上传流式处理、禁止删除远程根目录、上传文件名清洗；删除未引用的旧前端包等）。
>
> **v1.1.15**（2026-12-23，体验与健壮性优化版：在线更新支持静默升级（一次点击自动安装并重启、断点续传与失败重试、优先使用上次可用的更新源）；应用单实例保护（重复启动激活已有窗口）；运行日志实时写入 `ultimatetool_web.log` 并 2MB×3 轮转；退出时自动 WAL checkpoint 清理；配置备份补全知识库/场景/历史/运行记录/审计并可下载整库 SQLite 快照；SFTP 下载统一走系统另存为；官网打不开时给出提示；WebView2 沙箱兼容新增 `UTW_WEBVIEW_NO_SANDBOX` 显式开关）。
>
> **v1.1.14**（2026-12-23，稳定性修复版：放宽检查更新超时到 12 秒（弱网/Gitee 慢时不再误报超时失败）；受限沙箱环境自动为 WebView2 追加 `--no-sandbox`，修复白屏）。\n>\n> **v1.1.13**（2026-12-22，SQLite 存储版：全部业务数据统一存入 `%APPDATA%/UltimateToolWeb/data.sqlite3`，写入不再整文件重写 + fsync（HTTP 历史 6.9ms→0.3ms、设置保存 7.0ms→0.8ms、审计写入 70.5ms→0.3ms、审计日志页查询 400ms→3.2ms）；旧 JSON/JSONL 数据首次启动自动导入并改名 `*.pre-sqlite.bak` 保留；桌面壳新增 `UTW_WEBVIEW_DEBUG_PORT` 环境变量用于 WebView2 远程调试）。国内下载优先走 Gitee 镜像：`https://gitee.com/ooohhhxxx/tool-site-mirror/releases/download/latest/UltimateToolWeb-Setup.exe`（程序默认更新源也已改为 Gitee 优先、GitHub Pages 备用）。
>
> **v1.1.12**（2026-12-22）：审计日志改为追加式 JSONL 存储；清理入口冗余导入。
>
> **v1.1.11**（2026-12-22）：DPAPI 加密存储连接密码、检查更新并发探测、SFTP 下载线程池流式读取、存储写入优化、后端路由拆分。
>
> **v1.1.11**（2026-12-22）：DPAPI 加密存储连接密码、检查更新并发探测、SFTP 下载线程池流式读取、存储写入优化、后端路由拆分。
>
> **v1.1.10**（2026-12-20）：在 v1.1.9 重建版基础上修复：桌面版导出/下载无反应、状态栏提示不显示、HTTP 历史回填不带主机、串口未选端口无提示、场景菜单置灰无原因、轻提示停留过短；并开启在线自检更新（`version.json` 发布版本已升到 1.1.10，旧版 1.1.9 客户端可直接检查到并下载更新）。
>
> 2026-12-13 发布 v1.1.9 之后原工程源码丢失。本工程以**桌面安装版 v1.1.9 的实际行为**为基准重建，接口与界面均已对齐原版：
> - 前端：直接使用找回的 **v1.1.9 原版前端构建产物**（`frontend/v1.1.9-dist/`，目录名沿用），经 `scripts/patch_frontend.py` 打上 A~I 最小补丁（选中即复制开关、HTTP 历史回填、串口提示、状态栏 hint、场景菜单说明、toast 时长、版本号字面量、SFTP 统一下载），并追加 `utw-v115-fix.js`（备份数据库按钮、官网失败提示）与 `utw-v116-fix.js`（日志/关闭行为说明），界面、交互与原版一致
> - 后端：Python 3.13 + FastAPI + uvicorn（paramiko / pyserial / pymodbus / python-snap7 / httpx），按原版接口契约重写
> - 桌面壳：pywebview（`backend/desktop.py`），PyInstaller 打成免安装目录版
> - `frontend/src/` 下另保留一版自研 Vue3 界面（功能少于原版，默认**不构建**，见 `scripts/build_vue_frontend.bat`）

## 功能

| 模块 | 说明 |
|---|---|
| SSH 远程管理 | 多会话标签、xterm 终端（快捷键/片段/查找/日志/编码/时间戳）、SFTP 文件管理（上传下载/编辑/权限/重命名/递归删除/打包下载；无 SFTP 子系统时自动改用命令通道文件管理兜底）、连接记录 |
| Modbus TCP/RTU/ASCII | 连接管理、四类点位读写、点位表监控、HEX/DEC 显示 |
| S7 PLC | Rack/Slot 连接、DB/M/I/Q 地址读写（BOOL/BYTE/WORD/INT/DWORD/DINT/REAL）、读块 HEX、地址表批量轮询 |
| 串口调试 | 串口枚举、参数配置、实时流接收、HEX/文本发送、接收导出、编码切换 |
| HTTP 调试 | 任意方法请求、RCS-2000 模板、自动 X-lr-request-id、自签名证书跳过、二进制 HEX、历史记录 |
| 场景编排 | 多协议步骤串联、变量替换、断言/重试/超时、失败匹配知识库、Markdown 报告、运行历史 |
| 诊断知识库 | 原版 13 条内置故障条目 + 自定义条目 CRUD、检索 |
| 审计日志 | 写操作留痕（proto/action/target/改前/改后/结果）、筛选统计、CSV 导出、只读模式拦截 |
| 桌面壳 | 单实例保护（激活已有窗口，含从托盘唤醒）、系统托盘（最小化到托盘/单击恢复/右键退出）、运行日志轮转（2MB×3，按保留天数清理）、退出 WAL checkpoint、窗口置顶/位置记忆、受限环境 WebView2 兼容（`UTW_WEBVIEW_NO_SANDBOX` 可显式控制） |
| 设置 | 偏好设置、在线更新（多源 version.json + SHA256 校验、静默升级、断点续传）、完整 JSON 备份/恢复、整库 SQLite 快照下载、连接记录导入导出 |

## 目录

```
UltimateToolWeb/
  backend/
    main.py                  FastAPI 入口与全部 /api/* 路由（异常统一 {"error": "..."}）
    desktop.py               桌面壳入口（uvicorn + pywebview）
    app/
      contract.py            ApiError 业务异常
      paths.py               资源目录、数据目录（%APPDATA%/UltimateToolWeb，UTW_DATA_DIR 可覆盖）
      store.py               SQLite 存储层（kv / records / kb_custom / scenarios / http_history / scenario_runs / audit_logs）+ 默认设置
      data/                  内置数据：kb_builtin.json（13 条知识库）、http_templates.json（4 个 RCS 模板）
      services/              audit / ssh / exec_fs / modbus / s7 / serial_service / kb / http_client / scenario / update / update_sig / downloads / filedlg
    tests/                   pytest（139 项，含接口契约 / 功能 / SQLite 存储 / 清单验签 / 下载保存位置 / 命令通道文件管理 / v1.1.15~v1.1.27 新能力，全部用假客户端或本地 mock，不依赖真实设备）
  frontend/
    v1.1.9-dist/             原版 v1.1.9 前端构建产物（发布默认使用）
    src/                     自研 Vue3 界面（可选，默认不构建）
  assets/app.ico             程序图标（安装包与快捷方式图标）
  scripts/                   开发与发布脚本
    patch_frontend.py        原版前端最小补丁（选中即复制开关，构建前自动执行）
    build_release.bat        一键构建：前端补丁 → backend/static → PyInstaller → Setup.exe
    build_installer.bat      调用 Inno Setup 生成 dist\UltimateToolWeb-Setup.exe
    installer.iss            Inno Setup 安装包脚本（与旧版相同 AppId/安装目录/快捷方式）
    sign_version.py          更新清单 Ed25519 签名 / 校验（私钥在 .keys/update_ed25519.key，不入库；支持加密私钥）
    bump_version.py          版本号一键升级（bump_version.py 1.1.23）与一致性自检（--check，CI 使用）
    installer/ChineseSimplified.isl  安装向导简体中文语言文件
  UltimateToolWeb.spec       PyInstaller 配置（打包 static 与 app/data）
  requirements.txt           后端依赖
```

## 快速开始

```powershell
# 1) 安装后端依赖
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt

# 2) 发布构建（复制原版前端到 backend\static 并 PyInstaller 打包）
scripts\build_release.bat

# 3) 源码态直接运行
cd backend
..\.venv\Scripts\python.exe desktop.py            # 桌面窗口
..\.venv\Scripts\python.exe desktop.py --no-window --port 8000   # 仅服务，浏览器访问
```

接口文档：启动后访问 `http://127.0.0.1:<port>/api/docs`。
数据目录：默认 `%APPDATA%\UltimateToolWeb`，可用环境变量 `UTW_DATA_DIR` 覆盖。

## 测试

```powershell
cd backend
..\.venv\Scripts\python.exe -m pytest tests -q        # 17 项契约测试
```

界面自动化回归脚本与结果在上级目录 `shots/uitest/`（`test_*.js`，需本机模拟对端与 Edge）。
最新结果见上级目录 `版本对齐报告.md`。

## 发布打包

```bat
scripts\build_release.bat
```

依次执行：① 检查并给 `frontend\v1.1.9-dist` 打前端补丁 → ② 复制到 `backend\static` → ③ PyInstaller 打包 `dist\UltimateToolWeb\UltimateToolWeb.exe`（免安装目录版）→ ④ `scripts\build_installer.bat` 用 Inno Setup 生成安装包 `dist\UltimateToolWeb-Setup.exe`（约 22 MB）。

单独打安装包：`scripts\build_installer.bat`（需要 Inno Setup 6 的 `ISCC.exe`：自动查找常见安装路径，也可用环境变量 `INNO_SETUP_ISCC` 指定）。

安装包行为（与旧版 v1.1.9 安装程序保持一致）：

- AppId 沿用 `{C7E91A24-3B58-4D16-9F02-8A6D5E4B1C33}`，可直接覆盖升级旧版，不会产生重复卸载项
- 按用户安装到 `%LOCALAPPDATA%\Programs\UltimateToolWeb`（无需管理员）
- 桌面快捷方式「调试工具」、开始菜单「调试工具」组下的「调试工具」「卸载」
- 控制面板卸载项名称「调试工具」（显示版本 1.1.9），卸载程序 `unins000.exe`
- 窗口标题与 exe/快捷方式图标：标题「调试工具」，图标使用 `assets/app.ico`（exe 资源 + 运行时窗口图标）
- 安装向导为简体中文，安装完成可选直接运行

## 版本与更新

- 版本号位于 `backend/app/paths.py` 的 `APP_VERSION`（当前 `1.1.9`）。
- 更新检查读取 `version.json`（`version` / `url` / `size` / `notes` / `date` / `sha256` / `mirrors`），候选源：Gitee 原始文件、GitHub Pages `tool-site-web`、`tool-site-mirror`，可用环境变量 `UTW_UPDATE_FEED` 覆盖。

## 对原版前端的少量增强

- **窗口标题/图标与安装名称**：窗口标题与页面标题只保留「调试工具」；exe 与快捷方式使用 `assets/app.ico` 图标。
- **设置 → 快捷键「选中即复制」开关**：原版该行只有说明文字（自动复制常开）。补丁后该行右侧有可切换开关，状态存 `localStorage["utweb.term.autoCopy"]`（默认开启），关闭后终端选中文字不再自动进剪贴板，Ctrl+C / 右键菜单复制仍可用。实现：`scripts/patch_frontend.py` 给 `index-DXWJOkhb.js` 的选中回调加开关判断，`assets/utw-settings-fix.js` 注入开关 UI。

## 与原版的已知差异

- 存储介质：原版用 `~/.ultimatetool_web.json` + SQLite；本重建版沿用工程自身的 JSON 文件（`%APPDATA%\UltimateToolWeb`）。**首次运行不会自动继承原版安装的数据**（连接记录/设置/审计等为全新默认值）。
- 连接记录密码以本机 JSON 文件保存（公开接口不返回），未使用 Windows DPAPI 加密。
- 在线更新、日志打开等桌面行为为等价实现，未做真实安装包升级验证。
