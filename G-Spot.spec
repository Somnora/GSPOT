# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for the macOS G-Spot.app bundle."""

import os
import re

block_cipher = None


def _read_version():
    """gspot.__version__, read from source so the spec never needs updating."""
    with open(os.path.join(SPECPATH, 'gspot', '__init__.py'), encoding='utf-8') as f:
        match = re.search(r'^__version__\s*=\s*[\'"]([^\'"]+)[\'"]', f.read(), re.M)
    if not match:
        raise SystemExit('Could not read __version__ from gspot/__init__.py')
    return match.group(1)


VERSION = _read_version()

a = Analysis(
    ['main.py'],
    pathex=[],
    binaries=[],
    # Nothing to bundle: the gspot package is collected as code by the
    # analysis, and the tray icons are drawn at runtime with Pillow.
    datas=[],
    hiddenimports=[
        'pystray',
        'pystray._darwin',
        'PyObjCTools.AppHelper',  # main-thread UI dispatch (gspot.app._call_on_main_thread)
        'PIL',
        'PIL.Image',
        'PIL.ImageDraw',
        'PIL.ImageChops',
        'plyer',
        'plyer.platforms.macosx.notification',
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='G-Spot',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon='assets/icon.icns',
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name='G-Spot',
)

app = BUNDLE(
    coll,
    name='G-Spot.app',
    icon='assets/icon.icns',
    bundle_identifier='com.somnora.gspot',
    info_plist={
        'CFBundleName': 'G-Spot',
        'CFBundleDisplayName': 'G-Spot',
        'CFBundleIdentifier': 'com.somnora.gspot',
        'CFBundleVersion': VERSION,
        'CFBundleShortVersionString': VERSION,
        'LSUIElement': True,
        'NSHighResolutionCapable': True,
        # Explicit opt-outs, so neither automatic termination (which targets
        # apps with no windows, i.e. every menu bar app) nor sudden
        # termination can end the tray, and App Nap can't stall its poller.
        # AppKit still logs "_kLSApplicationWouldBeTerminatedByTALKey=1" for
        # any windowless app; that only records "no windows open" and stays
        # 1 even with automatic termination unsupported.
        'NSSupportsAutomaticTermination': False,
        'NSSupportsSuddenTermination': False,
        'NSAppSleepDisabled': True,
        'NSHumanReadableCopyright': 'Copyright © 2026 Somnora. MIT License.',
        # Shown in the Automation permission prompt. G-Spot scripts Terminal
        # (or iTerm) to run the gcloud sign-in, and System Events to show
        # re-authentication alerts.
        'NSAppleEventsUsageDescription': (
            'G-Spot opens Terminal or iTerm to run the gcloud sign-in for you, '
            'and uses System Events to show re-authentication alerts.'
        ),
    },
)
