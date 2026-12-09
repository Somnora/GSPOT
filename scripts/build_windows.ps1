# PowerShell Build Script for GSPOT Windows Executable
$ErrorActionPreference = "Stop"

Write-Host "===================================================" -ForegroundColor Cyan
Write-Host "  GSPOT - Windows Executable Build Pipeline" -ForegroundColor Cyan
Write-Host "===================================================" -ForegroundColor Cyan
Write-Host ""

# 1. Virtual environment setup
Write-Host "[1/4] Setting up Python virtual environment..." -ForegroundColor Yellow
if (-not (Test-Path ".venv")) {
    python -m venv .venv
}
& ".\.venv\Scripts\Activate.ps1"

# 2. Dependencies
Write-Host "[2/4] Installing dependencies & PyInstaller..." -ForegroundColor Yellow
python -m pip install --upgrade pip
pip install -r requirements.txt
pip install pyinstaller

# 3. Icon validation
Write-Host "[3/4] Checking Windows icon assets..." -ForegroundColor Yellow
if (-not (Test-Path "assets\icon.ico")) {
    python scripts\generate_ico.py
}

# 4. PyInstaller Compilation
Write-Host "[4/4] Building standalone GSPOT-<version>-windows.exe with PyInstaller..." -ForegroundColor Yellow
pyinstaller GSPOT-Windows.spec --noconfirm --clean

$exe = Get-ChildItem "dist\GSPOT-*-windows.exe" -ErrorAction SilentlyContinue | Select-Object -First 1
if ($exe) {
    Write-Host ""
    Write-Host "===================================================" -ForegroundColor Green
    Write-Host "  BUILD SUCCESSFUL!" -ForegroundColor Green
    Write-Host "  Executable location: $($exe.FullName)" -ForegroundColor Green
    Write-Host "===================================================" -ForegroundColor Green
} else {
    Write-Error "Build finished without creating dist\GSPOT-<version>-windows.exe"
}
