# UltimateToolWeb — 调试工具（v1.1.9 重建版）

> 2026-12-13 发布 v1.1.9 之后原工程源码丢失。本工程基于找回的 v1.6.8 源码与 v1.1.9 前端构建产物反推出的接口契约重建：
> - 后端：Python 3.13 + FastAPI + uvicorn（paramiko / pyserial / pymodbus / python-snap7 / httpx）
> - 前端：Vue 3 + Vite（`frontend/`，构建产物输出到 `backend/static/`）
> - 桌面壳：pywebview（`backend/desktop.py`），可用 PyInstaller 打成免安装目录版

## 功能

| 模块 | 说明 |
|---|---|
| SSH 远程管理 | 多会话标签、WebSocket 交互终端、SFTP 文件管理（列目录/上传下载/编辑/权限/重命名/递归删除/打包下载）、常用连接记录、快捷命令片段 |
| Modbus TCP/RTU/ASCII | 连接管理、四类点位读写、点位表定时监控、报文日志 |
| S7 PLC | Rack/Slot 连接、DB/M/I/Q 地址读写（BOOL/BYTE/WORD/INT/DWORD/DINT/REAL）、读块 HEX、地址表批量轮询 |
| 串口调试 | 串口枚举、参数配置、实时流接收、HEX/文本发送、循环发送、接收导出 |
| HTTP 调试 | 任意方法请求、RCS-2000 模板、自动 X-lr-request-id、自签名证书跳过、二进制 HEX、历史记录 |
| 场景编排 | 多协议步骤串联、变量替换、断言/重试/超时、失败自动匹配知识库、Markdown 报告导出、运行历史 |
| 诊断知识库 | 20 条内置故障条目 + 自定义条目 CRUD、关键词检索、故障文本匹配 |
| 审计日志 | 写操作留痕、筛选、统计、CSV 导出（防公式注入）、只读模式拦截 |
| 设置 | 常规偏好、在线更新（多源 version.json + SHA256 校验）、整机备份/恢复、连接记录导入导出 |

## 目录

```
UltimateToolWeb/
  backend/
    main.py                  FastAPI 入口与全部 /api/* 路由
    desktop.py               桌面壳入口（uvicorn + pywebview）
    app/
      contract.py            ok() / fail() / respond() 统一响应
      paths.py               资源目录、数据目录（%APPDATA%/UltimateToolWeb）
      store.py               JSON 文件存储（settings / records / points / scenarios / kb / http）
      services/
        audit.py             审计日志 + 只读模式
        ssh.py               SSH 多会话 / 终端 / SFTP
        modbus.py            Modbus TCP/RTU/ASCII
        s7.py                S7 PLC
        serial_service.py    串口 + WebSocket 广播
        kb.py                诊断知识库
        http_client.py       HTTP 调试
        scenario.py          场景编排
        update.py            在线更新
    tests/                   pytest（26 项）
  frontend/                  Vue3 + Vite 源码
    src/App.vue              侧栏 / 顶栏 / 视图切换（hash 路由 #ssh #modbus …）
    src/api.js               后端接口封装
    src/store.js             全局状态（连接状态、设置、toast）
    src/views/               9 个功能页面
  scripts/                   开发与发布脚本
  UltimateToolWeb.spec       PyInstaller 配置
  requirements.txt           后端依赖
```

## 快速开始

```powershell
# 1) 创建虚拟环境并安装后端依赖
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt

# 2) 安装前端依赖并构建（产物会复制到 backend\static）
cd frontend
npm install --registry=https://registry.npmmirror.com
npm run build
cd ..
xcopy /e /i /y frontend\dist backend\static

# 3) 启动桌面版（或加 --no-window 仅启动服务，用浏览器访问 http://127.0.0.1:<port>/）
cd backend
..\.venv\Scripts\python.exe desktop.py
```

开发调试：

```powershell
# 终端 A：后端热重载（127.0.0.1:8000）
scripts\dev_backend.bat
# 终端 B：Vite 开发服务器（127.0.0.1:5173，/api 与 WS 代理到 8000）
scripts\dev_frontend.bat
```

接口文档：启动后访问 `http://127.0.0.1:8000/api/docs`。
数据目录：默认 `%APPDATA%\UltimateToolWeb`，可用环境变量 `UTW_DATA_DIR` 覆盖。

## 测试

```powershell
cd backend
..\.venv\Scripts\python.exe -m pytest tests -q
```

覆盖：设置/连接记录/审计/SSH+SFTP（假 SFTP）、Modbus（假客户端）、S7 地址解析与读写（假客户端）、串口（假串口对象 + WS 广播）、知识库、场景编排（变量/断言/失败诊断/只读拦截）、HTTP 调试（本地测试服务器）、在线更新（mock 源与下载）。

## 发布打包

```bat
scripts\build_release.bat
```

脚本依次执行：前端构建 → 复制到 `backend\static` → PyInstaller 打包，产物位于 `dist\UltimateToolWeb\UltimateToolWeb.exe`。
安装包（Setup.exe）可用 Inno Setup 对 `dist\UltimateToolWeb` 目录再封装。

## 版本与更新

- 版本号位于 `backend/app/paths.py` 的 `APP_VERSION`（当前 `1.1.9`）。
- 更新检查读取 `version.json`（`version` / `url` / `size` / `notes` / `date` / `sha256` / `mirrors`），候选源：Gitee 原始文件、GitHub Pages `tool-site-web`、`tool-site-mirror`，可用环境变量 `UTW_UPDATE_FEED` 覆盖。
