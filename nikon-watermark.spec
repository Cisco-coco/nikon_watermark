# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller 6 onedir specification for the Windows desktop build."""
import os
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_submodules


BASE = Path(SPECPATH).resolve()
EXIFTOOL_ROOT = BASE / 'exiftool'
EXIFTOOL_EXE = EXIFTOOL_ROOT / 'exiftool.exe'
EXIFTOOL_FILES = EXIFTOOL_ROOT / 'exiftool_files'

if not EXIFTOOL_EXE.is_file() or not EXIFTOOL_FILES.is_dir():
    raise SystemExit(
        'ExifTool runtime is incomplete. Run tools\\fetch_exiftool.ps1 before building.'
    )

datas = [
    (str(BASE / 'fonts'), 'fonts'),
    (str(BASE / 'logos'), 'logos'),
    (str(BASE / 'templates'), 'templates'),
    (str(BASE / 'static'), 'static'),
    (str(EXIFTOOL_ROOT), 'exiftool'),
]
datas += collect_data_files('webview')

hiddenimports = sorted(set(
    collect_submodules('uvicorn')
    + collect_submodules('webview')
    + [
        'fastapi',
        'jinja2',
        'PIL.Image',
        'PIL.ImageDraw',
        'PIL.ImageFilter',
        'PIL.ImageFont',
        'PIL.ImageOps',
        'webview.platforms.edgechromium',
        'webview.platforms.winforms',
        'clr',
    ]
))

a = Analysis(
    [str(BASE / 'app.py')],
    pathex=[str(BASE)],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        'numpy',
        'uvloop',
        'httptools',
        'watchfiles',
        'websockets',
        'PyQt5',
        'PyQt6',
        'PySide2',
        'PySide6',
        'cefpython3',
        'gi',
        'objc',
    ],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='NikonWatermark',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=os.environ.get('NIKON_WATERMARK_CONSOLE') == '1',
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    icon=str(BASE / 'logos' / 'nikon.png'),
    version=str(BASE / 'version_info.txt'),
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name='NikonWatermark',
)
