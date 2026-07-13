@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"

powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0tools\build_windows.ps1" %*
if errorlevel 1 (
    echo.
    echo [错误] Windows 构建失败，请查看上方日志。
    exit /b 1
)

echo.
echo [完成] dist\NikonWatermark\NikonWatermark.exe
exit /b 0
