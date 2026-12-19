@echo off
rem 启动后端（默认 127.0.0.1:8000），需先准备 .venv 并安装 requirements.txt
cd /d "%~dp0\..\backend"
if exist "..\.venv\Scripts\python.exe" (
  "..\.venv\Scripts\python.exe" -m uvicorn main:app --host 127.0.0.1 --port 8000 --reload
) else (
  python -m uvicorn main:app --host 127.0.0.1 --port 8000 --reload
)
