# Emoji Icon Gallery

Emoji Icon Gallery is a static GitHub Pages project that creates an individual page and favicon-style icon for every emoji available from Emojipedia. It collects the vendor implementations found on each emoji page and organizes the generated files by vendor, category, and emoji slug.

I created this repo for the porpose of using UTF8 emojis on a certian forum that doesn't allow them.
The forum in question adds the site icon of any links you post next to the link. So all i have to do is add a zero-width character and make it a hyper-link to the page of whatever emoji i want to use.

The repository includes:

- `scraper.py` — discovers emoji URLs, downloads vendor artwork, and generates the static site.
- `push_design_folders.py` — publishes the generated emoji design folders in separate Git pushes.
- `entries.json` — cached emoji entry discovery data.
- `scraper.log` — optional scraper progress and error log.
- `site/` — the deployable static website.
- `index.html` — repository-root searchable and paginated gallery.
- `site/manifest.json` — machine-readable list of every generated icon page.

## How It Works

### 1. Emoji discovery

`discover_emoji_entries()` reads Emojipedia's English emoji sitemap:

```text
https://api-v2.emojipedia.org/emojipedia-content-discovery/sitemap/en/emoji
```

Each `<loc>` becomes an `EmojiEntry` containing:

- `slug` — URL-safe emoji identifier
- `category` — currently `emoji`
- `char` — emoji character, when available
- `name` — title derived from the slug
- `url` — Emojipedia page URL

A cached entry list can be loaded from `entries.json`, preventing repeated sitemap requests. The default cache path is `entries.json`.

### 2. Parallel emoji-page fetching

`fetch_entry()` downloads an emoji page using a worker-thread HTTP session.

The parsed HTML is inspected by `extract_vendor_images()`. Emojipedia embeds vendor image metadata as `source/<vendor>/<version>/<filename>` paths. The extractor:

- finds every vendor source path on the page
- selects one matching asset for each vendor source folder
- supports PNG, SVG, WEBP, and GIF assets
- removes duplicate vendor folders
- returns the complete image URL

Vendor folders are discovered dynamically rather than maintained in a fixed vendor list.

### 3. Parallel asset downloading

`download_asset()` downloads the vendor artwork concurrently.

Before downloading, it checks whether `site/<vendor>/<category>/<emoji>/icon.*` already exists. Existing icons are reused, making the scraper resumable and avoiding unnecessary network requests.

The downloaded extension is determined from the response content type or the URL:

- SVG
- WEBP
- GIF
- PNG by default

### 4. Static page generation

`write_page()` creates a small static page for every generated icon:

```text
site/<vendor>/<category>/<emoji>/index.html
site/<vendor>/<category>/<emoji>/icon.<extension>
```

Each page contains a 128 × 128 icon preview, an image favicon link, the emoji name, and the vendor name.

### 5. Gallery and manifest generation

`write_manifest()` generates:

- `site/manifest.json` — machine-readable list of every generated icon page.

The repository-root `index.html` is maintained separately and loads this manifest. It supports:

- emoji name or vendor search with a short debounce
- an **All** filter
- individual vendor filter buttons
- configurable 24, 48, or 96-item pagination
- lazy image loading and a limited number of rendered cards

The gallery is completely static and requires no server-side application.

### 6. Version tracking and updates

Each generated icon page stores its Emojipedia source version in `metadata.json`. On later runs, `download_asset()` compares the latest extracted source version with the saved version:

- matching version: reuse the existing icon
- different or missing version: download and replace the icon
- stale icon extensions: remove older `icon.*` files before writing the replacement

The generated manifest includes `source_version` for each icon, so consumers can identify which source artwork version is deployed.

## Requirements

- Python 3.10 or newer
- Network access to Emojipedia

Python packages:

```text
requests
beautifulsoup4
```

Install them with:

```bash
python3 -m pip install requests beautifulsoup4
```

## Running the Scraper

Create a complete build:

```bash
python3 scraper.py
```

The default output directory is `site/`.

A commonly useful full run is:

```bash
python3 scraper.py --workers 12 --delay 0.05 --entries-json entries.json --log-file scraper.log
```

### Command-line options

| Option | Default | Purpose |
|---|---:|---|
| `--out PATH` | `site` | Output directory |
| `--limit COUNT` | `0` | Process only the first N entries; `0` processes everything |
| `--delay SECONDS` | `0.05` | Delay added before individual worker requests |
| `--workers COUNT` | `12` | Concurrent workers for page fetching and asset downloading |
| `--entries-json PATH` | `entries.json` | Cached emoji sitemap entries |
| `--log-file PATH` | none | Optional plain-text log file |

### Examples

Generate only the first 20 emoji entries:

```bash
python3 scraper.py --limit 20
```

Run conservatively with fewer workers:

```bash
python3 scraper.py --workers 4 --delay 0.25
```

Cache discovery and write progress to a log:

```bash
python3 scraper.py --entries-json entries.json --log-file scraper.log
```

## Progress and Logging

When a log file is supplied, output is written to both the terminal and that file.

Progress includes:

- discovered emoji count
- page-fetch progress every 100 pages
- number of vendor assets queued
- asset-download progress
- missing pages or vendor assets
- download failures
- final generated, missing, and error counts

## Generated Directory Structure

```text
index.html
site/
├── manifest.json
├── apple/
│   └── emoji/
│       └── grinning-face/
│           ├── icon.png
│           └── index.html
├── google/
│   └── emoji/
│       └── grinning-face/
│           ├── icon.png
│           └── index.html
└── openmoji/
    └── emoji/
        └── grinning-face/
            ├── icon.png
            └── index.html
```

## Serving Locally

Serve the repository root so `index.html` can load `site/manifest.json`:

```bash
python3 -m http.server 4173
```

Open:

```text
http://127.0.0.1:4173/
```

## GitHub Pages Deployment

Publish the repository root through GitHub Pages. `index.html` loads `site/manifest.json`, while icon cards and links point into `site/<vendor>/...`.

### Pushing a large collection

If the generated site is too large for one GitHub push, first commit the script and the complete generated snapshot with a clean working tree. Preview the upload plan:

```bash
python3 push_design_folders.py
```

The script treats each direct child of `site/` (for example, `site/google/`) as one push and reserves one separate push for repository metadata. It uses a conservative 1.8 GiB raw-content ceiling. Only if a direct child exceeds that ceiling does it split that design into smaller child-directory pushes. After reviewing the dry run, execute the pushes with:

```bash
python3 push_design_folders.py --execute
```

Each batch is pushed as its own commit. On completion, the checked-out branch points at the uploaded history; its previous local tip is retained as `backup/pre-folder-push-<timestamp>`. If a push is interrupted, rerun the script to continue from the remote branch's current tip.

## Important Notes

- Emojipedia is an external data and artwork source; this scraper does not own the vendor images.
- Vendor artwork may have separate copyright and usage restrictions.
- Emojipedia's HTML and source URL structure can change, which may require updating `extract_vendor_images()`.
- A full scrape involves thousands of page and asset requests. Run with a respectful delay and avoid launching duplicate scraper processes.
- Existing icon files are reused, so reruns can resume an interrupted build.

## Reliability Improvements

- HTTP requests retry automatically for connection failures and HTTP 429/500/502/503/504 responses.
- The scraper uses thread-local sessions with connection pooling.
- A file lock prevents two scraper processes from writing to the same output directory simultaneously.
- Existing manifest entries are merged with a partial rerun, so `--limit` builds do not hide previously generated pages.
- Invalid or malformed entry caches are detected and rediscovery is attempted.
