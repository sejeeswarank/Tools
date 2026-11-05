@echo off
cd /d "%~dp0"
echo Building Media Tools.exe...
pyinstaller --noconfirm "Media Tools.spec"
if %errorlevel% equ 0 (
    echo.
    echo [SUCCESS] Built executable at dist\Media Tools.exe
) else (
    echo.
    echo [ERROR] Build failed. Make sure Media Tools.exe is not currently running.
)
pause

