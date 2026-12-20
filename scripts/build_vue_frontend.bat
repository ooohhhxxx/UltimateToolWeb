@echo off
rem 可选：构建 frontend/src 下的自研 Vue3 版界面（默认发布不构建它，v1.1.9 原版界面以 frontend\v1.1.9-dist 为准）
rem 注意：自研版界面功能比原版少，构建后会用自研版覆盖 backend\static，之后请重新执行 build_release.bat 或重新复制 v1.1.9-dist
setlocal
cd /d "%~dp0\.."
cd frontend
if not exist node_modules (
  call npm install --registry=https://registry.npmmirror.com || exit /b 1
)
call npm run build || exit /b 1
cd ..
if exist backend\static rmdir /s /q backend\static
xcopy /e /i /q frontend\dist backend\static >nul || exit /b 1
echo 已用自研 Vue 版覆盖 backend\static
endlocal
