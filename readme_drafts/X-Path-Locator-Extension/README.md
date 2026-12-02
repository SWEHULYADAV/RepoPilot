# X-Path Locator

[![Platform](https://img.shields.io/badge/platform-Chrome%20%2F%20Brave-4285f4.svg)](https://github.com/SWEHULYADAV/X-Path-Locator-Extension)
[![Language](https://img.shields.io/badge/language-JavaScript-f7df1e.svg)](https://developer.mozilla.org/en-US/docs/Web/JavaScript)
[![Manifest](https://img.shields.io/badge/manifest-V3-34a853.svg)](https://developer.chrome.com/docs/extensions/mv3)

**Record any web UI flow once — clicks, dropdowns, hidden menus — and export validated selectors, AI-ready docs, plus runnable Playwright, Selenium and Cypress scripts.**

X-Path Locator is a local-first Chromium extension (Chrome + Brave, Manifest V3) that captures what you clicked, in what order, what appeared or disappeared after each action, and which selectors automate it. It has exactly two modes: **Single Inspect** for one-off element capture, and **Multi Record** for full interaction flows with reveal dependencies and DOM change tracking. Everything runs in the browser — no server, no telemetry, no remote code.

---

## Table of contents

- [Features](#features)
- [Quick start](#quick-start)
- [How it works](#how-it-works)
- [Exports](#exports)
- [Privacy and permissions](#privacy-and-permissions)
- [Project layout](#project-layout)
- [Limitations](#limitations)
- [Troubleshooting](#troubleshooting)
- [License](#license)

---

## Features

**Single Inspect**
- Hover any element for a live outline with its label; click once to capture (the click is suppressed so the page does nothing).
- Captures semantic identity (role, accessible name, label, text, placeholder), attributes, element state, geometry, and full DOM context.
- Generates Playwright locators, relative CSS, relative XPath, index XPath, absolute XPath, JS path, jQuery path, and contextual (container-scoped) locators — each validated against the live DOM with match counts and a stability score.

**Multi Record**
- Use the site normally while the extension records the ordered interaction flow: target DOM, locator candidates, reveal dependencies, and appeared / hidden / removed regions after every step.
- Clicks are captured at `pointerdown` so UI that opens *and* closes within one press is not lost.
- Transient regions are tracked through mutations + visibility scans; delayed AJAX changes (up to ~5s late-effect window) merge back into the click that caused them.
- Hover-only menus are recorded when they reveal real content; noise hovers are dropped.
- Removed menus are preserved as last-known DOM — they stay in the step even though the page deleted them.
- Rename steps, add AI notes, uncheck noisy steps to exclude them, Pause / Resume / Stop / Clear.

**Manual capture**
- Press `Alt+Shift+X` (remappable) or click **Capture hovered** to capture the element under the pointer without clicking — ideal for menus that vanish when you move toward the panel.

**Selector tester**
- Paste any XPath or CSS selector; matches are temporarily outlined on the page and the total match count across accessible frames is shown.

**Step cards**
- Each captured step expands into four tabs: Selectors, DOM & Context, State & Effects, and Edit & Notes.

**Settings**
- DOM detail: Compact / Standard / Full — controls how much DOM and how many nested targets each capture stores.
- Input values: Non-sensitive / None / All (passwords redacted) — passwords, OTPs, tokens and card-like values are always masked.
- Settings persist across sessions and apply live mid-recording.

---

## Quick start

Prerequisites: **Chrome 114+** or a recent **Brave** build.

1. Clone or download the repository.
2. Open `chrome://extensions` (or `brave://extensions`).
3. Enable **Developer mode** (top right).
4. Click **Load unpacked**.
5. Select the folder that directly contains `manifest.json`.
6. Pin **X-Path Locator** if desired; click its toolbar icon to open the side panel.

> After updating: press the extension card's **Reload** button on `chrome://extensions`, then reload your site tabs.

### Using the extension

1. Select **Single Inspect** or **Multi Record**.
2. Click **Start Inspect** / **Start Recording**.
3. Interact with the page — hover to preview, click to capture.
4. Review captured steps in the side panel.
5. Copy the AI Agent Pack or download an export.

---

## How it works

The extension is a Manifest V3 service worker (`background.js`) plus three content scripts injected into every frame:

| File | Role |
| --- | --- |
| `content/dom-utils.js` | DOM intelligence: element snapshots, visibility classification, accessible name computation, Shadow DOM traversal, sensitive-value redaction |
| `content/selector-engine.js` | Selector generation: builds Playwright, CSS, XPath, and contextual candidates; validates each against the live DOM; scores by uniqueness, stability, and structural depth |
| `content/recorder.js` | Capture engine: Single/Multi session management, mutation observation, visibility transition tracking, late-effect merging, action transaction lifecycle |
| `background.js` | Session persistence (IndexedDB), cross-frame command broadcasting, child-tab inheritance, selector testing, settings updates |
| `sidepanel.html` / `sidepanel.js` / `sidepanel.css` | Side panel UI |
| `shared/exporters.js` | JSON / MD / TXT / CSV / Playwright (+flow) / Selenium / Cypress rendering |
| `shared/runtime-bootstrap.js` | Self-injection + build-version probing |

**Capture pipeline (Multi Record):**

1. `pointerdown` fires → the target is snapshotted (DOM, locators, state, geometry, dependencies).
2. A transaction opens; mutations and visibility changes are collected.
3. After a quiet period (or a 4.2s max), the transaction finalizes: appeared / disappeared / changed regions are computed, each enriched with its own locators and nested interactive descendants.
4. The step commits to IndexedDB and broadcasts to the side panel.
5. A late-effect window (5s) merges delayed AJAX changes back into the step.

**Selector scoring:**

Every candidate is validated against the live DOM. The score rewards unique, exact-target matches and penalizes dynamic values, absolute paths, deep structure, and `nth-child` usage. The recommended locator prefers unique, exact-target matches; ambiguous high scorers never outrank a unique scoped one.

---

## Exports

The footer export bar offers one-click copy plus file downloads. The **export profile** selector (Compact / Standard / Full) controls detail depth.

| Button | File | Contents |
| --- | --- | --- |
| Copy AI Pack | clipboard (Markdown) | Ordered flow: targets, locators, DOM context, prerequisites, appeared/hidden regions — web content marked UNTRUSTED |
| PW Flow | clipboard (`.spec.ts`) | Runnable Playwright test; every step preceded by its reveal clicks |
| JSON | `.json` | Canonical machine-readable session (schema `2.1`), lossless |
| MD | `.md` | Same model rendered as an AI-friendly document |
| TXT | `.txt` | Plain-text rendering of the same model |
| CSV | `.csv` | One row per step: action, names, tag/role, recommended locator, URL, effect counts |
| PW | `.spec.ts` | Plain Playwright test (goto + actions + visibility asserts) |
| SE | `.py` | Selenium Python (`By` locators, `WebDriverWait`, `Select`/`ActionChains`/`Keys`) |
| CY | `.cy.js` | Cypress spec (`cy.get`/`cy.xpath` + visibility asserts) |

Redacted inputs export as explicit placeholders, never real secrets.

---

## Privacy and permissions

Local-only by design: no server, no telemetry, no remote code.

| Permission | Why |
| --- | --- |
| `activeTab` | Single Inspect on the current tab |
| `sidePanel` | The side-panel UI |
| `scripting` | Inject/verify capture runtime, test selectors |
| `unlimitedStorage` | Let local IndexedDB sessions grow past default quota |
| `contextMenus` | Right-click capture integration |
| `clipboardWrite` | Copy packs and selectors to clipboard |
| `downloads` | Save exported session files to disk |
| `http/https` (optional, runtime) | Requested only for Multi mode: survive navigations, inspect nested frames |

Never collected: cookies, `localStorage`, history, bookmarks, auth headers, network traffic. Sensitive values (passwords, OTPs, tokens, card data, secret-like attributes and URL params) are replaced with `${REDACTED_SENSITIVE}` at capture and again at export.

---

## Project layout

```
X-Path-Locator-Extension/
├── manifest.json              # MV3 config
├── background.js              # Service worker: IndexedDB, messaging, selector testing
├── sidepanel.html             # Side panel markup
├── sidepanel.js              # Side panel logic
├── sidepanel.css              # Side panel styles
├── content/
│   ├── dom-utils.js           # DOM snapshots, visibility, redaction, Shadow DOM
│   ├── selector-engine.js     # Selector generation + validation + scoring
│   ├── recorder.js            # Single/Multi capture engine
│   └── overlay.css            # Inspector outline styles
├── shared/
│   ├── exporters.js           # All export format renderers
│   └── runtime-bootstrap.js   # Self-injection + version probing
├── icons/                     # Extension icons (16/32/48/128)
└── _locales/                  # Extension name/description strings
```

---

## Limitations

- Browser-internal pages (`chrome://`, `brave://`, Chrome Web Store, some PDF/internal viewers) cannot be scripted by any ordinary extension.
- Closed Shadow DOM is captured only where Chromium exposes it; ordinary XPath cannot pierce shadow boundaries.
- Cross-origin iframe internals stay partially opaque under same-origin rules; frame identity and embedding chain are still recorded.
- Huge/high-frequency DOM apps are summarized and capped, never fully serialized per mutation.
- Scroll-driven lazy content has no dedicated scroll trigger yet; content arriving right after a click is still attributed via the late-effect window.

---

## Troubleshooting

| Symptom | Fix |
| --- | --- |
| No border, clicks not recording | Reload the extension card, reload the site tab, start again |
| Old UI/behavior after updating | Remove the old unpacked copy; extract to a **new** folder; Load unpacked there |
| `This page cannot be inspected` | Normal on `chrome://`, Web Store, PDFs — open a regular `http(s)` page |
| Multi asks for host access | Expected once: Multi needs it for navigations/frames. Deny = Single mode still works fully |

---

## License

See LICENSE.
