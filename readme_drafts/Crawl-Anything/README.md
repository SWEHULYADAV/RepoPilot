# Crawl-Anything

[![Python](https://img.shields.io/badge/python-3.8+-3776ab.svg)](https://www.python.org)
[![Playwright](https://img.shields.io/badge/playwright-1.30+-orange.svg)](https://playwright.dev/)

**A Python web crawler that captures everything — static HTML, JavaScript-rendered content, media files, and hidden streaming URLs.**

Crawl-Anything is a feature-rich crawling and scraping tool built for modern websites. It handles both static pages and JavaScript-heavy applications, extracts structured content with per-site-type profiles, and includes a dedicated stream URL extractor that uncovers hidden HLS/DASH streams from obfuscated video players. Output is organized into a clean directory hierarchy with CSV and JSON reports.

---

## Table of contents

- [Features](#features)
- [Quick start](#quick-start)
- [Usage modes](#usage-modes)
- [Anti-detection and bypass](#anti-detection-and-bypass)
- [Stream extraction](#stream-extraction)
- [Site type profiles](#site-type-profiles)
- [Output structure](#output-structure)
- [Configuration](#configuration)
- [Project layout](#project-layout)
- [Limitations](#limitations)
- [License](#license)

---

## Features

**Multi-mode crawling**
- Full site crawl with sitemap.xml processing, static crawling, and dynamic (Playwright) rendering
- Batch URL processing from a file (`input_urls.txt`)
- Single page extraction without link following
- Stream extractor for a single page or an entire site

**Content extraction**
- Full HTML source code, inline JavaScript, and CSS stylesheets saved to disk
- Clean Markdown conversion that strips navigation, ads, and scripts while preserving main content
- Text content extraction with heading hierarchy (h1/h2/h3)
- Image and video discovery with optional downloading
- Metadata: title, meta description, paragraphs, navigation items, external scripts
- Streaming link detection: iframe embeds, server links, m3u8/mpd URLs in page source and JavaScript variables

**Site type detection and per-type extraction**
- Auto-detects page type using JSON-LD, Open Graph, URL patterns, and DOM heuristics
- Extracts type-specific fields for news, ecommerce, video, forum, and docs pages

**Parallel and performance**
- ThreadPoolExecutor-based parallel crawling with configurable workers (1–20)
- Sitemap URLs processed in parallel (up to 10 workers)
- Connection pooling and retry logic with backoff
- Jittered delays between requests to avoid fixed-interval detection

**Pagination support**
- Detects next-page links via `<link rel="next">`, `<a rel="next">`, anchor text, `page=N` parameters, and `/page/N/` path patterns

**Organized output**
- CSV file listing all crawled URLs
- JSON file with detailed metadata per page
- Folder structure separating HTML, JS, CSS, text, Markdown, and media

---

## Quick start

Prerequisites: **Python 3.8+** and **pip**

```bash
# 1. Clone the repository
git clone https://github.com/SWEHULYADAV/Crawl-Anything.git
cd Crawl-Anything

# 2. Create a virtual environment (recommended)
python -m venv venv
venv\Scripts\activate

# 3. Install dependencies
pip install -r requirements.txt

# 4. Install Playwright browsers
playwright install
```

Run the crawler:

```bash
python CrawlAnything.py
```

You will be prompted to select a mode and configure options interactively.

---

## Usage modes

The tool offers four modes accessible from the main menu:

| Mode | Description |
| --- | --- |
| **1. Full site crawl** | Crawls sitemap, static pages, and dynamic (JS-rendered) pages with full content extraction |
| **2. Batch URL processing** | Reads URLs from `input_urls.txt` and processes each with parallel crawling |
| **3. Single page crawl** | Fetches one page without following links; optional media download |
| **4. Stream extractor** | Extracts hidden m3u8/mpd stream URLs from a single page or an entire site |

### Batch URL processing

Create an `input_urls.txt` file with one URL per line (lines starting with `#` are ignored):

```text
https://example.com
https://another-site.org
# This is a comment
https://third-site.net
```

Then select option 2 from the menu.

---

## Anti-detection and bypass

The crawler includes multiple layers of bot-detection evasion:

**Browser fingerprint stealth**
- `stealth.js` injected before any page script runs — masks `navigator.webdriver`, spoofs plugins, languages, `chrome.runtime`, permissions, Canvas fingerprint noise, WebGL vendor, font enumeration, hardware concurrency, screen dimensions, service worker, and AudioContext
- Optional `playwright-stealth` package for full fingerprint masking

**TLS fingerprint impersonation**
- Optional `curl_cffi` package sends real Chrome TLS/JA3 fingerprints for HTTP requests
- Falls back to standard `requests` with retry logic when not available

**Request realism**
- Rotating User-Agent profiles (Chrome, Firefox, Safari, Edge) with matching `Sec-CH-UA` headers
- Rotating referrers (Google, Reddit, Twitter, Facebook, YouTube, direct)
- Jittered delays with random multiplier
- Human-like mouse movement along bezier curves for player interaction

**Cloudflare and bot-wall bypass**
- Detects challenge pages by title and body markers
- Integrates with self-hosted FlareSolverr for automated bypass
- Falls back to manual intervention — opens a visible browser window and waits for the user to solve the CAPTCHA

**Proxy and Tor support**
- Round-robin proxy rotation from a list or file
- Tor routing with STEM-based identity rotation (new exit IP on demand)

---

## Stream extraction

The stream extractor is designed for heavily obfuscated streaming sites. It uses a multi-phase approach:

**Single page extraction**
1. Opens the page with Playwright and full network interception
2. Captures every `.m3u8`, `.mpd`, `.ts`, manifest, and media request in real-time
3. Follows every iframe to its source (cross-domain) and repeats up to depth 3
4. Interacts with player and server buttons to trigger lazy-loaded streams
5. Scans all inline `<script>` tags for base64/atob/hex obfuscation
6. Reconstructs m3u8 base URLs from captured `.ts` segment URLs

**Full-site stream crawl**
- Phase 1: Fast BFS crawl using `requests` to discover all internal pages
- Phase 2: Scores each page to identify likely stream pages (URL keywords, HTML signals, iframes, video tags)
- Phase 3: Runs the stream extractor on each stream page with parallel Playwright sessions

Results are saved to a JSON file with unique m3u8 URLs, MPD URLs, TS segment bases, and per-page stream details.

---

## Site type profiles

The crawler auto-detects the page type and extracts type-specific fields:

| Site type | Detection signals | Extracted fields |
| --- | --- | --- |
| **News** | JSON-LD `Article`/`NewsArticle`, `og:type=article`, `/article/` or `/news/` paths | Author, date published, tags, word count, reading time |
| **Ecommerce** | JSON-LD `Product`/`Offer`, `og:type=product`, `/product/` or `/shop/` paths, `itemprop=price` | Price, currency, availability, SKU, brand, rating, product images |
| **Video** | JSON-LD `Video`/`Movie`, `og:type=video`, `/video/` or `/watch/` paths, `<video>` tag | Duration, thumbnail, view count, upload date, channel |
| **Forum** | `/forum/` or `/thread/` paths, thread/reply CSS classes | Thread title, posts (author + body), reply count |
| **Docs** | `/docs/` or `/wiki/` paths, `<pre>` + sidebar/TOC classes | Breadcrumbs, table of contents, code block count |

---

## Output structure

```text
output/
└── domain_name/
    ├── source/
    │   ├── html/          # Full HTML source per page
    │   ├── js/            # Inline JavaScript files
    │   └── css/           # Inline and external CSS
    ├── text/              # Extracted plain text
    ├── markdown/          # Clean Markdown conversion
    ├── media/             # Downloaded images and videos
    ├── domain_name.csv    # All crawled URLs
    └── domain_name.json   # Detailed metadata per page
```

Stream extraction results are saved separately:

```text
output/
└── streams_domain_timestamp.json
```

---

## Configuration

The following options are prompted interactively at runtime:

| Option | Default | Description |
| --- | --- | --- |
| Headless mode | Yes | Run browser without visible window |
| Parallel processing | Yes | Enable ThreadPoolExecutor for static crawling |
| Parallel workers | 5 | Number of concurrent workers (1–20) |
| Download media | No | Download images and videos to disk |
| Max pages | 200 | Maximum pages to crawl |
| Max depth | 3 | Maximum link-following depth |
| Base delay | 1.0s | Base delay between requests (with jitter) |

For stream extraction, you can also configure wait time per player page, proxy list, and parallel stream workers (1–3).

---

## Project layout

```text
Crawl-Anything/
├── CrawlAnything.py      # Main crawler (all logic in a single file)
├── stealth.js            # Browser fingerprint spoofing script
├── requirements.txt      # Python dependencies
├── input_urls.txt        # Batch URL input file (empty template)
└── .github/workflows/    # CI workflows
```

---

## Limitations

- Single-file architecture — all logic lives in `CrawlAnything.py` (~3000 lines)
- No built-in database or incremental crawl state — each run starts fresh
- Stream extraction requires Playwright and is resource-intensive (one browser session per page)
- FlareSolverr and Tor are optional external services that must be running separately
- No license file is included in the repository

---

## License

See LICENSE.
