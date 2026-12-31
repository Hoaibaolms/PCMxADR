# -*- mode: python ; coding: utf-8 -*-

import os
from pathlib import Path

payload = os.environ.get("PCMIOS_SETUP_PAYLOAD")
if not payload or not Path(payload).is_file():
    raise SystemExit("Run python build/build_customer.py to compile and package PCM BS5.")

a = Analysis(
    ['../installer/setup_wizard.py'],
    pathex=[],
    binaries=[],
    datas=[(payload, '.'), ('../assets/keymapIOS.ico', '.'), ('../assets/keymapIOS_logo.png', '.')],
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=['scipy', 'numpy', 'capstone', 'lxml', 'PIL', 'tkinter'],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name='PCM_BS5_Setup',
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
    icon=['../assets/keymapIOS.ico'],
)
