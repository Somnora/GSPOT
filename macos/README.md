# G-Spot for macOS

Standalone Google Cloud SDK status monitor & menu bar app for macOS (Apple Silicon).

## Quick Start (Precompiled .dmg)

1. Download the `.dmg` from the **[latest GitHub Release](https://github.com/Somnora/GSPOT/releases/latest)** (v1.0.1 or newer). The `.dmg` in this directory is the old 1.0.0 build, which crashes on launch on macOS 27.
2. Open it and drag **G-Spot.app** into your `/Applications` folder.
3. Launch **G-Spot** from Launchpad or Spotlight.
4. Look for the Cloud icon in your top macOS menu bar.

---

## Building from Source

### Prerequisites
- Python 3.9+
- [Google Cloud SDK (`gcloud`)](https://cloud.google.com/sdk/docs/install)

### Setup & Build Commands
```bash
# 1. Create and activate virtual environment
python3 -m venv .venv
source .venv/bin/activate

# 2. Install dependencies & PyInstaller
pip install -r requirements.txt
pip install pyinstaller

# 3. Generate icon & compile .app / .dmg (run from the repo root, same as CI)
python scripts/generate_icns.py
pyinstaller G-Spot.spec --noconfirm --clean
bash scripts/build_dmg.sh
# Output is saved to dist/G-Spot-1.0.1.dmg
```

---

## macOS-Specific Features
- **Native Menu Bar App:** Integrated with macOS `NSStatusBar` via `pystray`.
- **Native AppleScript Notifications:** Sends standard macOS system banners.
- **Terminal.app Spawner:** Spawns `Terminal.app` to execute interactive re-authentication.
