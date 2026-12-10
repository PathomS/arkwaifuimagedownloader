# PyInstaller onedir build. It bundles Playwright and the matching Chromium
# headless shell so target users need no Python, pip, or browser installation.
import json
import os
from pathlib import Path

from PyInstaller.utils.hooks import collect_all

project = Path(SPECPATH)
import playwright

browser_registry = Path(playwright.__file__).parent / "driver" / "package" / "browsers.json"
registry = json.loads(browser_registry.read_text(encoding="utf-8"))
browser_record = next(item for item in registry["browsers"] if item["name"] == "chromium-headless-shell")
browser_folder = f"chromium_headless_shell-{browser_record['revision']}"
browser_root = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local")) / "ms-playwright"
browser_source = browser_root / browser_folder
if not browser_source.is_dir():
    raise SystemExit(f"Playwright Chromium headless shell is missing: {browser_source}\nRun: python -m playwright install chromium")

playwright_datas, playwright_binaries, playwright_hiddenimports = collect_all("playwright")
datas = playwright_datas + [(str(browser_source), f"ms-playwright/{browser_folder}")]

a = Analysis(
    [str(project / "app.py")],
    pathex=[str(project)],
    binaries=playwright_binaries,
    datas=datas,
    hiddenimports=playwright_hiddenimports,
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
    name="ArkwaifuDownloader",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="ArkwaifuDownloader",
)
