@echo off
rem 启动 Vite 开发服务器（5173），/api 与 WebSocket 自动代理到 127.0.0.1:8000
cd /d "%~dp0\..\frontend"
if not exist node_modules (
  call npm install --registry=https://registry.npmmirror.com
)
call npm run dev
