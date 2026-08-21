# G-Spot for Windows

Standalone Google Cloud SDK status monitor & system tray utility for Windows 10 & 11.

## Quick Start (Precompiled Binary)

A ready-to-use standalone executable is included directly in this directory:

1. Double-click **`GSPOT.exe`** (or launch from PowerShell: `Start-Process .\windows\GSPOT.exe`).
2. Look at your Windows Taskbar tray (bottom-right near the clock, or inside the `^` overflow menu).
3. **Left-click** or **Right-click** the Cloud icon to access the status menu, switch GCP projects, check ADC credentials, and launch Google Cloud Console.

---

## Building from Source

### Prerequisites
- Python 3.9+
- [Google Cloud SDK (`gcloud`)](https://cloud.google.com/sdk/docs/install)

### Setup & Build Commands
```powershell
# 1. Create and activate virtual environment
python -m venv .venv
.\.venv\Scripts\Activate.ps1

# 2. Install dependencies & PyInstaller
pip install -r requirements.txt
pip install pyinstaller

# 3. Compile standalone GSPOT.exe
.\windows\build_windows.bat
# Output is saved to dist\GSPOT.exe and windows\GSPOT.exe
```

---

## Windows-Specific Features
- **Native Taskbar Tray Integration:** Runs in the background using lightweight Win32 APIs. Left-click or right-click instantly opens the menu.
- **Auto-Discovery of gcloud:** Automatically locates `gcloud.cmd` in standard AppData or Program Files paths even if not on global PATH.
- **Clean Background Polling:** All health checks and gcloud CLI calls run silently without flashing command prompt windows.
- **Interactive Re-Auth Console:** 1-click "Connect All (User + ADC)" launches an interactive console to authenticate both user login and Application Default Credentials.
