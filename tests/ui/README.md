# UI 自动化回归测试（`tests/ui`）

通过 `playwright-core` 的 CDP 连接真实桌面窗口中的 WebView2，对 12 个功能模块做端到端断言；配套的 mock 服务模拟 SSH/Modbus/S7/HTTP 对端，无需真实设备。

## 目录

| 文件 | 说明 |
|---|---|
| `test_*.js` | 12 个模块的界面断言（SSH、Modbus、S7、串口、HTTP、场景、知识库、审计、设置、选中即复制、修复探针、版本检查） |
| `lib.js` | 连接工具：`UTW_CDP=http://127.0.0.1:9336` 时附着真实窗口，否则启动 Edge 无头；封装 `safeSave` 等 |
| `mocks/` | 本地模拟对端：`run_all.py` 同时启动 SSH(2222)/Modbus(1502)/S7(1102)/HTTP(18080) |
| `vdesk_app.py` | 在独立 Windows 虚拟桌面启动待测 exe，并自动确认「另存为」对话框 |
| `run_live_tests.py` + `live_server.py` + `shot_stream.py` | 顺序执行全部模块，实时写 `live/` 状态并通过 `http://localhost:8900/` 直播画面与进度 |
| `probe_tray_app.py` / `vdesk_single.py` / `vdesk_upgrade_test.py` | 桌面专项：托盘（14 项）、单实例/优雅退出（9 项）、静默自升级（12 项） |

## 运行步骤（Windows）

```powershell
# 1) 安装 node 依赖（仅首次）
cd UltimateToolWeb\tests\ui
npm install --registry=https://registry.npmmirror.com

# 2) 构建待测版本（在仓库根目录）
cd ..\..
scripts\build_release.bat

# 3) 启动模拟对端与直播页（各开一个终端 / 后台）
python tests\ui\mocks\run_all.py
python tests\ui\live_server.py 8900

# 4) 启动虚拟桌面中的真实应用窗口（调试端口 9336）
python tests\ui\vdesk_app.py tests\..\dist\UltimateToolWeb\UltimateToolWeb.exe tests\ui\vdesk-data 9336

# 5) 开另一个终端抓取画面流，然后运行全量回归
python tests\ui\shot_stream.py 9336
python tests\ui\run_live_tests.py http://127.0.0.1:<上一步日志里的应用端口>/ http://127.0.0.1:9336
```

也可直接对已启动窗口单独跑某个模块（需先设置 `UTW_CDP`）：

```powershell
$env:UTW_CDP="http://127.0.0.1:9336"
node test_audit.js http://127.0.0.1:<应用端口>/
```

> `live/`、`shots/`、`vdesk-data*/` 等运行时产物已在 `.gitignore` 中忽略。真实串口/PLC 硬件仍需人工或专用台架验证。
