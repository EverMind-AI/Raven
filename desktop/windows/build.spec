# -*- mode: python ; coding: utf-8 -*-
# PyInstaller spec for Raven Desktop: one windowed executable, the icon beside
# it as data (pywebview reads an .ico file at runtime; the exe's own icon comes
# from the console=False build below).
a = Analysis(
    ['raven_desktop.py'],
    pathex=[],
    binaries=[],
    datas=[('raven.ico', '.')],
    hiddenimports=['webview.platforms.edgechromium', 'webview.platforms.winforms'],
    hookspath=[],
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    name='Raven',
    console=False,
    icon='raven.ico',
    upx=False,
)
