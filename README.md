# Arkwaifu chapter downloader

The crawler follows a chapter's rendered story links, expands the subchapter image categories, finds all image cards, opens each image detail page, and downloads only the explicit original file exposed by the site's `download` link. It never constructs a CDN URL from a thumbnail. Shared detail URLs are fetched once and placed in every subchapter folder where they appear. If the original control cannot be identified, it records the item as unresolved.

## Windows desktop app

The app uses a dark Qt interface with a URL field, folder picker, request-rate settings, live progress, and buttons for full run, crawl-only, resume, download-only, and retrying failures. To share it, copy the entire `ArkwaifuDownloader` folder from `dist` or send the portable ZIP. The recipient runs `ArkwaifuDownloader.exe`; the folder includes its Python runtime, Qt libraries, crawler dependencies, and Chromium headless shell, so no separate Python, Playwright, Qt, or browser installation is needed.

Build the portable Windows bundle on Windows with Python 3.11 or newer:

```powershell
python -m pip install -r requirements-build.txt
python -m playwright install chromium
python -m PyInstaller --noconfirm --clean .\ArkwaifuDownloader.spec
python .\package_app.py
```

The build uses the matching Playwright Chromium headless shell to keep the bundle smaller. The optional `--self-test` argument checks the folder picker wiring, Qt UI, and bundled browser.

The app stores its SQLite database, CSV report, log, and chapter folders under the selected output folder.

The inspected page structure and verified original-file samples are documented in [TECHNICAL_REPORT.md](TECHNICAL_REPORT.md).

## Install

Requires Python 3.11 or newer.

```powershell
python -m pip install -r requirements.txt
python -m playwright install chromium
```

## Usage

```powershell
# Crawl a chapter, download originals, and save state under ./Arknights_Archive
python main.py --url "https://arkwaifu.cc/EN/scores/mainline/setid_mainline_3_3"

# Start with a small sample (three assets) before a full run
python main.py --url "https://arkwaifu.cc/EN/scores/mainline/setid_mainline_3_3" --max-assets 3 --output .\sample

# Crawl and collect metadata only
python main.py --url "CHAPTER_URL" --crawl-only

# Continue a previous crawl
python main.py --resume

# Download assets already discovered into the database
python main.py --download-only

# Retry failed downloads and unresolved detail pages
python main.py --retry-failed

# Configure rate/concurrency or show the browser
python main.py --url "CHAPTER_URL" --request-delay 1.5 --max-concurrency 2 --headed
```

`--max-assets` is intended for small live trials. `--output` determines the database, log, CSV report, and folder root. The SQLite database is `crawl.sqlite3`; the report is `assets.csv`; logs go to `crawler.log`. Downloaded files are organized as `<chapter-id>/<subchapter-id>/<original-filename>`.

The crawler uses the page's explicit download control and follows HTTP redirects. Image downloads are validated with Pillow; recognized audio/video files are checked against common media signatures. Partial transfers use HTTP Range when the server supports it. Non-image audio links without an image card are outside the current image-card crawl scope.

If the site or CDN returns HTTP 403 or 429, the program stops and reports the restriction. It does not retry those responses or attempt to bypass access controls.
