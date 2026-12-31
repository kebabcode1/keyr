# -*- mode: python ; coding: utf-8 -*-

import re
from pathlib import Path

from PyInstaller.utils.win32.versioninfo import (
    FixedFileInfo, StringFileInfo, StringStruct, StringTable, VarFileInfo, VarStruct, VSVersionInfo,
)

# Shown under Properties > Details. Files without these details look suspicious to antivirus tools.
version = re.search(r'__version__ = "(.+)"', Path('keyr/__init__.py').read_text('utf-8')).group(1)
numbers = tuple(int(part) for part in version.split('.')) + (0,)
version_info = VSVersionInfo(
    ffi=FixedFileInfo(filevers=numbers, prodvers=numbers),
    kids=[
        StringFileInfo([StringTable('040904B0', [
            StringStruct('CompanyName', 'kebabcode1'),
            StringStruct('FileDescription', 'Keyr autotyper'),
            StringStruct('FileVersion', version),
            StringStruct('InternalName', 'Keyr'),
            StringStruct('LegalCopyright', 'Copyright (c) 2026 kebabcode1. MIT License.'),
            StringStruct('OriginalFilename', 'Keyr.exe'),
            StringStruct('ProductName', 'Keyr'),
            StringStruct('ProductVersion', version),
            StringStruct('Comments', 'https://github.com/kebabcode1/keyr'),
        ])]),
        VarFileInfo([VarStruct('Translation', [0x0409, 1200])]),
    ],
)


a = Analysis(
    ['main.py'],
    pathex=[],
    binaries=[],
    datas=[('keyr/ui', 'keyr/ui')],
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=['textual'],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,  # a folder, which Keyr.iss packs into the installer
    name='Keyr',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,  # packed files are a common cause of false virus alerts
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon='keyr/ui/keyr.ico',
    version=version_info,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name='Keyr',
)
