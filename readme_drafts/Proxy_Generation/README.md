# Proxy Generation

[![Python](https://img.shields.io/badge/python-3.11+-3776ab.svg)](https://www.python.org)
[![Platform](https://img.shields.io/badge/platform-Windows%20%2F%20Linux%20%2F%20macOS-4285f4.svg)](https://github.com/SWEHULYADAV/Proxy_Generation)

**A local rotating proxy service that discovers, validates, scores, and serves live public HTTP/SOCKS proxies through a REST API and a standard proxy tunnel.**

Proxy Generation is a self-hosted proxy platform for personal use. It collects free public proxies from 60+ sources, verifies them in real time, keeps only working ones in an active pool, and exposes them through a local REST API and a standard HTTP proxy tunnel. Your applications talk to one local endpoint — the service handles collection, validation, rotation, retry, and failover automatically.

---

## Table of contents

- [Features](#features)
- [Quick start](#quick-start)
- [How it works](#how-it-works)
- [API endpoints](#api-endpoints)
- [Configuration](#configuration)
- [Optional browser helper](#optional-browser-helper)
- [Project layout](#project-layout)
- [Limitations](#limitations)
- [License](#license)

---

## Features

**Proxy collection and validation**
- Collects candidates from 60+ public proxy sources (HTTP, HTTPS, SOCKS4, SOCKS5) defined in `proxy_core.py`.
- Validates each proxy against multiple test URLs (`api.ipify.org`, `httpbin.org/ip`) with concurrent async probing.
- Enriches active proxies with anonymity detection (elite / anonymous / transparent) and country lookup via `ip-api.com`.

**Scoring and active-only rotation**
- Scores each proxy on success rate (50%), response speed (25%), freshness (15%), and stability (10%).
- Maintains an active pool of only working proxies — failed proxies are removed from rotation immediately on runtime failure.
- Background re-verification can re-add proxies that recover.

**REST API**
- `GET /status` — service health and active pool summary.
- `GET /stats` — pool distribution by protocol, country, anonymity, and score.
- `GET /proxies` — list active proxies with filters (`protocol`, `country`, `anonymity`, `min_score`, `limit`).
- `GET /next` — next proxy in round-robin rotation.
- `GET /random` — random active proxy.
- `GET|POST /proxy` — fetch a target URL through the pool, returns raw response.
- `GET|POST /fetch` — fetch a target URL, returns JSON metadata (proxy used, attempts, headers, body).
- `POST /reload` — force an immediate refresh cycle.
- `GET /tunnel-status` — proxy tunnel usage stats.

**Standard HTTP proxy tunnel**
- Listens on `127.0.0.1:1909` by default — works with any HTTP client that supports proxy configuration.
- Handles both plain HTTP forwarding and HTTPS CONNECT tunneling.
- Supports SOCKS4/SOCKS5 upstream proxies via `aiohttp-socks` and `python-socks`.
- Optional Basic authentication on the tunnel (`--tunnel-api-key`).

**Retry, failover, and block detection**
- Automatic retry with next available proxy on failure (configurable `max_attempts`).
- Detects block pages and rate-limiting by status code (403, 429, 503, etc.) and body markers (Cloudflare, captcha).
- Sticky sessions via `session_id` — same logical user flow reuses the same proxy.
- User-Agent rotation with humanized browser headers.

**Live monitor**
- `Live-proxies.py` provides a real-time terminal UI (powered by `rich`) showing active proxies, scores, and refresh progress.

**Optional browser stealth helper**
- `stealth_browser.py` supports CloakBrowser, Camoufox, and Playwright engines.
- Spoofs Canvas, WebGL, Audio, Fonts, and navigator fingerprints.
- Routes through the local proxy tunnel by default.

**Windows launchers**
- `Setup-Authenticated-Proxy-Service.bat` — first-time setup (generates API key and tunnel password).
- `Start-Live-Proxies.bat` — one-click launcher for both the live monitor and API service.

---

## Quick start

Prerequisites: **Python 3.11+**

```bash
# 1. Clone the repository
git clone https://github.com/SWEHULYADAV/Proxy_Generation.git
cd Proxy_Generation

# 2. Create a virtual environment
python -m venv venv

# 3. Install dependencies
venv\Scripts\pip install -r requirements.txt

# 4. Run first-time setup (generates API key and tunnel password)
Setup-Authenticated-Proxy-Service.bat

# 5. Start the service
Start-Live-Proxies.bat
```

Or run the API service directly:

```bash
venv\Scripts\python Proxy-api.py --warmup --api-key MY_API_KEY --tunnel-api-key MY_PROXY_KEY
```

### Verify it is running

```bash
# Check service status
curl http://127.0.0.1:1712/status

# Fetch a URL through the proxy pool
curl "http://127.0.0.1:1712/proxy?url=https://httpbin.org/ip"

# Use the tunnel with any HTTP client
curl -x http://127.0.0.1:1909 https://httpbin.org/ip
```

---

## How it works

```text
public proxy sources (60+)
        |
   candidate collection
        |
   proxy verification (concurrent)
        |
   active working pool (scored)
        |
   +-------------------+
   |                   |
REST API          proxy tunnel
:1712             :1909
   |                   |
   +-------------------+
        |
   your application
```

**`proxy_core.py`** manages the full lifecycle: source fetching, candidate extraction, concurrent validation, scoring, enrichment (anonymity + country), active pool maintenance, and persistence to JSON.

**`Proxy-api.py`** runs the aiohttp-based REST API and the standard HTTP proxy tunnel. It handles request routing, retry/failover, block detection, sticky sessions, and User-Agent rotation.

**`Live-proxies.py`** provides a terminal UI that displays the active pool in real time using `rich` tables.

---

## API endpoints

| Method | Endpoint | Description |
| --- | --- | --- |
| `GET` | `/status` | Service health, active pool count, best proxy, progress |
| `GET` | `/stats` | Pool distribution by protocol, country, anonymity, score |
| `GET` | `/proxies` | List active proxies (filterable) |
| `GET` | `/next` | Next proxy in round-robin rotation |
| `GET` | `/random` | Random active proxy |
| `GET\|POST` | `/proxy?url=...` | Fetch target URL, returns raw response |
| `GET\|POST` | `/fetch` | Fetch target URL, returns JSON metadata |
| `POST` | `/reload` | Force immediate refresh cycle |
| `GET` | `/tunnel-status` | Proxy tunnel usage stats |

### `/fetch` request body

```json
{
  "url": "https://example.com",
  "method": "GET",
  "headers": { "Accept": "text/html" },
  "timeout": 20,
  "max_attempts": 10,
  "pool_limit": 50,
  "min_score": 0.4,
  "allow_redirects": true,
  "session_id": "user-1"
}
```

### Authentication

```bash
# API key (X-API-Key header)
venv\Scripts\python Proxy-api.py --api-key MY_API_KEY
curl -H "X-API-Key: MY_API_KEY" http://127.0.0.1:1712/status

# Tunnel auth (Basic auth on the proxy tunnel)
venv\Scripts\python Proxy-api.py --tunnel-api-key MY_PROXY_KEY
# Use: http://proxy:MY_PROXY_KEY@127.0.0.1:1909
```

---

## Configuration

All CLI flags for `Proxy-api.py`:

| Flag | Default | Description |
| --- | --- | --- |
| `--host` | `127.0.0.1` | API bind host |
| `--port` | `1712` | API bind port |
| `--tunnel-host` | `127.0.0.1` | Tunnel bind host |
| `--tunnel-port` | `1909` | Tunnel bind port |
| `--max-concurrent` | `120` | Source fetch and validation concurrency |
| `--fetch-timeout` | `8.0` | Source download timeout |
| `--verify-timeout` | `8.0` | Proxy validation timeout |
| `--request-timeout` | `20.0` | Target request timeout |
| `--request-concurrency` | `200` | Concurrent outbound target requests |
| `--update-interval` | `120.0` | Seconds between source refresh cycles |
| `--verify-interval` | `60.0` | Seconds between active proxy re-checks |
| `--max-candidates` | `1000` | Max candidates per source cycle |
| `--min-success-rate` | `0.35` | Drop proxies below this success rate |
| `--max-failures` | `3` | Max consecutive failures before removal |
| `--stale-after` | `1800` | Remove proxies with no success for this many seconds |
| `--warmup` | off | Build pool before accepting traffic |
| `--api-key` | — | REST API auth key (required) |
| `--tunnel-api-key` | — | Tunnel auth password |
| `--tunnel-auth-user` | `proxy` | Tunnel auth username |
| `--rotate-ua` | on | Rotate User-Agent headers |
| `--log-requests` | off | Log each API request to stdout |

---

## Optional browser helper

`stealth_browser.py` provides browser-level anti-detection on top of the proxy tunnel. It auto-selects the best available engine (CloakBrowser, Camoufox, or Playwright).

```bash
# Install optional browser dependencies
venv\Scripts\pip install -r requirements-browser.txt
venv\Scripts\python -m cloakbrowser install
venv\Scripts\python -m camoufox fetch
venv\Scripts\playwright install chromium

# Run a scrape through the local proxy tunnel
venv\Scripts\python stealth_browser.py https://httpbin.org/ip --engine auto
```

```python
import asyncio
from stealth_browser import scrape_url

result = asyncio.run(scrape_url("https://httpbin.org/ip"))
print(result["status"])
```

---

## Project layout

```
Proxy_Generation/
├── Proxy-api.py                          # REST API service + HTTP proxy tunnel
├── proxy_core.py                         # Collection, validation, scoring, active pool
├── Live-proxies.py                       # Live terminal monitor (rich TUI)
├── stealth_browser.py                    # Optional browser stealth helper
├── Proxy-harvester.py                    # CLI harvester (collect + verify only)
├── Test-proxy.py                         # Proxy testing utility
├── requirements.txt                      # Core Python dependencies
├── Setup-Authenticated-Proxy-Service.bat # First-time setup launcher
├── Start-Live-Proxies.bat                # One-click service launcher
└── output/                               # Timestamped session output folders
    └── api_YYYY-MM-DD-HH-MM-SS/
        ├── active_proxies.json            # Active proxy pool snapshot
        └── session_info.json             # Session metadata
```

---

## Limitations

- Free public proxies are inherently unstable — reliability cannot match paid providers.
- Most free proxies are datacenter IPs; some target sites may still block them.
- Browser fingerprint handling (Canvas, WebGL, etc.) requires the optional `stealth_browser.py` — the proxy tunnel alone does not modify browser fingerprints.
- The service is designed for local use; exposing it beyond localhost requires proper authentication.

---

## License

See LICENSE.
