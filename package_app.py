"""Zip the PyInstaller onedir output for portable distribution."""

from __future__ import annotations

import zipfile
from pathlib import Path


def main() -> int:
    dist = Path(__file__).resolve().parent / "dist"
    app = dist / "ArkwaifuDownloader"
    if not (app / "ArkwaifuDownloader.exe").is_file():
        raise SystemExit(f"PyInstaller output not found: {app / 'ArkwaifuDownloader.exe'}")
    archive = dist / "ArkwaifuDownloader-portable.zip"
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=1) as output:
        for file in app.rglob("*"):
            if file.is_file():
                output.write(file, Path(app.name) / file.relative_to(app))
    print(f"Created {archive} ({archive.stat().st_size / (1024 * 1024):.1f} MiB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
