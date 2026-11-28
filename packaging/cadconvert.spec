# -*- mode: python ; coding: utf-8 -*-
# PyInstaller spec for CAD Convert. Run through packaging/build.ps1, which
# writes build/version_info.txt first. Onedir, not onefile: faster start and
# fewer antivirus false positives.
#
# Two executables share one bundle:
#   HunneyBedjursCADConvert.exe  windowed; opens the CAD Convert window
#   cadconvert-cli.exe           console; command line and --diagnose
from pathlib import Path

ROOT = Path(SPECPATH).parent
ICON = str(ROOT / "packaging" / "cadconvert.ico")
VERSION = str(ROOT / "build" / "version_info.txt")

a = Analysis(
    [str(ROOT / "packaging" / "entry.py")],
    pathex=[str(ROOT)],
    binaries=[],
    # index.html and the logo PNGs; read through cadconvert.paths.static_dir()
    datas=[(str(ROOT / "cadconvert" / "ui" / "static"), "cadconvert/ui/static")],
    # imported inside functions, so listed explicitly as well
    hiddenimports=[
        "cadconvert.ui.server", "cadconvert.ui.desktop", "cadconvert.ui.demo",
        "cadconvert.sw_session", "cadconvert.sw_constants",
        "win32com.client.dynamic", "pythoncom", "pywintypes", "winreg",
    ],
    hookspath=[],
    runtime_hooks=[],
    excludes=["tkinter"],
    noarchive=False,
)
pyz = PYZ(a.pure)

common = dict(exclude_binaries=True, debug=False, bootloader_ignore_signals=False,
              strip=False, upx=False, icon=ICON, version=VERSION)

gui = EXE(pyz, a.scripts, [], name="HunneyBedjursCADConvert", console=False, **common)
cli = EXE(pyz, a.scripts, [], name="cadconvert-cli", console=True, **common)

coll = COLLECT(gui, cli, a.binaries, a.datas, strip=False, upx=False,
               name="HunneyBedjursCADConvert")
