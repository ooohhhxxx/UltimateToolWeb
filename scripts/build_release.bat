@echo off
rem 一键构建：前端 npm build -> 复制到 backend/static -> PyInstaller 打包
setlocal
cd /d "%~dp0\.."

echo [1/3] 构建前端...
cd frontend
if not exist node_modules (
  call npm install --registry=https://registry.npmmirror.com || exit /b 1
)
call npm run build || exit /b 1
cd ..

echo [2/3] 复制静态资源到 backend\static...
if exist backend\static rmdir /s /q backend\static
xcopy /e /i /q frontend\dist backend\static >nul || exit /b 1

echo [3/3] PyInstaller 打包...
set PY=python
if exist .venv\Scripts\python.exe set PY=.venv\Scripts\python.exe
"%PY%" -m PyInstaller --noconfirm UltimateToolWeb.spec || exit /b 1

echo.
echo 构建完成：dist\UltimateToolWeb\UltimateToolWeb.exe
endlocal
