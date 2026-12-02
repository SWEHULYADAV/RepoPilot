# OpenCode Zen Free Tier — Failure Modes & Error Taxonomy

## 1. HTTP Status Codes and Error Bodies

### Takeaway
The Zen free tier returns a well-defined set of HTTP status codes and JSON error bodies that map to distinct failure categories: 429 for quota/rate limits, 400 for model unavailability, 401 for auth/UA gating, 500/502/503/524 for upstream/gateway failures. Each has a recognizable `error.type` field in the JSON body.

### Cited Findings

**HTTP 429 — Free Usage Limit / Rate Limiting**
- Body: `{"type":"error","error":{"type":"FreeUsageLimitError","message":"Error from provider (Console): Rate limit exceeded. Please try again later."}}` — [Source](https://github.com/anomalyco/opencode/issues/42074)
- Body variant: `{"type":"error","error":{"type":"FreeUsageLimitError","message":"Rate limit exceeded. Please try again later."}}` — [Source](https://github.com/anomalyco/opencode/issues/33495)
- Includes `Retry-After` header pointing to next UTC midnight (00:00 UTC) — [Source](https://github.com/anomalyco/opencode/issues/42977)
- Client-side message: "Free usage exceeded, subscribe to Go" — [Source](https://github.com/anomalyco/opencode/issues/45324)
- The 429 is thrown by the Zen IP rate limiter (`ipRateLimiter.ts`) before billing/account state is checked — [Source](https://github.com/anomalyco/opencode/issues/33318)

**HTTP 429 — User-Agent Gating (Anti-Abuse)**
- Non-opencode User-Agent clients get 429 `FreeUsageLimitError` even with valid `Authorization: Bearer public` — [Source](https://github.com/anomalyco/opencode/issues/42500)
- Only `User-Agent: opencode/` unlocks free capacity; `x-opencode-client` and `x-opencode-version` headers do NOT — [Source](https://github.com/anomalyco/opencode/issues/42074)
- This is an intentional anti-abuse gate by the upstream "Console" inference provider — [Source](https://github.com/anomalyco/opencode/issues/42074)

**HTTP 400 — Model Unavailable / Retired**
- Body: `{"error":{"type":"server_error","message":"Error from provider (Console): Upstream request failed: Model is unavailable."}}` — [Source](https://github.com/anomalyco/opencode/issues/43829)
- Body: `{"type":"error","error":{"type":"ModelError","message":"Model x-preview-f-free is not supported"}}` (HTTP 401 for retired models) — [Source](https://github.com/apache/maka/issues/4214)
- Body: `{"type":"error","error":{"type":"ModelError","message":"Model deepseek-chat is not supported"}}` (HTTP 401) — [Source](https://github.com/anomalyco/opencode/issues/41211)

**HTTP 401 — Auth / Account Blocked**
- Body: `{"type":"error","error":{"type":"AuthError","message":"Request blocked by upstream provider."}}` — [Source](https://github.com/anomalyco/opencode/issues/39827)
- Affects ALL models (paid + free) when the Zen gateway/billing layer blocks the account — [Source](https://github.com/anomalyco/opencode/issues/39827)

**HTTP 500 — Internal Server Error**
- Body: `{"type":"error","error":{"type":"error","message":"Internal server error"}}` — [Source](https://github.com/sst/opencode/blob/47f33329/packages/console/app/src/routes/zen/util/handler.ts)
- Generic catch-all for unhandled exceptions in the Zen handler — [Source](https://github.com/sst/opencode/blob/47f33329/packages/console/app/src/routes/zen/util/handler.ts)

**HTTP 502 — Bad Gateway**
- Cloudflare 524 HTML error page when upstream takes >120s — [Source](https://github.com/anomalyco/opencode/issues/36889)
- Body: `{"error":{"message":"Inference is temporarily unavailable"}}` (503) — [Source](https://github.com/anomalyco/opencode/issues/36889)

**HTTP 503 — Service Unavailable**
- Body: `{"error":{"message":"Inference is temporarily unavailable"}}` — [Source](https://github.com/anomalyco/opencode/issues/34903)
- Body: `{"error":{"type":"server_error","message":"Error from provider (Console Go): Upstream request failed: Endpoint is unavailable."}}` — [Source](https://github.com/anomalyco/opencode/issues/42750)

**Stream Error Chunks (SSE)**
- `{"type":"error","error":{"type":"server_error","code":"rate_limit_exceeded","message":"The model was unable to complete inference due to an internal error."}}` — [Source](https://github.com/anomalyco/opencode/issues/1712)
- `{"type":"error","error":{"type":"service_unavailable_error","code":"server_is_overloaded","message":"Our servers are currently overloaded. Please try again later."}}` — [Source](https://github.com/anomalyco/opencode/issues/25884)
- `{"type":"overloaded_error","message":"Overloaded"}` (Anthropic-style) — [Source](https://github.com/anomalyco/opencode/issues/20384)

### Inferences
- The `error.type` field in the JSON body is the primary discriminator: `FreeUsageLimitError` = quota, `ModelError` = model retired/unsupported, `AuthError` = account blocked, `server_error` = upstream failure, `rate_limit_exceeded` = throttling.
- HTTP status alone is insufficient — 429 can mean daily quota OR UA gating; 400 can mean model retired OR model never existed.

### Gaps
- No official documentation of the complete error taxonomy exists; all findings are reverse-engineered from GitHub issues and source code.

---

## 2. ProviderModelNotFoundError — Meaning and Causes

### Takeaway
`ProviderModelNotFoundError` is a **client-side** error thrown by OpenCode's model resolution layer BEFORE any HTTP request is sent. It means the model ID is not in OpenCode's local model registry (sourced from models.dev). It is NOT a server-side error from the Zen endpoint. The model ID may be perfectly valid on the Zen API but missing from the client's cached registry.

### Cited Findings
- Error structure: `ProviderModelNotFoundError: { providerID: "opencode", modelID: "jev-1.13-free", suggestions?: [] }` — [Source](https://github.com/sst/opencode/blob/e23586af/packages/opencode/src/cli/error.ts)
- Thrown at `SessionPrompt.getModel()` during model resolution, before any provider API call — [Source](https://github.com/anomalyco/opencode/issues/31141)
- Root cause: model not in `models.dev/api.json` snapshot that OpenCode uses as its model registry — [Source](https://github.com/anomalyco/opencode/issues/916)
- Race condition: `Provider.state()` resolves from bundled snapshot before background `ModelsDev.refresh()` completes — [Source](https://github.com/anomalyco/opencode/issues/8587)
- Deprecated models are filtered from `opencode models` output even if still served by Zen API — [Source](https://github.com/code-yeongyu/oh-my-openagent/issues/1994)
- The error message format: `Model not found: opencode/jev-1.13-free` with optional `Did you mean:` suggestions — [Source](https://github.com/sst/opencode/blob/e23586af/packages/opencode/src/cli/error.ts)

### Inferences
- `ProviderModelNotFoundError` for `opencode/jev-1.13-free` means the client's local model registry doesn't have that model ID — it's a client-side configuration/cache issue, NOT a Zen endpoint outage.
- The Zen API at `https://opencode.ai/zen/v1/models` may still list and serve the model fine.
- Fix: run `opencode models --refresh` to update the local cache from models.dev.
- This error is categorically different from server-side errors (429/400/500) — it never leaves the client.

### Gaps
- The exact conditions under which models.dev adds/removes models from the opencode provider are not publicly documented.

---

## 3. Known Causes of Failure

### Takeaway
There are five distinct failure categories: (a) daily quota exhaustion, (b) per-IP rate limiting, (c) upstream provider outages, (d) model deprecation/retirement, (e) User-Agent gating. Each has different signatures and recovery patterns.

### Cited Findings

**(a) Daily Quota Exhaustion (FreeUsageLimitError)**
- ~200 requests/day is the commonly cited limit, but measured actual is 450-766 requests/day — [Source](https://blog.chuanxilu.net/en/posts/2026/08/opencode-zen-go-misconceptions/)
- Quota resets at UTC 0:00 — [Source](https://blog.chuanxilu.net/en/posts/2026/08/opencode-zen-go-misconceptions/)
- Short-term rate cap: ~250 requests/hour triggers throttling before daily cap — [Source](https://blog.chuanxilu.net/en/posts/2026/08/opencode-zen-go-misconceptions/)
- Shared IP pools (CGNAT, corporate networks) can exhaust quota before the user makes any requests — [Source](https://github.com/anomalyco/opencode/issues/42765)
- Paid Zen balance does NOT bypass the free usage cap on free models — [Source](https://github.com/anomalyco/opencode/issues/33495)

**(b) Per-IP Rate Limiting**
- IP-based rate limiter in `ipRateLimiter.ts` tracks anonymous usage per IP — [Source](https://github.com/anomalyco/opencode/issues/33318)
- Changing IP does NOT reset the limit (it's account-based in some cases) — [Source](https://github.com/anomalyco/opencode/issues/33495)
- Some users report 429 persisting for 10+ days on specific models while others work — [Source](https://github.com/anomalyco/opencode/issues/42977)

**(c) Upstream Provider Outages**
- Fireworks (IFAIK) used for Kimi K2.5 on Zen has ~50% reliability per OpenRouter metrics — [Source](https://github.com/anomalyco/opencode/issues/13318)
- Moonshot upstream accounts run out of credits, causing 429 for all Go subscribers — [Source](https://github.com/anomalyco/opencode/issues/29912)
- DeepSeek backend overload causes Cloudflare 524 timeouts (120s proxy read timeout) — [Source](https://github.com/anomalyco/opencode/issues/36889)
- "Endpoint is unavailable" errors from upstream providers (Ox Alpha, Muse Spark) — [Source](https://github.com/anomalyco/opencode/issues/42750)
- Upstream provider accounts are shared pooled accounts — when depleted, all users get 429 — [Source](https://github.com/anomalyco/opencode/issues/29912)

**(d) Model Deprecation/Retirement**
- DeepSeek V4 Flash Free promotion ended; model deprecated — [Source](https://github.com/anomalyco/opencode/issues/43829)
- Ox Alpha Free (`x-preview-f-free`) retired upstream; returns 401 — [Source](https://github.com/apache/maka/issues/4214)
- Kimi K2.5 Free deprecated on models.dev but still served by Zen API (inconsistency) — [Source](https://github.com/code-yeongyu/oh-my-opencode/issues/1994)
- Models are marked `deprecated` in models.dev catalog, causing client-side filtering — [Source](https://github.com/code-yeongyu/oh-my-opencode/issues/1994)

**(e) User-Agent Gating**
- Free tier only serves requests with `User-Agent: opencode/` — [Source](https://github.com/anomalyco/opencode/issues/42500)
- Any other UA gets 429 `FreeUsageLimitError` — [Source](https://github.com/anomalyco/opencode/issues/42074)
- This is intentional anti-abuse, not a bug — [Source](https://github.com/anomalyco/opencode/issues/42074)

### Inferences
- The most common failure mode is (a) daily quota exhaustion, which is transient and resets at UTC midnight.
- The most persistent failure mode is (c) upstream provider outages, which can last hours to days and are outside user control.
- Model deprecation (d) is permanent — the model will not come back.
- UA gating (e) only affects non-opencode clients (curl, Cline, Roo Code, etc.).

### Gaps
- No official documentation of rate limit numbers, reset times, or quota sizes.
- The exact upstream provider mapping (which model → which provider) is not public.

---

## 4. Outage Duration, Status Page, and Health Endpoint

### Takeaway
There is NO official status page for OpenCode Zen. Outages are tracked via GitHub issues and community reports. Transient outages typically last 6-12 minutes (Cloudflare 524 cycle) to several hours. Persistent outages (upstream account depletion) can last days.

### Cited Findings
- No official status page exists; users request `status.opencode.ai` — [Source](https://github.com/anomalyco/opencode/issues/36889)
- Cloudflare 524 timeout cycle: 6-12 minutes per outage, repeating — [Source](https://github.com/anomalyco/opencode/issues/36889)
- Go service outages: multi-hour to multi-day — [Source](https://github.com/anomalyco/opencode/issues/32215)
- FreeUsageLimitError persisting 10+ days on specific models — [Source](https://github.com/anomalyco/opencode/issues/42977)
- "Request blocked by upstream provider" affecting all models for days — [Source](https://github.com/anomalyco/opencode/issues/39827)
- Health endpoint exists for the local OpenCode server (`/api/health`) but NOT for the Zen remote endpoint — [Source](https://opencode.ai/v2/docs/api/health/v2-health-get)
- `GET https://opencode.ai/zen/v1/models` can be used as a de facto health check (returns 200 when endpoint is up) — [Source](https://github.com/anomalyco/opencode/issues/42977)

### Inferences
- Best available health check: `curl https://opencode.ai/zen/v1/models` — if 200, endpoint is up; if 429/500/503, there's an issue.
- Transient upstream outages (Cloudflare 524) are self-healing within minutes.
- Account-level blocks (AuthError) and upstream account depletion are the longest-lasting outages (days).
- The `Retry-After` header on 429 responses is the best signal for when to retry.

### Gaps
- No SLA or uptime guarantee for the free tier.
- No official incident communication channel (Discord mentioned but unresponsive per some reports).

---

## 5. Model List Rotation and Changes

### Takeaway
The free tier model list rotates frequently — models are added and removed on a "limited time" basis. The list has changed significantly from June 2026 to September 2026. Deprecated models are hidden from the picker but may still be served by the API, creating inconsistency.

### Cited Findings
- June 2026 free list: Nemotron 3 Super, MiniMax M2.5, Qwen3.6 Plus — [Source](https://blog.chuanxilu.net/en/posts/2026/08/opencode-zen-go-misconceptions/)
- August 2026 free list: rotated to different set including Ox Alpha Free, Muse Spark 1.2 — [Source](https://blog.chuanxilu.net/en/posts/2026/08/opencode-zen-go-misconceptions/)
- DeepSeek V4 Flash Free removed when promotion ended — [Source](https://github.com/anomalyco/opencode/issues/43829)
- Kimi K2.5 Free deprecated on models.dev but still served by Zen API — [Source](https://github.com/code-yeongyu/oh-my-opencode/issues/1994)
- `GET /zen/v1/models` still lists deprecated models (not a health filter) — [Source](https://github.com/apache/maka/issues/3409)
- Models can be disabled in Zen dashboard but gateway doesn't enforce it — [Source](https://github.com/anomalyco/opencode/issues/41697)
- New free models added: Ox Alpha Free, Muse Spark 1.2 Contributor Free, Jev 1.13 Free — [Source](https://opencode.ai/docs/zen/)
- Deprecated models list (official): GPT 5.2 Codex, Claude Opus 4.1, Gemini 3 Pro, Kimi K2.5, etc. — [Source](https://opencode.ai/docs/zen/)

### Inferences
- The free tier is a "limited time trial" — models come and go without notice.
- The `models.dev` catalog and the live Zen API can be out of sync (deprecated models still served).
- Client-side filtering of deprecated models means a model can "disappear" from the picker while still being API-accessible.
- The free tier is shrinking over time as promotions end.

### Gaps
- No advance notice or changelog for model additions/removals.
- No API to subscribe to model list changes.

---

## Distinguishing Failure Modes (Summary Table)

| Symptom | HTTP | Error Type | Scope | Duration | User Action |
|---------|------|------------|-------|----------|-------------|
| Daily quota exceeded | 429 | FreeUsageLimitError | All free models | Resets at UTC 0:00 | Wait or use paid model |
| UA gating | 429 | FreeUsageLimitError | Non-opencode clients | Immediate | Set `User-Agent: opencode/` |
| Model retired | 400/401 | ModelError | Single model | Permanent | Switch model |
| Upstream outage | 502/503/524 | server_error | Single/all models | 6 min–hours | Retry with backoff |
| Account blocked | 401 | AuthError | All models | Days | Contact support |
| Client cache stale | N/A | ProviderModelNotFoundError | Single model | Until refresh | `opencode models --refresh` |
| Per-IP rate limit | 429 | FreeUsageLimitError | Shared IP users | Hours | Wait or change network |

---

## Key Source Files (OpenCode codebase)

- `packages/console/app/src/routes/zen/util/handler.ts` — Zen API error handling, status code mapping — [Source](https://github.com/sst/opencode/blob/47f33329/packages/console/app/src/routes/zen/util/handler.ts)
- `packages/console/app/src/routes/zen/util/ipRateLimiter.ts` — IP-based rate limiting — [Source](https://github.com/anomalyco/opencode/issues/33318)
- `packages/opencode/src/session/retry.ts` — Client-side retry logic, error classification — [Source](https://github.com/anomalyco/opencode/blob/411eff73/packages/opencode/src/session/retry.ts)
- `packages/opencode/src/cli/error.ts` — ProviderModelNotFoundError formatting — [Source](https://github.com/sst/opencode/blob/e23586af/packages/opencode/src/cli/error.ts)
- `packages/app/src/utils/server-errors.ts` — Server-side error types — [Source](https://github.com/sst/opencode/blob/846d5481/packages/app/src/utils/server-errors.ts)
