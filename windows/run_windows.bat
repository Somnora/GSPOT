@echo off
setlocal enabledelayedexpansion

:: Launcher for GSPOT on Windows
if exist ".venv\Scripts\pythonw.exe" (
    start "" ".venv\Scripts\pythonw.exe" main.py
) else if exist ".venv\Scripts\python.exe" (
    start "" ".venv\Scripts\python.exe" main.py
) else (
    start "" pythonw main.py
)
