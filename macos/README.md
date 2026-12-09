# G-Spot for macOS

## Install

Download `G-Spot-<version>.dmg` from the
**[latest GitHub Release](https://github.com/Somnora/GSPOT/releases/latest)**, open it,
drag **G-Spot.app** into Applications, and launch it from there. The cloud icon
appears in the menu bar. (Version 1.0.0 crashes on launch on macOS 27; use 1.0.1 or
newer.)

To start it at login, use **Preferences → Launch at Login** in the menu. Move the
app to Applications first: a copy running from the disk image can't be registered.

## Build from source

The build files live at the repo root and in `scripts/`, the same ones CI uses.
Run from the repo root:

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt pyinstaller
python scripts/generate_icns.py           # assets/icon.icns
pyinstaller G-Spot.spec --noconfirm --clean
bash scripts/build_dmg.sh                 # dist/G-Spot-<version>.dmg
```

The version comes from `gspot/__init__.py`; nothing else needs editing for a release.
