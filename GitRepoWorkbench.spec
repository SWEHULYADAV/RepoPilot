# PyInstaller spec. Build with: python scripts/build_exe.py
#
# Notes:
# - pywebview (+ pythonnet/WinForms on Windows) is bundled explicitly so the
#   standalone EXE opens as the native app window it is meant to be, rather
#   than falling back to a browser.
# - console=False keeps the window clean, which also means stdout/stderr can be
#   None: everything in the app prints through backend.core.runtime.safe_print,
#   and uncaught errors go to `.grw/logs/grw.log` plus a message box.
# - UPX is off on purpose. It saves a few MB and costs far more than that:
#   packed Python executables are a standing false-positive trigger for
#   Windows Defender and SmartScreen, and an app users cannot launch is not
#   smaller, it is broken.
# - version_info.txt is generated from backend/version.py by the build script,
#   so the EXE's Properties dialog can never drift from the shipped version.
import os

from PyInstaller.utils.hooks import collect_submodules

version_file = "version_info.txt" if os.path.isfile("version_info.txt") else None

a = Analysis(
    ["app.py"],
    pathex=[],
    binaries=[],
    datas=[
        ("frontend", "frontend"),
        ("assets", "assets"),
    ],
    hiddenimports=[
        "webview",
        *collect_submodules("webview.platforms.winforms"),
        *collect_submodules("webview.platforms.edgechromium"),
        "clr",
        "clr_loader",
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    # Test and imaging stacks are developer tooling: `pillow` is only used by
    # the icon script and one test, `pytest` only by the suite.
    excludes=["pytest", "_pytest", "PIL", "numpy", "pandas", "matplotlib"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="GitRepoWorkbench",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    icon="assets/icon.ico",
    version=version_file,
)
