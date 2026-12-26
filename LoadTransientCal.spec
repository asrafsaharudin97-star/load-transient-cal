# -*- mode: python ; coding: utf-8 -*-


a = Analysis(
    ['C:/Users/DKPC86/Documents/Automation/load-transient-cal/main.py'],
    pathex=[],
    binaries=[],
    datas=[('C:/Users/DKPC86/Documents/Automation/load-transient-cal/asset', 'asset')],
    hiddenimports=['matplotlib.backends.backend_tkagg', 'openpyxl', 'pyvisa', '_build_meta'],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='LoadTransientCal',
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
    version='C:/Users/DKPC86/Documents/Automation/load-transient-cal/build/file_version_info.txt',
    icon=['C:/Users/DKPC86/Documents/Automation/load-transient-cal/asset/transient.ico'],
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name='LoadTransientCal',
)
