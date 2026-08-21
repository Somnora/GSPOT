# G-Spot for macOS

Standalone Google Cloud SDK status monitor & menu bar app for macOS (Apple Silicon & Intel).

## Quick Start (Precompiled .dmg)

1. Download the latest `G-Spot.dmg` from the GitHub Releases page.
2. Open the `.dmg` and drag **G-Spot.app** into your `/Applications` folder.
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

# 3. Generate icon & compile .app / .dmg
python macos/generate_icns.py
pyinstaller macos/G-Spot.spec --noconfirm --clean
bash macos/build_dmg.sh
# Output is saved to dist/G-Spot-1.0.0.dmg
```

---

## macOS-Specific Features
- **Native Menu Bar App:** Integrated with macOS `NSStatusBar` via `rumps`/`pystray`.
- **Native AppleScript Notifications:** Sends standard macOS system banners.
- **Terminal.app Spawner:** Spawns `Terminal.app` to execute interactive re-authentication.
