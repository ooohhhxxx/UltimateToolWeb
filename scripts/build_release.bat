@echo off
rem 一键构建：使用原版 v1.1.9 前端静态产物 -> 复制到 backend\static -> PyInstaller 打包
setlocal
cd /d "%~dp0\.."

echo [1/3] 检查原版 v1.1.9 前端产物...
if not exist frontend\v1.1.9-dist\index.html (
  echo 缺少 frontend\v1.1.9-dist\index.html，无法构建
  exit /b 1
)

echo [1.5/3] 打前端补丁（选中即复制开关，幂等）...
set PY0=python
if exist .venv\Scripts\python.exe set PY0=.venv\Scripts\python.exe
"%PY0%" scripts\patch_frontend.py || exit /b 1

echo [2/3] 复制静态资源到 backend\static...
if exist backend\static rmdir /s /q backend\static
xcopy /e /i /q frontend\v1.1.9-dist backend\static >nul || exit /b 1

echo [3/3] PyInstaller 打包...
set PY=python
if exist .venv\Scripts\python.exe set PY=.venv\Scripts\python.exe
"%PY%" -m PyInstaller --noconfirm UltimateToolWeb.spec || exit /b 1

echo.
echo 构建完成：dist\UltimateToolWeb\UltimateToolWeb.exe
endlocal
