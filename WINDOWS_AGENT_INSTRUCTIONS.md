# GSPOT - Windows Setup & Build Instructions for Antigravity Agent

This document provides exact steps for the Antigravity agent running on Windows (Bootcamp / PC) to verify, test, run, and compile **GSPOT** into a standalone Windows `.exe`.

---

## 1. Environment & Prerequisite Checks

Run these commands in PowerShell or Command Prompt to confirm environment health:

```powershell
# 1. Verify Python 3.9+ is on PATH
python --version

# 2. Verify Google Cloud SDK is installed and accessible
gcloud --version

# 3. Verify active gcloud authentication / account
gcloud auth list
```

*(Note: If `gcloud` is installed in standard locations like `%LOCALAPPDATA%\Google\Cloud SDK\google-cloud-sdk\bin` or `C:\Program Files (x86)\Google\Cloud SDK\google-cloud-sdk\bin`, GSPOT will automatically discover it even if not explicitly on PATH).*

---

## 2. Environment Setup & Dependency Installation

```powershell
# Navigate to project directory
cd \path\to\G-Spot

# Create virtual environment
python -m venv .venv

# Activate virtual environment
# In PowerShell:
.\.venv\Scripts\Activate.ps1
# Or in Command Prompt (cmd.exe):
.\.venv\Scripts\activate.bat

# Install core runtime dependencies
pip install --upgrade pip
pip install -r requirements.txt

# Install PyInstaller for compilation
pip install pyinstaller
```

---

## 3. Verify Headless Status & Test Suite

Before running the GUI/Tray, verify the core inspection routines:

```powershell
# 1. Run unit tests
pytest

# 2. Run GSPOT in headless status check mode (prints JSON/status and exits 0)
python main.py --status

# 3. Test with verbose debug logs
python main.py --debug --status
```

---

## 4. Build Standalone Windows Executable (`dist\GSPOT-<version>-windows.exe`)

You can build the binary using either the provided build script or PyInstaller directly:

### Option A: Using the Build Script
```powershell
# Run the batch build pipeline:
.\scripts\build_windows.bat
```

### Option B: Using PyInstaller Directly
```powershell
pyinstaller GSPOT-Windows.spec --noconfirm --clean
```

The resulting standalone executable will be at:
`dist\GSPOT-<version>-windows.exe`

---

## 5. Testing the Windows Binary

1. Test headless mode from the built `.exe`:
   ```powershell
   .\dist\GSPOT-<version>-windows.exe --status
   ```
2. Launch the System Tray background app:
   ```powershell
   Start-Process .\dist\GSPOT-<version>-windows.exe
   ```
3. Check the Windows System Tray (bottom-right corner next to the clock, or inside the `^` overflow chevron). You should see the colored cloud icon with status tooltips and context menus.

---

## 6. Windows-Specific Architecture Notes

- **System Tray Location:** Windows Notification Area (bottom-right taskbar).
- **Terminal Spawner (`gspot/terminal.py`):** On Windows (`win32`), clicking "Connect All (User + ADC)" spawns a visible `cmd.exe /k` running `gcloud auth login && gcloud auth application-default login` using `subprocess.CREATE_NEW_CONSOLE`.
- **ADC Path (`gspot/gcloud.py`):** Resolves to `%APPDATA%\gcloud\application_default_credentials.json`.
- **User Settings (`gspot/settings.py`):** Stored in `%APPDATA%\gspot\config.json`.
- **Clipboard (`gspot/clipboard.py`):** Uses Windows native `clip` utility.
- **Process Spawning:** All background polling calls use `subprocess.CREATE_NO_WINDOW` to prevent command prompt flashing.
