# BrowserCode / OpenCode Zen Free Tier — Upstream Research

## What is BrowserCode (bcode.exe) and what is its relationship to OpenCode / opencode.ai? Who makes it?

### Takeaway
BrowserCode (bcode) is a browser-native coding agent built by Browser Use (browser-use/browsercode on GitHub). It is a fork of OpenCode (anomalyco/opencode) with an added browser-automation primitive. OpenCode is made by Anomaly (anomalyco). BrowserCode is not affiliated with the OpenCode team.

### Cited Findings
- BrowserCode is "a fork of OpenCode with a vendored TypeScript port of Browser Harness" that adds a `browser_execute(code)` tool for driving Chrome via CDP — [GitHub: browser-use/browsercode README](https://github.com/browser-use/browsercode)
- OpenCode is an open-source AI coding agent by Anomaly (anomalyco/opencode on GitHub) — [GitHub: anomalyco/opencode](https://github.com/anomalyco/opencode)
- "BrowserCode is not affiliated with the OpenCode team" — [way.space/tool/browsercode](https://way.space/tool/browsercode)
- BrowserCode supports "any model you can reach with an API key, plus every provider OpenCode supports" — [GitHub: browser-use/browsercode README](https://github.com/browser-use/browsercode)
- BrowserCode was created 2026-04-21 and has ~646 stars, 14 open issues — [GitHub: browser-use/browsercode](https://github.com/browser-use/browsercode)
- BrowserCode syncs upstream OpenCode releases regularly (e.g. v1.14.25, v1.14.26, v1.14.31, v1.14.39, v1.15.13, v1.17.8) — [GitHub: browser-use/browsercode UPSTREAM.md](https://github.com/browser-use/browsercode/blob/v0.1.9-rc1/UPSTREAM.md)

### Inferences
- BrowserCode inherits OpenCode's Zen provider integration, meaning it depends on the same `opencode.ai/zen/v1` endpoints for free-tier model access.
- Because BrowserCode is a fork, it may lag behind upstream OpenCode fixes for Zen-related issues.

### Gaps
- No BrowserCode-specific documentation on how it handles Zen free-tier failures differently from OpenCode.

---

## What is the "zen" endpoint and how does the free tier authenticate/rate-limit?

### Takeaway
The Zen endpoint (`https://opencode.ai/zen/v1`) is OpenCode's managed model gateway. The free tier historically required no authentication (keyless access with a `public` bearer token), but as of September 2026 a server-side gatekeeper was added requiring an empty `Authorization: Bearer` header plus an `x-session-id` header. Rate limits are enforced via a daily quota (measured at ~450–766 requests/day) with a short-term frequency cap (~250 req/hour).

### Cited Findings
- Zen is "a curated set of reliable optimized models for coding agents" provided by the OpenCode team — [opencode.ai/zen](https://opencode.ai/zen)
- Free-tier access historically required no API key — "It's completely optional and you don't need to use it to use OpenCode" — [opencode.ai/docs/zen](https://opencode.ai/docs/zen/)
- The upstream client sends the literal bearer token `public` for keyless free-tier access — [GitHub: lemoncrow zen.py](https://github.com/lemoncrow-lab/lemoncrow/blob/81628d7e/src/lemoncrow/core/capabilities/providers/zen.py)
- As of 2026-09, free-tier access requires: (1) an empty `Authorization: Bearer` header, and (2) an `x-session-id` header — without it, Zen rejects with `MissingSessionID: OpenCode's free tier can only be used in OpenCode` — [npm: pi-opencode-zen](https://registry.npmjs.org/pi-opencode-zen/-/pi-opencode-zen-.tgz)
- A September 19, 2026 gatekeeper added three conditions: `stream: true`, tool declarations including `shell`/`bash` and `read`, and client identification headers (`User-Agent: opencode/1.18.31`, `x-opencode-client: cli`, session ID matching `^ses_[0-9a-f]{12}[0-9A-Za-z]{14}$`) — [PyPI: opencode-zen-adapter](https://pypi.org/project/opencode-zen-adapter/)
- OpenCode source code sends `x-opencode-session`, `x-opencode-request`, `x-opencode-client`, and `x-opencode-project` headers for opencode providers — [GitHub: anomalyco/opencode request.ts](https://github.com/anomalyco/opencode/blob/846d5481/packages/opencode/src/session/llm/request.ts)
- Measured rate limits: ~450–766 requests/day (mean 605), quota resets at UTC 0:00, plus a short-term frequency cap (~250 req/hour) — [blog.chuanxilu.net](https://blog.chuanxilu.net/en/posts/2026/08/opencode-zen-go-misconceptions/)
- The "200 requests per 5 hours" figure cited on HN is a community-reported guideline, not officially documented — [Hacker News](https://news.ycombinator.com/item?id=48978528)
- Free tier has a 200K context window limit and no vision support — [blog.chuanxilu.net](https://blog.chuanxilu.net/en/posts/2026/08/opencode-zen-go-misconceptions/)

### Inferences
- The authentication mechanism has changed over time (keyless → session-id gatekeeper → full client-identification gatekeeper), indicating the free tier is actively managed and can be restricted without notice.
- The September 2026 gatekeeper effectively locks out third-party clients that don't mimic OpenCode's exact headers, which could affect BrowserCode if it doesn't send the required headers.

### Gaps
- It is unclear whether BrowserCode sends the exact headers required by the September 2026 gatekeeper (`x-opencode-client: cli`, specific User-Agent, session ID format).
- No official documentation from OpenCode on the exact rate-limit numbers; all figures are community-measured.

---

## What models does the free tier offer (the "-free" suffixed ids)?

### Takeaway
The free tier offers a rotating set of "-free" suffixed models. As of late 2026, the catalog includes deepseek-v4-flash-free, mimo-v2.5-free, nemotron-3-ultra-free, nemotron-3.5-lightning-free, big-pickle, space-bunny-free, longcat-2.5-preview-free, ling-3.0-flash-fin-free, muse-spark-1.3-contributor-free, jev-1.13-free, and others. The list changes frequently.

### Cited Findings
- Current free models (as of Sept 2026): Big Pickle, Space Bunny Free, LongCat 2.5 Preview Free, MiMo-V2.6-Flash Free, MiMo-V2.5 Free, Ling 3.0 Flash Fin Free, Nemotron 3 Ultra Free, Nemotron 3.5 Lightning Free, Muse Spark 1.3 Contributor Free, Jev 1.13 Free — [opencode.ai/docs/zen](https://opencode.ai/docs/zen/)
- DeepSeek V4 Flash Free (`deepseek-v4-flash-free`) is on the `/chat/completions` endpoint — [GitHub: anomalyco/opencode zen.mdx](https://github.com/anomalyco/opencode/blob/dev/packages/web/src/content/docs/zen.mdx)
- The free list rotates: "in June it was Nemotron 3 Super, MiniMax M2.5, Qwen3.6 Plus. By August the official list had rotated to a different set" — [blog.chuanxilu.net](https://blog.chuanxilu.net/en/posts/2026/08/opencode-zen-go-misconceptions/)
- All free models are documented as "available on OpenCode for a limited time" — [opencode.ai/docs/zen](https://opencode.ai/docs/zen/)
- Free models have a 200K context window (vs 1M for paid Go tier) and no vision — [blog.chuanxilu.net](https://blog.chuanxilu.net/en/posts/2026/08/opencode-zen-go-misconceptions/)
- Some free models use zero-retention providers (Space Bunny, LongCat); others may use data for model improvement (Big Pickle, MiMo, Ling) — [opencode.ai/docs/zen](https://opencode.ai/docs/zen/)
- The full model list is available at `https://opencode.ai/zen/v1/models` — [opencode.ai/docs/zen](https://opencode.ai/docs/zen/)

### Inferences
- The free model catalog is not stable — models are added and removed without notice, making it unsuitable as a production dependency.
- DeepSeek V4 Flash Free is widely considered the most reliable free coding model, but it has also experienced outages.

### Gaps
- No SLA or guarantee of any specific model remaining available.

---

## Are there known upstream issues, outages, or reliability problems with the free tier?

### Takeaway
Yes — there are extensive, well-documented reliability problems with the Zen free tier. GitHub issues show frequent intermittent failures (502/503 errors, "Upstream request failed: Endpoint is unavailable", silent hangs, connection resets), model-specific outages, and persistent rate-limit blocks. These issues are ongoing as of late 2026.

### Cited Findings
- **Issue #41236**: "Free models connection frequently unstable (upstream failures/timeouts)" — daily intermittent failures across deepseek-v4-flash-free, longcat-2.0-free, nemotron-3-ultra-free; errors include `Upstream request failed`, connection resets, TLS timeouts, silent 60s+ stalls — [GitHub: anomalyco/opencode#41236](https://github.com/anomalyco/opencode/issues/41236)
- **Issue #44044**: "Managed gateway kills turns mid-stream: intermittent 503s + silent hangs" — 36 dead turns over 2 months, burst pattern across sessions indicating provider capacity episodes — [GitHub: anomalyco/opencode#44044](https://github.com/anomalyco/opencode/issues/44044)
- **Issue #45076**: "Intermittent 'Upstream request failed: Endpoint is unavailable'" on x-preview-f-free and muse-spark-1.2-free — fails with retry countdown, succeeds after 2–5 retries — [GitHub: anomalyco/opencode#45076](https://github.com/anomalyco/opencode/issues/45076)
- **Issue #44300**: x-preview-f-free fails 100% for any request containing tools since 2026-08-23 — [GitHub: anomalyco/opencode#44300](https://github.com/anomalyco/opencode/issues/44300)
- **Issue #42977**: deepseek-v4-flash-free returns 429 FreeUsageLimitError for 10+ days, even for minimal requests, while other free models work — [GitHub: anomalyco/opencode#42977](https://github.com/anomalyco/opencode/issues/42977)
- **Issue #38028**: hy3-free and nemotron-3-ultra-free failing while deepseek-v4-flash-free works — [GitHub: anomalyco/opencode#38028](https://github.com/anomalyco/opencode/issues/38028)
- **Issue #35163**: Bad Gateway 502 on OpenCode Go/Zen — Cloudflare 524 errors, "Insufficient Balance" errors suggesting upstream provider account issues — [GitHub: anomalyco/opencode#35163](https://github.com/anomalyco/opencode/issues/35163)
- **Issue #33495**: Paid users with $20 balance still hit 200-request free usage cap — [GitHub: anomalyco/opencode#33495](https://github.com/anomalyco/opencode/issues/33495)
- **Issue #36889**: "OpenCode Go service frequent intermittent outages (HTTP 503 / Cloudflare 524)" — [GitHub: anomalyco/opencode#36889](https://github.com/anomalyco/opencode/issues/36889)
- **Issue #44885**: x-preview-f-free fails 100% from one project directory while sibling directories pass — [GitHub: anomalyco/opencode#44885](https://github.com/anomalyco/opencode/issues/44885)
- Community analysis: "The free-tier lineup is not a stable dependency. Treat any `:free` model ID the way you'd treat an unpinned dependency version in production" — [bubble.ro](https://bubble.ro/2026/08/29/opencode-and-the-free-cheap-model-trap/)
- Reddit: "Lots of people saying the free limit is reduced and hitting weird rate limit errors" — [r/opencode](https://www.reddit.com/r/opencode/comments/1vmrok1/i_think_that_compaction_bug_free_limit/)
- HN: "Less than 6 months ago there were a ton of options but the current free choices are very limited in number and usability. They run out way too quickly" — [Hacker News](https://news.ycombinator.com/item?id=48978528)

### Inferences
- The free tier is widely recognized as flaky by the community. Intermittent 502/503 errors, silent hangs, and model-specific outages are common and ongoing.
- The burst pattern of failures across multiple sessions suggests upstream capacity issues rather than client-side problems.
- Retrying usually works, but mid-session drops are disruptive and there is no automatic fallback.
- The September 2026 gatekeeper change (requiring specific headers) may further restrict access for non-OpenCode clients.

### Gaps
- No official status page or uptime dashboard for Zen was found.
- No official acknowledgment from the OpenCode team that the free tier is systematically unreliable (though issues are acknowledged individually).

---

## Is the free tier documented as best-effort / unsupported / subject to change?

### Takeaway
Yes — the free tier is explicitly documented as "available for a limited time" with no SLA. The Terms of Service state that services may be suspended or discontinued at any time. The free model list rotates without notice, and the authentication mechanism has changed multiple times without warning.

### Cited Findings
- All free models are documented as "available on OpenCode for a limited time. The team is using this time to collect feedback and improve the model" — [opencode.ai/docs/zen](https://opencode.ai/docs/zen/)
- "The free tier is genuinely free. It is also a limited-time trial tier, not a permanent service offering" — [blog.chuanxilu.net](https://blog.chuanxilu.net/en/posts/2026/08/opencode-zen-go-misconceptions/)
- Terms of Service: "We may suspend or discontinue any part of the Services, or we may introduce new features or impose limits on certain features or restrict access to parts or all of the Services" — [opencode.ai Terms of Service](https://opencode.ai/uk/legal/terms-of-service)
- The free model list rotates without notice: "Free models get pulled, repriced, or folded into paid tiers without notice" — [bubble.ro](https://bubble.ro/2026/08/29/opencode-and-the-free-cheap-model-trap/)
- The authentication mechanism changed in September 2026 (adding x-session-id and client-identification requirements) without prior announcement — [PyPI: opencode-zen-adapter](https://pypi.org/project/opencode-zen-adapter/)
- No official documentation of rate-limit numbers or reset policies — limits are only discoverable through community testing — [GitHub: anomalyco/opencode#42977](https://github.com/anomalyco/opencode/issues/42977)
- OpenCode's paid Go subscription ($10/month) is positioned as the reliable alternative: "OpenCode Go is a low cost $10/month subscription that gives you reliable access to popular open coding models" — [opencode.ai/docs/go](https://opencode.ai/docs/go/)

### Inferences
- The free tier is explicitly a trial/feedback-collection mechanism, not a production service.
- Users should expect: intermittent outages, rotating model availability, changing authentication requirements, and no SLA.
- The paid Go subscription is the officially recommended path for reliable access.

### Gaps
- No explicit "best-effort" or "unsupported" label in the Zen documentation itself (the language is "limited time" and "collect feedback").
- No official deprecation timeline for any specific free model.
