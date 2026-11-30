# PyInstaller spec for the portable build: one folder with "Swords of Justice Hunter.exe".
# Build it with packaging/build.ps1, which also adds ffmpeg, the launcher and the docs.
import pathlib

import cv2

ROOT = pathlib.Path(SPECPATH).parent  # noqa: F821 (defined by PyInstaller)
PKG = ROOT / "src" / "sojhunter"

a = Analysis(  # noqa: F821
    [str(PKG / "__main__.py")],
    pathex=[str(ROOT / "src")],
    datas=[(str(PKG / "ui"), "sojhunter/ui"), (str(PKG / "locales"), "sojhunter/locales")]
    # OpenCV's own licenses (its wheel includes LGPL FFmpeg libraries): PyInstaller leaves them out.
    + [(str(f), "cv2") for f in pathlib.Path(cv2.__file__).parent.glob("LICENSE*.txt")],
    excludes=["tkinter", "PIL", "pytest", "IPython", "matplotlib"],
)
pyz = PYZ(a.pure)  # noqa: F821
exe = EXE(  # noqa: F821
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="Swords of Justice Hunter",
    icon=str(PKG / "ui" / "icon.ico"),
    console=False,
    upx=False,
)
coll = COLLECT(exe, a.binaries, a.datas, name="SwordsOfJusticeHunter", upx=False)  # noqa: F821
