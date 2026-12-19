# UltimateToolWeb — 调试工具（重建版，目标：v1.1.9）

> 2026-12-13 发布 v1.1.9 之后原工程源码丢失。本工程基于找回的 v1.6.8 源码与 v1.1.9 前端产物反推出的接口契约重建：
> - 后端：Python 3.13 + FastAPI + uvicorn（paramiko / pyserial / pymodbus / python-snap7 / httpx）
> - 前端：Vue 3 + Vite（`frontend/`，构建产物输出到 `backend/static/`）

## 目录

```
backend/
  main.py                  FastAPI 入口与全部 /api/* 路由
  app/
    contract.py            ok() / fail() / respond() 统一响应
    paths.py               资源目录、数据目录（%APPDATA%/UltimateToolWeb）
    store.py               JSON 文件存储（settings / records / points / scenarios / kb）
    services/
      audit.py             审计日志 + 只读模式
      ssh.py               SSH 多会话 / 终端 / SFTP
      ...                  modbus / serial / s7 / scenario / kb / http（建设中）
  tests/                   pytest
frontend/                  Vue3 前端（建设中）
```

## 运行（开发态）

```powershell
# 后端（依赖已装进 .venv）
cd backend
..\.venv\Scripts\python.exe -m uvicorn main:app --host 127.0.0.1 --port 8000
# 浏览器打开 http://127.0.0.1:8000/api/docs 可看接口文档

# 测试
..\.venv\Scripts\python.exe -m pytest tests -q
```

数据目录：默认 `%APPDATA%\UltimateToolWeb`，可用环境变量 `UTW_DATA_DIR` 覆盖。

## 重建进度

- [x] 基础设施：统一响应、JSON 存储、设置、审计、只读模式、备份导出/导入、连接记录
- [x] SSH 多会话 + WebSocket 终端 + SFTP（列表/读写/上传下载/打包/取消/进度）
- [ ] Modbus TCP
- [ ] 串口（含 WebSocket 流）
- [ ] S7
- [ ] 场景编排 / 知识库 / HTTP 调试 / 在线更新
- [ ] Vue3 前端全部页面
- [ ] 打包脚本（PyInstaller + Inno Setup）
