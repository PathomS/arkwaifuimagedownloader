"""Resumeable Arkwaifu chapter crawler and original-asset downloader."""

from __future__ import annotations

import argparse
import asyncio
import csv
import logging
import mimetypes
import re
import sqlite3
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote, urljoin, urlparse

import httpx
from PIL import Image
from playwright.async_api import Browser, Page, TimeoutError as PlaywrightTimeoutError, async_playwright

LOG = logging.getLogger("arkwaifu")
IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".tif", ".tiff", ".avif"}
RETRYABLE_STATUS = {408, 425, 500, 502, 503, 504}


class AccessRestrictedError(RuntimeError):
    """The host denied access or indicated that the client must slow down."""


class PermanentDownloadError(RuntimeError):
    """A non-retryable HTTP response or invalid downloaded payload."""


def safe_name(value: str, fallback: str = "unnamed") -> str:
    value = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", value).strip(" .")
    return (value[:160] or fallback)


def canonical_url(url: str) -> str:
    return url.split("#", 1)[0]


@dataclass
class Asset:
    detail_url: str
    subchapter_url: str
    asset_id: str
    title: str
    category: str
    thumbnail_url: str
    original_url: str = ""
    filename: str = ""
    file_size: int | None = None
    width: int | None = None
    height: int | None = None
    has_alpha: bool | None = None


class CrawlDB:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS chapters (
              url TEXT PRIMARY KEY, title TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'pending',
              updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, error_message TEXT NOT NULL DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS subchapters (
              url TEXT PRIMARY KEY, chapter_url TEXT NOT NULL, title TEXT NOT NULL DEFAULT '',
              status TEXT NOT NULL DEFAULT 'pending', updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
              error_message TEXT NOT NULL DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS assets (
              detail_url TEXT PRIMARY KEY, chapter_url TEXT NOT NULL, subchapter_url TEXT NOT NULL,
              asset_id TEXT NOT NULL DEFAULT '', title TEXT NOT NULL DEFAULT '', category TEXT NOT NULL DEFAULT '',
              thumbnail_url TEXT NOT NULL DEFAULT '', original_url TEXT NOT NULL DEFAULT '', filename TEXT NOT NULL DEFAULT '',
              file_size INTEGER, width INTEGER, height INTEGER, has_alpha INTEGER,
              status TEXT NOT NULL DEFAULT 'pending', error_message TEXT NOT NULL DEFAULT '',
              updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS asset_occurrences (
              detail_url TEXT NOT NULL, chapter_url TEXT NOT NULL, subchapter_url TEXT NOT NULL,
              PRIMARY KEY(detail_url, subchapter_url)
            );
        """)
        # Migrate earlier database rows. A fresh crawl adds any additional
        # subchapters in which the same detail URL occurs.
        self.db.execute("""INSERT OR IGNORE INTO asset_occurrences(detail_url,chapter_url,subchapter_url)
          SELECT detail_url,chapter_url,subchapter_url FROM assets""")
        self.db.commit()

    def chapter(self, url: str, title: str, status: str, error: str = "") -> None:
        self.db.execute("""INSERT INTO chapters(url,title,status,error_message,updated_at) VALUES(?,?,?,?,CURRENT_TIMESTAMP)
          ON CONFLICT(url) DO UPDATE SET title=excluded.title,status=excluded.status,error_message=excluded.error_message,updated_at=CURRENT_TIMESTAMP""", (url, title, status, error))
        self.db.commit()

    def subchapter(self, url: str, chapter_url: str, title: str, status: str = "pending", error: str = "") -> None:
        self.db.execute("""INSERT INTO subchapters(url,chapter_url,title,status,error_message,updated_at) VALUES(?,?,?,?,?,CURRENT_TIMESTAMP)
          ON CONFLICT(url) DO UPDATE SET chapter_url=excluded.chapter_url,title=excluded.title,status=excluded.status,error_message=excluded.error_message,updated_at=CURRENT_TIMESTAMP""", (url, chapter_url, title, status, error))
        self.db.commit()

    def asset(self, chapter_url: str, a: Asset, status: str = "pending", error: str = "") -> None:
        self.db.execute("""INSERT INTO assets(detail_url,chapter_url,subchapter_url,asset_id,title,category,thumbnail_url,original_url,filename,file_size,width,height,has_alpha,status,error_message,updated_at)
          VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,CURRENT_TIMESTAMP)
          ON CONFLICT(detail_url) DO UPDATE SET asset_id=excluded.asset_id,title=excluded.title,category=excluded.category,thumbnail_url=excluded.thumbnail_url,
          original_url=CASE WHEN excluded.original_url='' THEN assets.original_url ELSE excluded.original_url END,
          filename=CASE WHEN excluded.filename='' THEN assets.filename ELSE excluded.filename END,
          status=CASE WHEN assets.status='completed' AND excluded.status='pending' THEN assets.status ELSE excluded.status END,
          error_message=excluded.error_message,updated_at=CURRENT_TIMESTAMP""",
          (a.detail_url, chapter_url, a.subchapter_url, a.asset_id, a.title, a.category, a.thumbnail_url,
           a.original_url, a.filename, a.file_size, a.width, a.height, None if a.has_alpha is None else int(a.has_alpha), status, error))
        self.db.commit()
        self.db.execute("INSERT OR IGNORE INTO asset_occurrences(detail_url,chapter_url,subchapter_url) VALUES(?,?,?)",
                        (a.detail_url, chapter_url, a.subchapter_url))
        self.db.commit()

    def set_asset(self, detail_url: str, **fields: object) -> None:
        fields["updated_at"] = "CURRENT_TIMESTAMP"
        assignments = ",".join(f"{key}=?" for key in fields if key != "updated_at") + ",updated_at=CURRENT_TIMESTAMP"
        values = [fields[key] for key in fields if key != "updated_at"] + [detail_url]
        self.db.execute(f"UPDATE assets SET {assignments} WHERE detail_url=?", values)
        self.db.commit()

    def get_assets(self, statuses: tuple[str, ...] | None = None) -> list[sqlite3.Row]:
        if statuses:
            marks = ",".join("?" for _ in statuses)
            return list(self.db.execute(f"SELECT * FROM assets WHERE status IN ({marks}) ORDER BY subchapter_url,asset_id", statuses))
        return list(self.db.execute("SELECT * FROM assets ORDER BY subchapter_url,asset_id"))

    def get_chapters(self) -> list[sqlite3.Row]:
        return list(self.db.execute("SELECT * FROM chapters ORDER BY url"))

    def export_csv(self, path: Path) -> None:
        rows = self.get_assets()
        path.parent.mkdir(parents=True, exist_ok=True)
        fields = ["chapter_url", "subchapter_url", "asset_id", "title", "category", "detail_url", "thumbnail_url", "original_url", "filename", "file_size", "width", "height", "has_alpha", "status", "error_message"]
        with path.open("w", newline="", encoding="utf-8-sig") as f:
            writer = csv.DictWriter(f, fieldnames=fields)
            writer.writeheader()
            for row in rows:
                writer.writerow({key: row[key] for key in fields})

    def close(self) -> None:
        self.db.close()


async def wait_for_settle(page: Page, delay: float) -> None:
    await page.wait_for_load_state("domcontentloaded")
    if delay:
        await asyncio.sleep(delay)


async def load_page(page: Page, url: str, delay: float, retries: int = 3) -> None:
    for attempt in range(retries + 1):
        try:
            response = await page.goto(url, wait_until="domcontentloaded", timeout=60_000)
            if response and response.status in {403, 429}:
                raise AccessRestrictedError(f"HTTP {response.status} at {url}; stopping to respect site restrictions")
            if response and response.status in RETRYABLE_STATUS and attempt < retries:
                await asyncio.sleep(min(2 ** attempt, 30) + delay)
                continue
            if response and response.status >= 400:
                raise RuntimeError(f"HTTP {response.status} at {url}")
            await wait_for_settle(page, delay)
            return
        except AccessRestrictedError:
            raise
        except Exception:
            if attempt >= retries:
                raise
            await asyncio.sleep(min(2 ** attempt, 30) + delay)


async def scroll_lazy_content(page: Page, delay: float) -> None:
    """Scroll through lazy sections until height and relevant links stop changing."""
    old_signature: tuple[int, int] | None = None
    stable = 0
    for _ in range(30):
        signature = await page.evaluate("""() => [document.documentElement.scrollHeight,
          document.querySelectorAll('a[href*="/assets/"] img').length]""")
        await page.evaluate("window.scrollTo(0, document.documentElement.scrollHeight)")
        await asyncio.sleep(max(delay, 0.2))
        await page.evaluate("window.scrollBy(0, -Math.max(250, window.innerHeight / 3))")
        current = await page.evaluate("""() => [document.documentElement.scrollHeight,
          document.querySelectorAll('a[href*="/assets/"] img').length]""")
        if tuple(current) == old_signature or tuple(current) == tuple(signature):
            stable += 1
        else:
            stable = 0
        old_signature = tuple(current)
        if stable >= 2:
            break


async def discover_subchapters(page: Page, chapter_url: str, delay: float) -> tuple[str, list[tuple[str, str]]]:
    await load_page(page, chapter_url, delay)
    main_path = urlparse(chapter_url).path.rstrip("/")
    # The app first paints a localized shell, then hydrates chapter data client-side.
    await page.wait_for_function("""(prefix) => [...document.querySelectorAll('a[href]')].some(a => {
      const path = new URL(a.href).pathname;
      const suffix = path.startsWith(prefix + '/') ? path.slice(prefix.length + 1).replace(/\\/$/, '') : '';
      return suffix && !suffix.includes('/');
    })""", arg=main_path, timeout=30_000)
    chapter_title = await page.title()
    results: dict[str, str] = {}
    next_url: str | None = None
    visited_pages: set[str] = set()
    current = chapter_url
    while current and current not in visited_pages:
        visited_pages.add(current)
        if current != chapter_url:
            await load_page(page, current, delay)
        links = await page.locator("a[href]").evaluate_all("""(nodes) => nodes.map(a => ({
          href: a.href, text: a.innerText.trim(), path: new URL(a.href).pathname
        }))""")
        for item in links:
            suffix = item["path"].rstrip("/")[len(main_path):].strip("/") if item["path"].startswith(main_path + "/") else ""
            if suffix and "/" not in suffix and item["path"].startswith(main_path + "/"):
                results[canonical_url(item["href"])] = item["text"] or suffix
        next_link = await page.locator('a[rel="next"], a[aria-label*="Next" i], a[aria-label*="下一个"], a[aria-label*="下一页"]').first.get_attribute("href") if await page.locator('a[rel="next"], a[aria-label*="Next" i], a[aria-label*="下一个"], a[aria-label*="下一页"]').count() else None
        if not next_link:
            break
        next_url = urljoin(current, next_link)
        current = next_url if next_url != current else None
    return chapter_title, list(results.items())


async def discover_assets(page: Page, subchapter_url: str, delay: float) -> tuple[str, list[Asset]]:
    await load_page(page, subchapter_url, delay)
    await page.wait_for_function("document.querySelector('a[href*=\"/assets/\"] img') !== null", timeout=30_000)
    await expand_asset_sections(page)
    await scroll_lazy_content(page, delay)
    title = await page.title()
    cards = await page.locator('a[href*="/assets/"]').evaluate_all("""(nodes) => nodes.map(a => {
      const img = a.querySelector('img');
      return {href:a.href, thumb:img ? (img.currentSrc || img.src || img.getAttribute('src') || '') : '', alt:img?.alt || '', text:a.innerText.trim()};
    })""")
    assets: dict[str, Asset] = {}
    for card in cards:
        path = urlparse(card["href"]).path
        parts = [unquote(x) for x in path.split("/") if x]
        if "/assets/" not in path or not card["thumb"] or len(parts) < 4:
            continue
        category = parts[-2]
        asset_id = parts[-1]
        # Collection links point at category pages rather than an individual asset detail.
        if category in {"narrative", "presentation", "isolated"}:
            continue
        label = card["alt"] or card["text"] or asset_id
        label = re.sub(r"^[^ ]+\s+", "", label).strip() or asset_id
        url = canonical_url(card["href"])
        assets[url] = Asset(url, subchapter_url, asset_id, label, category, card["thumb"])
    return title, list(assets.values())


async def expand_asset_sections(page: Page) -> None:
    """Click category 'show all' controls so every image card enters the DOM."""
    all_labels = ("show all", "display all", "view all", "see all", "显示全部", "顯示全部", "すべて表示", "모두 보기")
    for _ in range(30):
        buttons = await page.locator("button").evaluate_all("""(nodes) => nodes.map((b, i) => ({
          index:i, text:b.innerText.trim().toLowerCase()
        }))""")
        target = next((b for b in buttons if any(label in b["text"] for label in all_labels)), None)
        if target is None:
            return
        before = await page.locator('a[href*="/assets/"] img').count()
        await page.locator("button").nth(target["index"]).click(timeout=8_000)
        try:
            await page.wait_for_function("""(count) => document.querySelectorAll('a[href*="/assets/"] img').length > count""",
                                         arg=before, timeout=5_000)
        except PlaywrightTimeoutError:
            # Some controls expand text-only or empty groups; keep processing any
            # other category controls still present on the page.
            await page.wait_for_timeout(250)


async def inspect_detail(page: Page, asset: Asset, delay: float) -> Asset:
    await load_page(page, asset.detail_url, delay)
    # These pages hydrate client-side. The initial HTML shell has a generic title
    # and no download controls, so wait for the actual detail-page control before
    # deciding that the original is unavailable.
    try:
        await page.locator("a[download][href]").first.wait_for(state="attached", timeout=15_000)
    except PlaywrightTimeoutError:
        # The caller records unresolved if the hydrated page still has no control.
        pass
    buttons = await page.locator("a[download][href]").evaluate_all("""(nodes) => nodes.map(a => ({href:a.href,text:a.innerText.trim(),download:a.getAttribute('download')}))""")
    # Require the site's explicit original-download control. Never derive a CDN URL.
    candidates = [item for item in buttons if item["href"].startswith("https://")]
    if len(candidates) != 1:
        raise ValueError(f"Expected one explicit original download link; found {len(candidates)}")
    original = candidates[0]["href"]
    filename = unquote(urlparse(original).path.rsplit("/", 1)[-1])
    asset.original_url = original
    asset.filename = safe_name(filename, safe_name(asset.asset_id) + ".bin")
    return asset


def validate_file(path: Path, content_type: str) -> tuple[int | None, int | None, bool | None]:
    if not path.exists() or path.stat().st_size == 0:
        raise PermanentDownloadError("Downloaded file is empty")
    mime = content_type.lower().split(";", 1)[0].strip()
    if mime in {"text/html", "application/xhtml+xml"} or mime.startswith("text/"):
        raise PermanentDownloadError(f"Server returned non-file content ({mime})")
    ext = path.suffix.lower()
    if ext in IMAGE_EXTENSIONS or mime.startswith("image/"):
        with Image.open(path) as image:
            image.verify()
        with Image.open(path) as image:
            has_alpha = "A" in image.getbands() or "transparency" in image.info
            return image.width, image.height, has_alpha
    head = path.read_bytes()[:16]
    valid_media = (
        head.startswith((b"RIFF", b"ID3", b"OggS", b"fLaC", b"\x1aE\xdf\xa3"))
        or head[4:8] == b"ftyp"
        or head.startswith(b"\xff\xfb")
        or head.startswith(b"\xff\xf3")
        or head.startswith(b"\xff\xf2")
    )
    if not valid_media:
        raise PermanentDownloadError(f"Downloaded content is not a recognized image/audio/video file ({mime or 'unknown MIME'})")
    return None, None, None


async def download_asset(client: httpx.AsyncClient, db: CrawlDB, row: sqlite3.Row, output: Path,
                         delay: float, retries: int, semaphore: asyncio.Semaphore) -> str:
    url = row["original_url"]
    if not url:
        db.set_asset(row["detail_url"], status="unresolved", error_message="No verified original URL")
        return "unresolved"
    filename = safe_name(row["filename"] or unquote(urlparse(url).path.rsplit("/", 1)[-1]))
    out = output / safe_name(row["chapter_url"].rstrip("/").rsplit("/", 1)[-1]) / safe_name(row["subchapter_url"].rstrip("/").rsplit("/", 1)[-1]) / filename
    out.parent.mkdir(parents=True, exist_ok=True)
    if out.exists():
        try:
            w, h, alpha = validate_file(out, mimetypes.guess_type(out.name)[0] or "")
            db.set_asset(row["detail_url"], status="completed", file_size=out.stat().st_size, width=w, height=h, has_alpha=None if alpha is None else int(alpha), error_message="")
            return "skipped"
        except Exception:
            out.unlink(missing_ok=True)
    part = out.with_name(out.name + ".part")
    db.set_asset(row["detail_url"], status="downloading", error_message="")
    async with semaphore:
        for attempt in range(retries + 1):
            try:
                offset = part.stat().st_size if part.exists() else 0
                headers = {"Range": f"bytes={offset}-"} if offset else {}
                async with client.stream("GET", url, headers=headers) as response:
                    if response.status_code in {403, 429}:
                        raise AccessRestrictedError(f"HTTP {response.status_code} from original file host; stopping to respect site restrictions")
                    if response.status_code in RETRYABLE_STATUS and attempt < retries:
                        await asyncio.sleep(min(2 ** attempt, 30) + delay)
                        continue
                    if response.status_code not in {200, 206}:
                        if response.status_code in {403, 429}:
                            raise AccessRestrictedError(f"HTTP {response.status_code} from original file host; stopping to respect site restrictions")
                        raise PermanentDownloadError(f"HTTP {response.status_code}")
                    if offset and response.status_code != 206:
                        offset = 0
                    mode = "ab" if offset and response.status_code == 206 else "wb"
                    with part.open(mode) as stream:
                        async for chunk in response.aiter_bytes():
                            stream.write(chunk)
                    content_type = response.headers.get("content-type", "")
                w, h, alpha = validate_file(part, content_type)
                part.replace(out)
                db.set_asset(row["detail_url"], status="completed", file_size=out.stat().st_size, width=w, height=h,
                             has_alpha=None if alpha is None else int(alpha), error_message="")
                await asyncio.sleep(delay)
                return "completed"
            except AccessRestrictedError as exc:
                db.set_asset(row["detail_url"], status="failed", error_message=str(exc))
                raise
            except Exception as exc:
                if isinstance(exc, httpx.TransportError) and attempt < retries:
                    await asyncio.sleep(min(2 ** attempt, 30) + delay)
                    continue
                if not isinstance(exc, httpx.TransportError):
                    part.unlink(missing_ok=True)
                db.set_asset(row["detail_url"], status="failed", error_message=str(exc)[:1000])
                LOG.exception("Download failed for %s", row["detail_url"])
                return "failed"
    return "failed"


def materialize_asset_occurrences(db: CrawlDB, output: Path) -> None:
    """Place one verified download into each subchapter where its card appears."""
    rows = db.db.execute("""SELECT a.*, o.subchapter_url AS occurrence_subchapter
      FROM assets a JOIN asset_occurrences o USING(detail_url)
      WHERE a.status='completed' ORDER BY a.detail_url,o.subchapter_url""").fetchall()
    for row in rows:
        chapter_id = safe_name(row["chapter_url"].rstrip("/").rsplit("/", 1)[-1])
        source = output / chapter_id / safe_name(row["subchapter_url"].rstrip("/").rsplit("/", 1)[-1]) / safe_name(row["filename"])
        target = output / chapter_id / safe_name(row["occurrence_subchapter"].rstrip("/").rsplit("/", 1)[-1]) / safe_name(row["filename"])
        if source.exists() and source.resolve() != target.resolve() and not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)


async def run(args: argparse.Namespace) -> None:
    output = Path(args.output).expanduser().resolve()
    output.mkdir(parents=True, exist_ok=True)
    log_path = output / "crawler.log"
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
                        handlers=[logging.FileHandler(log_path, encoding="utf-8"), logging.StreamHandler(sys.stdout)])
    db = CrawlDB(output / "crawl.sqlite3")
    browser: Browser | None = None
    try:
        async with async_playwright() as p:
            browser = await p.chromium.launch(headless=not args.headed)
            context = await browser.new_context(accept_downloads=True)
            page = await context.new_page()
            if args.url:
                chapter_urls = [canonical_url(args.url)]
                if not args.download_only:
                    for index, chapter_url in enumerate(chapter_urls, 1):
                        try:
                            title, subs = await discover_subchapters(page, chapter_url, args.request_delay)
                            db.chapter(chapter_url, title, "ready")
                            LOG.info("[Chapter %d/%d] %s: discovered %d subchapters", index, len(chapter_urls), title, len(subs))
                            for sub_i, (sub_url, sub_title) in enumerate(subs, 1):
                                LOG.info("[Sub-Chapter %d/%d] Inspecting %s", sub_i, len(subs), sub_title)
                                db.subchapter(sub_url, chapter_url, sub_title)
                                try:
                                    actual_title, found = await discover_assets(page, sub_url, args.request_delay)
                                    db.subchapter(sub_url, chapter_url, actual_title or sub_title, "ready")
                                    LOG.info("  Discovered %d image assets", len(found))
                                    if args.max_assets:
                                        found = found[:max(0, args.max_assets - len(db.get_assets()))]
                                    for asset in found:
                                        db.asset(chapter_url, asset)
                                except Exception as exc:
                                    if isinstance(exc, AccessRestrictedError):
                                        raise
                                    LOG.exception("Subchapter crawl failed: %s", sub_url)
                                    db.subchapter(sub_url, chapter_url, sub_title, "failed", str(exc))
                                if args.max_assets and len(db.get_assets()) >= args.max_assets:
                                    break
                        except Exception as exc:
                            if isinstance(exc, AccessRestrictedError):
                                raise
                            db.chapter(chapter_url, "", "failed", str(exc))
                            LOG.exception("Chapter crawl failed: %s", chapter_url)
            elif args.resume:
                chapter_urls = [row["url"] for row in db.get_chapters()]
                for chapter_url in chapter_urls:
                    title, subs = await discover_subchapters(page, chapter_url, args.request_delay)
                    db.chapter(chapter_url, title, "ready")
                    for sub_url, sub_title in subs:
                        db.subchapter(sub_url, chapter_url, sub_title)
                        try:
                            sub_title, found = await discover_assets(page, sub_url, args.request_delay)
                            db.subchapter(sub_url, chapter_url, sub_title, "ready")
                            if args.max_assets:
                                found = found[:max(0, args.max_assets - len(db.get_assets()))]
                            for asset in found:
                                db.asset(chapter_url, asset)
                        except Exception as exc:
                            if isinstance(exc, AccessRestrictedError):
                                raise
                            db.subchapter(sub_url, chapter_url, sub_title, "failed", str(exc))
            if not args.crawl_only:
                # A process interrupted during browser inspection or transfer may
                # leave these work-in-progress states behind. Treat them as resumable.
                pending_status = ("failed", "unresolved", "crawling", "downloading") if args.retry_failed else ("pending", "ready", "failed", "unresolved", "crawling", "downloading")
                rows = db.get_assets(pending_status)
                # Resolve explicit original URLs from each detail page before downloading.
                ready_for_download: list[str] = []
                for idx, row in enumerate(rows, 1):
                    if row["status"] == "completed":
                        continue
                    if not row["original_url"]:
                        db.set_asset(row["detail_url"], status="crawling", error_message="")
                        try:
                            asset = Asset(row["detail_url"], row["subchapter_url"], row["asset_id"], row["title"], row["category"], row["thumbnail_url"])
                            await inspect_detail(page, asset, args.request_delay)
                            db.set_asset(row["detail_url"], original_url=asset.original_url, filename=asset.filename, status="ready", error_message="")
                        except Exception as exc:
                            if isinstance(exc, AccessRestrictedError):
                                raise
                            db.set_asset(row["detail_url"], status="unresolved", error_message=str(exc)[:1000])
                            LOG.warning("[Asset %d/%d] unresolved %s: %s", idx, len(rows), row["asset_id"], exc)
                            continue
                    ready_for_download.append(row["detail_url"])
                latest = {r["detail_url"]: r for r in db.get_assets()}
                for idx, url in enumerate(ready_for_download, 1):
                    LOG.info("[Asset %d/%d] Downloading %s", idx, len(ready_for_download), latest[url]["filename"])
                await asyncio.gather(*(
                    download_asset(client, db, latest[url], output, args.request_delay, args.retry_count, semaphore)
                    for url in ready_for_download
                ))
                materialize_asset_occurrences(db, output)
                # Export remains useful even if there were no pending files.
        db.export_csv(output / "assets.csv")
        rows = db.get_assets()
        counts = {status: sum(1 for row in rows if row["status"] == status) for status in ("completed", "failed", "unresolved")}
        LOG.info("Summary: chapters=%d subchapters=%d assets=%d downloaded=%d failed=%d unresolved=%d", len(db.get_chapters()), db.db.execute("SELECT COUNT(*) FROM subchapters").fetchone()[0], len(rows), counts["completed"], counts["failed"], counts["unresolved"])
        LOG.info("CSV: %s", output / "assets.csv")
    finally:
        try:
            if browser:
                await browser.close()
            db.export_csv(output / "assets.csv")
        finally:
            db.close()


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Crawl an Arkwaifu chapter and download verified original assets.")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--url", help="Chapter URL to crawl and download")
    modes.add_argument("--resume", action="store_true", help="Resume crawling known chapter URLs and pending assets")
    modes.add_argument("--download-only", action="store_true", help="Download assets already recorded in SQLite")
    modes.add_argument("--retry-failed", action="store_true", help="Retry failed and unresolved assets")
    parser.add_argument("--crawl-only", action="store_true", help="Discover metadata without resolving/downloading originals")
    parser.add_argument("--output", default="./Arknights_Archive", help="Output directory (default: ./Arknights_Archive)")
    parser.add_argument("--max-concurrency", type=int, default=2, help="Maximum simultaneous downloads (default: 2)")
    parser.add_argument("--request-delay", type=float, default=1.0, help="Delay between page/file requests in seconds (default: 1.0)")
    parser.add_argument("--retry-count", type=int, default=3, help="Retries for temporary errors (default: 3)")
    parser.add_argument("--headed", action="store_true", help="Show Chromium while crawling")
    parser.add_argument("--max-assets", type=int, default=0, help="Optional asset limit for a small sample run")
    args = parser.parse_args()
    if not (args.url or args.resume or args.download_only or args.retry_failed):
        parser.error("Provide --url, --resume, --download-only, or --retry-failed")
    if args.max_concurrency < 1 or args.retry_count < 0 or args.request_delay < 0:
        parser.error("Concurrency must be >=1; retry count and delay must be >=0")
    args.max_assets = max(0, args.max_assets)
    return args


async def execute(args: argparse.Namespace) -> None:
    """Run a configured crawl; shared by the CLI and desktop front end."""
    global semaphore, client
    semaphore = asyncio.Semaphore(args.max_concurrency)
    timeout = httpx.Timeout(90.0, connect=30.0)
    limits = httpx.Limits(max_connections=args.max_concurrency, max_keepalive_connections=args.max_concurrency)
    async with httpx.AsyncClient(timeout=timeout, limits=limits, follow_redirects=True,
                                 headers={"User-Agent": "ArkwaifuArchiveCrawler/1.0 (polite public asset archiver)"}) as http_client:
        client = http_client
        try:
            await run(args)
        except AccessRestrictedError as exc:
            LOG.error("Stopped: %s", exc)


async def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    args = parse_args()
    await execute(args)


if __name__ == "__main__":
    asyncio.run(main())
