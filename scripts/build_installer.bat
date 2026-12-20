@echo off
rem 生成 Windows 安装包：dist\UltimateToolWeb-Setup.exe（Inno Setup 6）
rem 需要 ISCC.exe（安装 Inno Setup 6 后自动找到；也可用环境变量 INNO_SETUP_ISCC 指定路径）
setlocal
cd /d "%~dp0\.."

if not exist "dist\UltimateToolWeb\UltimateToolWeb.exe" (
  echo 缺少 dist\UltimateToolWeb\UltimateToolWeb.exe，请先运行 scripts\build_release.bat 或 scripts\patch_frontend.py + PyInstaller
  exit /b 1
)

set "ISCC="
if defined INNO_SETUP_ISCC if exist "%INNO_SETUP_ISCC%" set "ISCC=%INNO_SETUP_ISCC%"
if not defined ISCC if exist "%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe" set "ISCC=%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe"
if not defined ISCC if exist "%ProgramFiles%\Inno Setup 6\ISCC.exe" set "ISCC=%ProgramFiles%\Inno Setup 6\ISCC.exe"
if not defined ISCC if exist "%~dp0..\..\.tools\is605\app\ISCC.exe" set "ISCC=%~dp0..\..\.tools\is605\app\ISCC.exe"
if not defined ISCC if exist "%~dp0..\.tools\is605\app\ISCC.exe" set "ISCC=%~dp0..\.tools\is605\app\ISCC.exe"
if not defined ISCC (
  echo 未找到 Inno Setup 6 编译器 ISCC.exe：请安装 Inno Setup 6，或用环境变量 INNO_SETUP_ISCC 指向 ISCC.exe
  exit /b 2
)

echo 使用编译器：%ISCC%
"%ISCC%" "%~dp0installer.iss" || exit /b 1
echo.
echo 安装包已生成：dist\UltimateToolWeb-Setup.exe
endlocal
