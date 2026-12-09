# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for the standalone Windows executable, GSPOT-<version>-windows.exe."""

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
        'pystray._win32',
        'PIL',
        'PIL.Image',
        'PIL.ImageDraw',
        'PIL.ImageChops',
        'PIL.IcoImagePlugin',
        'plyer',
        'plyer.platforms.win.notification',
        'tkinter',
        'tkinter.ttk',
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
    a.binaries,
    a.zipfiles,
    a.datas,
    [],
    name=f'GSPOT-{VERSION}-windows',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=os.path.join('assets', 'icon.ico'),
)
