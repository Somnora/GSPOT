@echo off
setlocal enabledelayedexpansion

echo ===================================================
echo   GSPOT - Windows Executable Build Pipeline
echo ===================================================
echo.

:: 1. Check Python
where python >nul 2>&1
if %ERRORLEVEL% neq 0 (
    echo [ERROR] Python is not found on PATH. Please install Python 3.9+ and add to PATH.
    pause
    exit /b 1
)

echo [1/4] Setting up Python virtual environment...
if not exist ".venv" (
    python -m venv .venv
)
call .venv\Scripts\activate.bat

echo [2/4] Installing dependencies...
python -m pip install --upgrade pip
pip install -r requirements.txt
pip install pyinstaller

echo [3/4] Ensuring Windows .ico is generated...
if not exist "assets\icon.ico" (
    python scripts\generate_ico.py
)

echo [4/4] Building standalone GSPOT-^<version^>-windows.exe with PyInstaller...
pyinstaller GSPOT-Windows.spec --noconfirm --clean

if %ERRORLEVEL% equ 0 (
    echo.
    echo ===================================================
    echo   BUILD SUCCESSFUL!
    echo   Output binary: dist\GSPOT-^<version^>-windows.exe
    echo ===================================================
) else (
    echo.
    echo [ERROR] PyInstaller build failed. Check error log above.
    pause
    exit /b 1
)

pause
