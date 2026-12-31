#!/usr/bin/env python3
"""Generate static GitHub Pages emoji-icon pages from Emojipedia (with skip-if-missing)."""

from __future__ import annotations

import argparse
import fcntl
import html
import json
import logging
import re
import sys
import threading
import time
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

BASE_URL = "https://emojipedia.org"
USER_AGENT = "Mozilla/5.0 (X11; Linux x86_64; rv:132.0) Gecko/20100101 Firefox/132.0"

# Vendors are discovered dynamically from each Emojipedia page's source folders.
DESIGNS: list[tuple[str, tuple[str, ...]]] = []


@dataclass(frozen=True)
class EmojiEntry:
    slug: str
    category: str
    char: str
    name: str
    url: str


def slugify(text: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", text.strip().lower()).strip("-")
    return s or "uncategorized"


def fetch_soup(session: requests.Session, url: str, delay: float) -> BeautifulSoup | None:
    time.sleep(delay)
    resp = session.get(url, timeout=25)
    if resp.status_code == 404:
        return None
    resp.raise_for_status()
    return BeautifulSoup(resp.text, "html.parser")


def discover_emoji_entries(session: requests.Session, delay: float) -> list[EmojiEntry]:
    """Discover emoji URLs from Emojipedia's English sitemap."""
    time.sleep(delay)
    sitemap_url = "https://api-v2.emojipedia.org/emojipedia-content-discovery/sitemap/en/emoji"
    try:
        resp = session.get(sitemap_url, timeout=25)
        resp.raise_for_status()
    except requests.RequestException:
        return []

    entries: dict[str, EmojiEntry] = {}
    for match in re.findall(r"<loc[^>]*>(.*?)</loc>", resp.text, flags=re.DOTALL | re.IGNORECASE):
        loc = html.unescape(match.strip())
        parsed = urlparse(loc)
        slug = parsed.path.strip("/")
        if not slug or slug in {"emoji", "emoji-mashup", "emoji-playground"}:
            continue
        name = slug.replace("-", " ").title()
        entries.setdefault(
            slug,
            EmojiEntry(slug=slug, category="emoji", char="", name=name, url=urljoin(BASE_URL, f"/{slug}/")),
        )
    return list(entries.values())


def match_vendor_slug(alt_or_label: str, src: str) -> str | None:
    """Normalize the exact Emojipedia source-folder name as the vendor slug."""
    candidate = src.strip().lower() or alt_or_label.strip().lower()
    candidate = re.sub(r"[^a-z0-9]+", "-", candidate).strip("-")
    return candidate or None


def extract_vendor_images(soup: BeautifulSoup, page_url: str) -> dict[str, str]:
    """Extract the latest source-image URL for each requested vendor."""
    found: dict[str, str] = {}
    latest_versions: dict[str, int] = {}

    # Emojipedia embeds vendor image metadata in its Next.js HTML as source paths.
    raw = soup.decode()
    raw = html.unescape(raw).replace("\\/", "/")
    sources = re.findall(r"source/([A-Za-z0-9_-]+)/([0-9]+)/([^\"\\\\,\s]+)", raw)

    for vendor_path, version, filename in sources:
        design_slug = match_vendor_slug(vendor_path, vendor_path)
        if not design_slug:
            continue
        version = int(version)
        # Keep the highest version number for each vendor.
        if design_slug in latest_versions and version <= latest_versions[design_slug]:
            continue
        latest_versions[design_slug] = version
        # Reconstruct the complete source path captured as vendor/version/filename.
        match = re.search(
            rf"source/{re.escape(vendor_path)}/([0-9]+)/{re.escape(filename)}",
            raw,
        )
        if not match:
            continue
        source_path = f"source/{vendor_path}/{match.group(1)}/{filename}"
        found[design_slug] = urljoin("https://em-content.zobj.net/", source_path)

    return found


def write_page(
    out_dir: Path,
    design_slug: str,
    entry: EmojiEntry,
    asset_bytes: bytes,
    ext: str,
    version: str,
) -> None:
    target = out_dir / design_slug / entry.category / entry.slug
    target.mkdir(parents=True, exist_ok=True)
    for stale_icon in target.glob("icon.*"):
        if stale_icon.name != f"icon{ext}":
            stale_icon.unlink()

    icon_name = f"icon{ext}"
    (target / icon_name).write_bytes(asset_bytes)

    title = html.escape(f"{entry.char} {entry.name} — {design_slug}")
    page_html = f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <title>{title}</title>
  <link rel="icon" href="./{icon_name}">
  <link rel="shortcut icon" href="./{icon_name}">
</head>
<body>
  <img src="./{icon_name}" alt="{html.escape(entry.name)}" width="128" height="128">
  <p>{html.escape(entry.name)} ({design_slug})</p>
  <p>Source version: {html.escape(version)}</p>
  <a href="https://linktr.ee/equmaq">Shameless self promotion</a>
  <a href="https://buymeacoffee.com/equmaq">Gimme a coffee</a>
  <a href="../../../../index.html">Back to gallery</a>
</body>
</html>
"""
    (target / "index.html").write_text(page_html, encoding="utf-8")
    (target / "metadata.json").write_text(
        json.dumps(
            {
                "name": entry.name,
                "slug": entry.slug,
                "char": entry.char,
                "category": entry.category,
                "design": design_slug,
                "source_version": version,
                "icon": icon_name,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )


def setup_logging(log_file: Path | None) -> logging.Logger:
    logger = logging.getLogger("emoji-scraper")
    logger.setLevel(logging.INFO)
    logger.handlers.clear()

    formatter = logging.Formatter("%(asctime)s %(levelname)s %(message)s")
    console = logging.StreamHandler(sys.stdout)
    console.setFormatter(formatter)
    logger.addHandler(console)

    if log_file:
        log_file.parent.mkdir(parents=True, exist_ok=True)
        file_handler = logging.FileHandler(log_file, encoding="utf-8")
        file_handler.setFormatter(formatter)
        logger.addHandler(file_handler)

    return logger


def write_manifest(out_dir: Path, entries: list[dict[str, str]]) -> None:
    """Write the gallery manifest without generating HTML."""
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "manifest.json").write_text(
        json.dumps(entries, ensure_ascii=False, separators=(",", ":")),
        encoding="utf-8",
    )


def fetch_entry(entry: EmojiEntry, delay: float) -> tuple[EmojiEntry, dict[str, str], Exception | None]:
    time.sleep(delay)
    session = get_worker_session()
    try:
        resp = session.get(entry.url, timeout=25)
        if resp.status_code == 404:
            return entry, {}, None
        resp.raise_for_status()
        soup = BeautifulSoup(resp.text, "html.parser")
        return entry, extract_vendor_images(soup, entry.url), None
    except requests.RequestException as exc:
        return entry, {}, exc


def download_asset(
    entry: EmojiEntry,
    design_slug: str,
    img_url: str,
    out_dir: Path,
    delay: float,
) -> dict[str, str] | Exception:
    target = out_dir / design_slug / entry.category / entry.slug
    version = source_version(img_url)
    existing = next(iter(target.glob("icon.*")), None) if target.exists() else None

    if existing:
        metadata_path = target / "metadata.json"
        saved_version = None
        if metadata_path.exists():
            try:
                saved_version = json.loads(metadata_path.read_text(encoding="utf-8")).get("source_version")
            except (json.JSONDecodeError, OSError):
                saved_version = None

        if saved_version == version:
            page_url = f"./{design_slug}/{entry.category}/{entry.slug}/"
            return {
                "name": entry.name,
                "slug": entry.slug,
                "design": design_slug,
                "category": entry.category,
                "source_version": version,
                "url": page_url,
                "icon": f"{page_url}{existing.name}",
            }

    time.sleep(delay)
    session = get_worker_session()
    try:
        img_resp = session.get(img_url, timeout=20)
        img_resp.raise_for_status()
    except requests.RequestException as exc:
        return exc

    content_type = img_resp.headers.get("Content-Type", "").lower()
    if "svg" in content_type or img_url.lower().endswith(".svg"):
        ext = ".svg"
    elif "webp" in content_type or img_url.lower().endswith(".webp"):
        ext = ".webp"
    elif "gif" in content_type or img_url.lower().endswith(".gif"):
        ext = ".gif"
    else:
        ext = ".png"

    write_page(out_dir, design_slug, entry, img_resp.content, ext, version)
    page_url = f"./{design_slug}/{entry.category}/{entry.slug}/"
    return {
        "name": entry.name,
        "slug": entry.slug,
        "design": design_slug,
        "category": entry.category,
        "source_version": version,
        "url": page_url,
        "icon": f"{page_url}icon{ext}",
    }


def source_version(img_url: str) -> str:
    match = re.search(r"/source/[^/]+/([0-9]+)/[^/]+$", img_url)
    return match.group(1) if match else "unknown"


_thread_local = threading.local()


def get_worker_session() -> requests.Session:
    session = getattr(_thread_local, "session", None)
    if session is None:
        retry = Retry(
            total=3,
            connect=3,
            read=3,
            status=3,
            backoff_factor=0.5,
            status_forcelist=(429, 500, 502, 503, 504),
            allowed_methods=("GET",),
        )
        adapter = HTTPAdapter(max_retries=retry, pool_connections=20, pool_maxsize=20)
        session = requests.Session()
        session.headers.update({"User-Agent": USER_AGENT, "Accept-Language": "en-US,en;q=0.9"})
        session.mount("http://", adapter)
        session.mount("https://", adapter)
        _thread_local.session = session
    return session


def load_cached_entries(path: Path) -> list[EmojiEntry]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, list):
        raise TypeError("entry cache must contain a JSON list")

    entries: list[EmojiEntry] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        try:
            entries.append(EmojiEntry(
                slug=str(item["slug"]),
                category=str(item.get("category", "emoji")),
                char=str(item.get("char", "")),
                name=str(item.get("name", item["slug"])),
                url=str(item["url"]),
            ))
        except (KeyError, TypeError):
            continue
    return entries


def main(argv: Iterable[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build per-emoji GitHub Pages favicon sites.")
    parser.add_argument("--out", type=Path, default=Path("site"), help="Output directory")
    parser.add_argument("--limit", type=int, default=0, help="Max emojis to process (0 = all)")
    parser.add_argument("--delay", type=float, default=0.05, help="Delay between HTTP requests (s)")
    parser.add_argument("--workers", type=int, default=12, help="Concurrent page and asset workers")
    parser.add_argument("--entries-json", type=Path, default=Path("entries.json"), help="Cached emoji entry list")
    parser.add_argument("--log-file", type=Path, help="Optional log output file")
    args = parser.parse_args(argv)

    logger = setup_logging(args.log_file)

    lock_path = args.out.parent / f".{args.out.name}.scraper.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    lock_file = lock_path.open("w")
    try:
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        lock_file.close()
        logger.error("Another scraper run is already active for %s", args.out)
        return 1

    if args.entries_json and args.entries_json.exists():
        logger.info("Loading cached entries from %s", args.entries_json)
        try:
            entries = load_cached_entries(args.entries_json)
        except (json.JSONDecodeError, OSError, TypeError) as exc:
            logger.warning("Invalid entry cache %s: %s; rediscovering", args.entries_json, exc)
            with requests.Session() as session:
                session.headers.update({"User-Agent": USER_AGENT, "Accept-Language": "en-US,en;q=0.9"})
                entries = discover_emoji_entries(session, args.delay)
        else:
            logger.info("Loaded %d entries from cache", len(entries))
    else:
        logger.info("Discovering emoji entries")
        with requests.Session() as session:
            session.headers.update({"User-Agent": USER_AGENT, "Accept-Language": "en-US,en;q=0.9"})
            entries = discover_emoji_entries(session, args.delay)
        logger.info("Discovered %d emoji entries", len(entries))
        if args.entries_json:
            args.entries_json.parent.mkdir(parents=True, exist_ok=True)
            args.entries_json.write_text(
                json.dumps([e.__dict__ for e in entries], indent=2),
                encoding="utf-8",
            )
            logger.info("Saved entry cache to %s", args.entries_json)

    if not entries:
        logger.error("No emoji entries found; manifest and navigation were not generated")
        write_manifest(args.out, [])
        return 1

    if args.limit > 0:
        entries = entries[: args.limit]
        logger.info("Limiting run to %d entries", len(entries))

    built = 0
    skipped_missing = 0
    skipped_errors = 0
    manifest: list[dict[str, str]] = []

    download_tasks: list[tuple[EmojiEntry, str, str]] = []
    logger.info("Fetching %d emoji pages with %d workers", len(entries), args.workers)

    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as executor:
        futures = {executor.submit(fetch_entry, entry, args.delay): entry for entry in entries}
        for index, future in enumerate(as_completed(futures), start=1):
            entry = futures[future]
            try:
                result_entry, vendor_urls, exc = future.result()
                if exc:
                    logger.warning("Failed to fetch %s: %s", result_entry.slug, exc)
                    skipped_errors += 1
                elif not vendor_urls:
                    logger.warning("No vendor images found: %s", result_entry.slug)
                    skipped_missing += 1
                else:
                    for design_slug, img_url in vendor_urls.items():
                        download_tasks.append((result_entry, design_slug, img_url))
            except requests.RequestException as exc:
                logger.warning("[%d/%d] Failed to fetch %s: %s", index, len(entries), entry.slug, exc)
                skipped_errors += 1

            if index % 100 == 0 or index == len(entries):
                logger.info("Fetched %d/%d emoji pages; queued %d assets", index, len(entries), len(download_tasks))

    logger.info("Fetching %d vendor assets across %d emoji pages", len(download_tasks), len(entries))
    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as executor:
        futures = {
            executor.submit(download_asset, entry, design_slug, img_url, args.out, args.delay): (entry, design_slug)
            for entry, design_slug, img_url in download_tasks
        }
        for index, future in enumerate(as_completed(futures), start=1):
            entry, design_slug = futures[future]
            result = future.result()
            if isinstance(result, Exception):
                logger.warning("Failed to download %s/%s: %s", design_slug, entry.slug, result)
                skipped_errors += 1
            else:
                manifest.append(result)
                built += 1
                if index % 100 == 0:
                    logger.info("Downloaded %d/%d assets", index, len(download_tasks))

    merged: dict[tuple[str, str], dict[str, str]] = {}
    manifest_path = args.out / "manifest.json"
    if manifest_path.exists():
        try:
            old_entries = json.loads(manifest_path.read_text(encoding="utf-8"))
            if isinstance(old_entries, list):
                for item in old_entries:
                    if isinstance(item, dict) and item.get("slug") and item.get("design"):
                        merged[(item["slug"], item["design"])] = item
        except (json.JSONDecodeError, OSError):
            pass

    for item in manifest:
        if item.get("slug") and item.get("design"):
            merged[(item["slug"], item["design"])] = item

    entries = sorted(merged.values(), key=lambda item: (item["slug"], item["design"]))
    write_manifest(args.out, entries)
    logger.info(
        "Finished: generated=%d missing=%d download_errors=%d output=%s",
        built,
        skipped_missing,
        skipped_errors,
        args.out,
    )
    print(f"Generated {built} emoji pages in {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
