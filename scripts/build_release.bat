@echo off
rem 一键构建：原版 v1.1.9 前端静态产物 -> 复制到 backend\static -> PyInstaller 打包 -> Inno Setup 安装包
setlocal
cd /d "%~dp0\.."
rem 固定时间戳，尽量让同源码重复构建结果一致（PyInstaller 6 支持 SOURCE_DATE_EPOCH）
set SOURCE_DATE_EPOCH=1767225600

echo [1/4] 检查原版 v1.1.9 前端产物...
if not exist frontend\v1.1.9-dist\index.html (
  echo 缺少 frontend\v1.1.9-dist\index.html，无法构建
  exit /b 1
)

echo [1.5/4] 打前端补丁（选中即复制开关，幂等）...
set PY0=python
if exist .venv\Scripts\python.exe set PY0=.venv\Scripts\python.exe
"%PY0%" scripts\patch_frontend.py || exit /b 1

echo [2/4] 复制静态资源到 backend\static...
if exist backend\static rmdir /s /q backend\static
xcopy /e /i /q frontend\v1.1.9-dist backend\static >nul || exit /b 1

echo [3/4] PyInstaller 打包...
set PY=python
if exist .venv\Scripts\python.exe set PY=.venv\Scripts\python.exe
"%PY%" -m PyInstaller --noconfirm UltimateToolWeb.spec || exit /b 1

echo.
echo [4/4] 生成安装包 Setup.exe...
call "%~dp0build_installer.bat"
if errorlevel 2 echo 已跳过安装包（未找到 Inno Setup 6 编译器）
set PY=python
if exist .venv\Scripts\python.exe set PY=.venv\Scripts\python.exe
"%PY%" scripts\write_build_info.py

echo.
echo 构建完成：
echo   免安装目录版：dist\UltimateToolWeb\UltimateToolWeb.exe
echo   安装包：      dist\UltimateToolWeb-Setup.exe
endlocal
