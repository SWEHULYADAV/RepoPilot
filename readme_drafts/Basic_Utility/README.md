# Basic Utility

[![Python](https://img.shields.io/badge/python-3.8+-3776ab.svg)](https://www.python.org)
[![Platform](https://img.shields.io/badge/platform-Windows-4285f4.svg)](https://www.microsoft.com/windows)

**A collection of standalone utility scripts for Windows and Python workflows — system cleanup, web scraping, file management, and browser automation.**

Basic Utility is a grab-bag of independent scripts that solve common Windows and Python tasks. Each file is a self-contained tool: run only what you need. The collection covers package cleanup, browser driver setup, FFmpeg installation, VS Code uninstallation, Python environment management, Telegram chat cleanup, web scraping, file renaming, SVG-to-icon conversion, and Instagram reel extraction.

---

## Table of contents

- [Features](#features)
- [Quick start](#quick-start)
- [Scripts overview](#scripts-overview)
- [System cleanup scripts](#system-cleanup-scripts)
- [Web scraping tools](#web-scraping-tools)
- [Telegram cleanup](#telegram-cleanup)
- [File and media utilities](#file-and-media-utilities)
- [Browser extension](#browser-extension)
- [Common dependencies](#common-dependencies)
- [Warnings](#warnings)
- [License](#license)

---

## Features

**System cleanup**
- Deep uninstall of Visual Studio Code — removes registry keys, leftover folders, temp files, and scheduled tasks
- Full Python uninstaller — removes installations, folders, PATH entries, registry keys, and package caches
- Multi-ecosystem package cleaner — purges global packages and caches for npm, pip, gem, maven, composer, cargo, go, and .NET

**Environment setup**
- ChromeDriver installer — downloads via `webdriver-manager`, installs to a user-writable location, and persists to `PATH`
- FFmpeg installer — downloads from gyan.dev, extracts under `%LOCALAPPDATA%`, and adds to user `PATH`
- Virtual environment bootstrapper — creates a venv, generates `requirements.txt` if missing, installs dependencies, and activates

**Web scraping**
- Playwright-based page scraper — extracts all HTML elements with XPath and CSS selectors, scans for downloadable files, and writes Markdown reports
- OG meta tag scraper — reads URLs from Excel, scrapes `og:title` and `og:description` with concurrency control, and outputs to Excel
- Instagram reel extractor — browser script that captures video + audio via `MediaRecorder` and downloads a merged file

**Telegram cleanup**
- Inactive chat remover — deletes dialogs inactive for 180+ days or belonging to deleted accounts
- Personal chat remover — deletes all private (non-group, non-channel) chats

**File and media utilities**
- Interactive batch file renamer — automatic numbering or custom names with extension preservation
- SVG-to-icon converter — renders SVG to transparent PNGs at 20 sizes and builds a multi-resolution Windows ICO
- YouTube channel ID extractor — parses channel IDs from a text file and outputs JSON with duplicate reporting

---

## Quick start

Prerequisites: **Python 3.8+** and **PowerShell** (Windows)

```powershell
# 1. Clone the repository
git clone https://github.com/SWEHULYADAV/Basic_Utility.git
cd Basic_Utility

# 2. Create a virtual environment (recommended)
.\setup_venv.ps1

# 3. Install dependencies for the script you want to use
```

Each script is independent — install only the dependencies you need:

```powershell
# For web scraping (Extract_Code_Xpath_Selectors.py)
pip install requests lxml playwright
python -m playwright install chromium

# For OG tag scraper (Meta-OG-Tag-Insta-Facebook.py)
pip install pandas playwright tqdm openpyxl
python -m playwright install chromium

# For Telegram cleanup scripts
pip install pyrogram tqdm

# For ChromeDriver setup
pip install selenium webdriver-manager

# For SVG-to-icon conversion
pip install resvg-py pillow
```

---

## Scripts overview

| Script | Language | Purpose |
| --- | --- | --- |
| `ChromeDriverSetup_env.py` | Python | Install ChromeDriver and add to PATH |
| `ClearPackages.py` | Python | Clean global packages across 8 ecosystems |
| `Extract_Code_Xpath_Selectors.py` | Python | Scrape page elements with XPath/CSS selectors |
| `JsonConvertorYTWhitelist.py` | Python | Extract YouTube channel IDs to JSON |
| `Meta-OG-Tag-Insta-Facebook.py` | Python | Scrape OG meta tags from URL list |
| `Telegram_Delete_Inactive_chats.py` | Python | Delete inactive/deleted Telegram dialogs |
| `Telegram_delete_personal_chats.py` | Python | Delete personal Telegram chats |
| `VSCodeUninstall.py` | Python | Deep uninstall VS Code on Windows |
| `install_ffmpeg.py` | Python | Download and install FFmpeg |
| `rename_files.py` | Python | Interactive batch file renamer |
| `setup_venv.ps1` | PowerShell | Create venv and install requirements |
| `svg_to_icons.py` | Python | Convert SVG to PNG pack + Windows ICO |
| `wipe-python.ps1` | PowerShell | Deep Python uninstaller for Windows |
| `Single_Reel_Video-Audio_Url_Extractor.js` | JavaScript | Extract Instagram reels (browser console) |
| `Scrape By Ra CII/` | Bundle | Prebuilt scraping tool with Chrome extension |

---

## System cleanup scripts

### VSCodeUninstall.py

Uninstalls Visual Studio Code and removes all traces:

```powershell
python VSCodeUninstall.py
```

Steps performed:
1. Uninstalls via `winget`
2. Removes `%APPDATA%\Code`, `%LOCALAPPDATA%\Programs\Microsoft VS Code`, `.vscode`, and `%LOCALAPPDATA%\Code`
3. Cleans VS Code-related files from `%TEMP%`
4. Deletes registry keys from `HKCU` and `HKLM` uninstall roots
5. Removes matching scheduled tasks
6. Checks `PATH` for leftover entries

### wipe-python.ps1

Performs a complete Python removal on Windows:

```powershell
.\wipe-python.ps1
```

Steps performed:
1. Stops all Python processes
2. Uninstalls Python via registry (MSI + EXE)
3. Removes Microsoft Store Python packages
4. Deletes Python directories (`%LOCALAPPDATA%\Programs\Python`, `%ProgramFiles%`, etc.)
5. Cleans package cache
6. Removes Python entries from user and machine `PATH`
7. Deletes registry leftovers

### ClearPackages.py

Cleans global packages and caches across multiple ecosystems:

```powershell
python ClearPackages.py
```

Supported ecosystems: npm, pip, gem, maven, composer, cargo, go, .NET. Also scrubs environment variables and `PATH` entries containing package-related keywords.

---

## Web scraping tools

### Extract_Code_Xpath_Selectors.py

The most app-like script in the collection. Loads a webpage with Playwright, extracts every HTML element with its XPath and CSS selector, scans for downloadable files, and writes a Markdown report.

```powershell
python Extract_Code_Xpath_Selectors.py
```

You will be prompted for a URL. The script creates a `results/` directory with:
- `reports/` — Markdown file listing all elements with selectors
- `downloads/` — Downloaded files organized by type (images, videos, audio, documents, archives)
- `.session_state.json` — Crash recovery state
- `session_info.txt` — Session summary

### Meta-OG-Tag-Insta-Facebook.py

Scrapes Open Graph meta tags from a list of URLs in an Excel file:

```powershell
python Meta-OG-Tag-Insta-Facebook.py
```

Input: `input.xlsx` with a `url` column. Output: `output.xlsx` with `url`, `title`, `description`, and `status` columns. Failed URLs are logged to `failed.log`.

### Single_Reel_Video-Audio_Url_Extractor.js

Browser console script for extracting Instagram reels. Paste into DevTools console on an Instagram reel page. Captures video + audio via `MediaRecorder`, downloads a merged file, and exposes raw CDN URLs.

---

## Telegram cleanup

Both scripts use Pyrogram and accept credentials via environment variables or interactive prompt:

```powershell
$env:TELEGRAM_API_ID="123456"
$env:TELEGRAM_API_HASH="your_api_hash"

# Delete inactive chats (180+ days) and deleted accounts
python Telegram_Delete_Inactive_chats.py

# Delete all personal (private) chats
python Telegram_delete_personal_chats.py
```

Output: `removed_dialogs.json` or `deleted_personal_chats.json` with details of removed chats.

---

## File and media utilities

### rename_files.py

Interactive batch renamer for the current directory:

```powershell
python rename_files.py
```

Two modes: automatic numbering (`prefix_1`, `prefix_2`, ...) or custom names per file. Extensions are preserved automatically.

### svg_to_icons.py

Converts an SVG file to a full icon set:

```powershell
python svg_to_icons.py
```

Outputs `icon.png` (4096x4096), `icon.ico` (multi-resolution), and `icon_sizes/` with 20 PNG sizes from 16x16 to 4096x4096. Uses `resvg_py` for rendering — no Cairo or GTK required.

### JsonConvertorYTWhitelist.py

Extracts YouTube channel IDs from `channels.txt`:

```powershell
python JsonConvertorYTWhitelist.py
```

Outputs `channels_output.json` (ID-to-1 mapping), `final_result.json`, `blank_lines_report.json`, and `duplicates_report.json`.

---

## Browser extension

`Scrape By Ra CII/` is a prebuilt scraping bundle containing:
- `Scrape.exe` — Standalone scraping executable
- `config.json` — Configuration file
- `chrome_extension/` — Manifest V3 Chrome extension for capturing screenshots via a local server at `http://127.0.0.1:5000`

---

## Common dependencies

| Script | Dependencies |
| --- | --- |
| `ChromeDriverSetup_env.py` | `selenium`, `webdriver-manager` |
| `Extract_Code_Xpath_Selectors.py` | `requests`, `lxml`, `playwright` |
| `Meta-OG-Tag-Insta-Facebook.py` | `pandas`, `playwright`, `tqdm`, `openpyxl` |
| Telegram scripts | `pyrogram`, `tqdm` |
| `svg_to_icons.py` | `resvg-py`, `pillow` |

---

## Warnings

- `ClearPackages.py` removes globally installed packages and caches — review before running on a main machine
- `VSCodeUninstall.py` and `wipe-python.ps1` are highly destructive and modify the registry
- Telegram cleanup scripts permanently delete chats
- `Scrape By Ra CII/` is a packaged folder and was intentionally left unchanged

---

## License

See LICENSE.
