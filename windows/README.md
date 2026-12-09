# G-Spot for Windows

## Install

Download `GSPOT-<version>-windows.exe` from the
**[latest GitHub Release](https://github.com/Somnora/GSPOT/releases/latest)** and run it.
The cloud icon appears in the notification area (bottom-right near the clock, or in
the `^` overflow menu). Left-click or right-click it for the menu.

To start it at login, use **Preferences → Launch at Login** in the menu. That
registers the copy you are running, so put the `.exe` somewhere permanent first.

## Build from source

The build files live at the repo root and in `scripts/`, the same ones CI uses.
From the repo root in PowerShell:

```powershell
.\scripts\build_windows.ps1      # or .\scripts\build_windows.bat
# Output: dist\GSPOT-<version>-windows.exe
```

The scripts create `.venv`, install `requirements.txt` and PyInstaller, and build
`GSPOT-Windows.spec`. The version comes from `gspot/__init__.py`.

To run from source without building: `.\scripts\run_windows.bat`.
