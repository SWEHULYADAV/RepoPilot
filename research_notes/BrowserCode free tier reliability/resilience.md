# LLM Client Resilience for Free-Tier Endpoints

## Retry / Backoff / Circuit-Breaker Patterns for Transient 502/503/524 Errors

### Takeaway
Use exponential backoff with full jitter for transient errors (429, 500, 502, 503, 504), respect `Retry-After` headers, and layer a circuit breaker on top that trips after ~5 consecutive dependency-level failures with a 20-30s cooldown. Never retry non-retryable errors (400, 401, 403, 404).

### Cited Findings
- AWS SDK standard retry mode implements exponential backoff with full jitter (`delay = random(0,1) × min(cap, base_delay × 2^attempt)`) and a retry quota token bucket (capacity 500) that fails fast when retries are futile — [AWS SDK Retry Behavior](https://docs.aws.amazon.com/sdkref/latest/guide/feature-retry-behavior.html)
- Full jitter is critical: without it, clients that failed at the same instant retry simultaneously, creating a "thundering herd" that re-triggers the failure — [AWS Builders' Library: Timeouts, retries, and backoff with jitter](https://aws.amazon.com/builders-library/timeouts-retries-and-backoff-with-jitter/)
- Circuit breaker pattern: CLOSED → OPEN after failure threshold (default 5), OPEN → HALF_OPEN after cooldown (default 20-30s), HALF_OPEN → CLOSED on trial success — [Portkey Blog: Retries, fallbacks, and circuit breakers in LLM apps](https://portkey.ai/blog/retries-fallbacks-and-circuit-breakers-in-llm-apps/)
- Only trip the circuit on dependency-level retryable failures (429, 502, 503, 504, timeouts, connection errors); never on client errors (400, 401, 403, 404) — [LLM Inference Resilience Patterns on AWS](https://hidekazu-konishi.com/entry/llm_inference_resilience_patterns_on_aws.html)
- Default retry status codes: [429, 500, 502, 503, 504] — [llm-circuit-breaker (npm)](https://github.com/hanzalagithub/llm-circuit-breaker/blob/master/README.md)
- Retries and circuit breakers are complementary: retries recover from blips within a call; the breaker protects the system when blips become a pattern — [Portkey Blog](https://portkey.ai/blog/retries-fallbacks-and-circuit-breakers-in-llm-apps/)
- Fallbacks are reactive (system checks primary first, adding latency); circuit breakers are proactive (stop traffic before retries exhaust) — [Portkey Blog](https://portkey.ai/blog/retries-fallbacks-and-circuit-breakers-in-llm-apps/)
- For a 60s budget with a few hundred tokens: set `max_attempts=3`, `base_delay=1s`, `max_delay=10s`, `connect_timeout=3s`, `read_timeout=30s` — [LLM Inference Resilience Patterns on AWS](https://hidekazu-konishi.com/entry/llm_inference_resilience_patterns_on_aws.html)
- Existing libraries: `llm-circuit-breaker` (Rust), `llm-circuit-breaker` (Python async), `retry-client` (Python), `llm-circuit-breaker` (npm) — [GitHub](https://github.com/MukundaKatta/llm-circuit-breaker), [GitHub](https://github.com/emilianogallardov/llm-circuit-breaker), [GitHub](https://github.com/cognitioncommons/retry-client), [GitHub](https://github.com/hanzalagithub/llm-circuit-breaker)

### Inferences
- For a single short prompt rewrite with 60s budget: 3 attempts with exponential backoff (1s, 2s, 4s) + jitter fits comfortably within the budget
- A circuit breaker with failure_threshold=5 and recovery_timeout=30s prevents hammering a down provider while allowing quick recovery detection
- The SDK retry quota (token bucket) is a narrower per-client mechanism; the application circuit breaker reasons about dependency health across many calls

### Gaps
- No specific guidance found on 524 errors (Cloudflare timeout) specifically; they should be treated as transient 5xx and retried with backoff
- No benchmark data found on optimal circuit breaker thresholds specifically for free-tier endpoints (may need empirical tuning)

---

## Caching Model Lists and Successful Responses

### Takeaway
Yes, cache both. Cache the model list with a TTL of 24-48 hours (model catalogs change infrequently). Cache successful responses with a TTL matched to content volatility: 24h for stable content, 1h for dynamic, 5min for real-time. Use exact-match caching for identical prompts; semantic caching adds complexity but can increase hit rates by 15%+.

### Cited Findings
- Prompt caching can reduce latency by 85% and input token costs by 90% for repeated prompt prefixes — [AWS Database Blog: Optimize LLM response costs and latency](https://aws.amazon.com/blogs/database/optimize-llm-response-costs-and-latency-with-effective-caching/)
- Request-response caching stores identical request-response pairs for quick retrieval without reprocessing — [AWS Database Blog](https://aws.amazon.com/blogs/database/optimize-llm-response-costs-and-latency-with-effective-caching/)
- TTL-based invalidation is a best practice; add random jitter to TTLs to avoid thundering herd on cache expiry — [AWS Database Blog](https://aws.amazon.com/blogs/database/optimize-llm-response-costs-and-latency-with-effective-caching/)
- Recommended TTL strategy: stable content 24h, dynamic content 1h, real-time data 5min — [DEV Community: 3-Layer Caching Strategy](https://dev.to/anilatambharii/how-we-cut-llm-api-costs-by-94-a-3-layer-caching-strategy-145l)
- Cache key must include all parameters that affect output: model name, temperature, stop tokens, max tokens, system prompt — [LangChain caches.py](https://github.com/langchain-ai/langchain/blob/master/libs/core/langchain_core/caches.py)
- Semantic caching (embedding-based) can add 15% hit rate on top of exact-match caching — [DEV Community](https://dev.to/anilatambharii/how-we-cut-llm-api-costs-by-94-a-3-layer-caching-strategy-145l)
- MCP specification defines `ttlMs` (freshness hint in milliseconds) and `cacheScope` ("public" or "private") for cacheable results — [MCP Caching Spec](https://modelcontextprotocol.io/specification/2026-07-28/server/utilities/caching)
- LiteLLM proxy supports in-memory, disk, Redis, and semantic caching with configurable TTL per request — [LiteLLM Caching Docs](https://docs.litellm.ai/docs/proxy/caching)
- Only implement caching if it applies to at least 60% of system calls to justify added complexity — [AWS Database Blog](https://aws.amazon.com/blogs/database/optimize-llm-response-costs-and-latency-with-effective-caching/)
- Implement guardrails to prevent caching PII or protected data; maintain context-specific cache segregation — [AWS Database Blog](https://aws.amazon.com/blogs/database/optimize-llm-response-costs-and-latency-with-effective-caching/)

### Inferences
- For a prompt-rewrite task: cache the model list for 24h (models rarely change daily); cache responses with a short TTL (1-24h) since rewrites of the same input should be similar but not identical
- A well-maintained cache can handle 20-40% of typical traffic without an API call — [prompt-engineering-patterns](https://github.com/Sayemnyc/prompt-engineering-patterns/blob/main/patterns/production/19-graceful-degradation.md)
- For a single-user tool with a few requests per session, in-memory caching with a simple dict + TTL is sufficient; no need for Redis

### Gaps
- No specific guidance found on caching model lists from free-tier endpoints specifically (most guidance is for paid APIs)
- Optimal TTL for prompt-rewrite responses depends on use case; no benchmark data found

---

## Alternative Free No-Key LLM Endpoints (2025-2026)

### Takeaway
Several viable alternatives exist for a simple prompt-rewrite fallback: Pollinations.ai (no key for basic use, OpenAI-compatible), Groq free tier (30 RPM, 14,400 RPD, requires key), Google Gemini API free tier (generous but variable limits, requires key), Cloudflare Workers AI (10,000 Neurons/day, requires account), and OpenRouter free models router (requires key, random model selection).

### Cited Findings

**Pollinations.ai**
- No API key required for basic text generation via simple GET-request URL scheme — [Free-LLM.com](https://free-llm.com/provider/pollinations-ai)
- OpenAI-compatible API at `https://gen.pollinations.ai/v1` — [Pollinations API Docs](https://open.pollinations.ai/docs)
- Free tier is non-commercial; rate limits exist but are not strictly enforced for light use — [ayautomate.com](https://www.ayautomate.com/free-models/pollinations)
- 10K weekly active devs, 1.5M daily requests, 500+ live apps — [pollinations.ai](https://pollinations.ai/)
- Supports Claude, GPT, Gemini, DeepSeek, Llama and Mistral-class text models — [Free-LLM.com](https://free-llm.com/provider/pollinations-ai)
- Model listing endpoints work without authentication — [Pollinations API Docs](https://open.pollinations.ai/docs)

**Cloudflare Workers AI**
- Free tier: 10,000 Neurons per day (resets at midnight UTC), then $0.011 per 1,000 Neurons — [Cloudflare Pricing](https://developers.cloudflare.com/workers-ai/platform/pricing)
- Text generation: 300 requests per minute default — [Cloudflare Limits](https://developers.cloudflare.com/workers-ai/platform/limits/)
- 50+ models including Llama, Mistral, Gemma, DeepSeek, Qwen — [freellm.net](https://freellm.net/providers/cloudflare-workers-ai)
- Workers Free plan: 100,000 requests/day, 10ms CPU time per request — [Cloudflare Workers Limits](https://developers.cloudflare.com/workers/platform/limits)
- Requires Cloudflare account and Workers setup; not a simple REST API — [Cloudflare Docs](https://developers.cloudflare.com/workers-ai/)

**Groq Free Tier**
- Free tier: 30 RPM, ~14,400 RPD for most models; no credit card required — [Groq Rate Limits](https://console.groq.com/docs/rate-limits)
- Models: Llama 3.1 8B (30K TPM), Llama 4 Scout, GPT-OSS 20B/120B, Qwen3.6-27B, Whisper — [Groq Rate Limits](https://console.groq.com/docs/rate-limits)
- Rate limits apply at organization level; adding more API keys does not raise them — [Groq Rate Limits](https://console.groq.com/docs/rate-limits)
- OpenAI-compatible endpoint (change base URL + API key) — [Groq Blog](https://groq.com/blog/developer-tier-now-available-on-groqcloud)
- Free tier has no credits system — access gated only by rate limits — [pricepertoken.com](http://pricepertoken.com/endpoints/groq/free)

**Google Gemini API Free Tier**
- Free tier available with no credit card; limits vary by model and account — [Gemini API Rate Limits](https://ai.google.dev/gemini-api/docs/rate-limits)
- Free tier has no spend-based rate limit (N/A) — [Gemini API Rate Limits](https://ai.google.dev/gemini-api/docs/rate-limits)
- Gemini 2.5 Flash Preview: 10 RPM, 250K TPM, 500 RPD (free tier example) — [dev.to cheatsheet](https://dev.to/hiyoyok/gemini-api-cheatsheet-2026-free-tier-limits-models-and-endpoints-in-one-place-2god)
- Gemini 1.5 Flash: 15 RPM, 1M TPM, 1,500 RPD (free tier) — [dev.to cheatsheet](https://dev.to/hiyoyok/gemini-api-cheatsheet-2026-free-tier-limits-models-and-endpoints-in-one-place-2god)
- Rate limits are not guaranteed and actual capacity may vary — [Gemini API Rate Limits](https://ai.google.dev/gemini-api/docs/rate-limits)
- Requires Google Cloud project and API key — [Gemini API Docs](https://ai.google.dev/gemini-api/docs)

**OpenRouter Free Models**
- `openrouter/free` router selects free models at random from available free models — [OpenRouter Free](http://openrouter.ai/openrouter/free)
- 24+ free models available including GPT-OSS, Nemotron, GLM, Step — [OpenRouter Free](http://openrouter.ai/openrouter/free)
- Requires OpenRouter account and API key (free) — [OpenRouter Free](http://openrouter.ai/openrouter/free)
- Router smartly filters for models that support needed features (image understanding, tool calling, structured outputs) — [OpenRouter Free](http://openrouter.ai/openrouter/free)
- OpenAI-compatible API — [OpenRouter](http://openrouter.ai/)

**OpenCode Zen (the endpoint in question)**
- Free tier: 100 requests/day, no API key required — [opencode.ai/zen](http://opencode.ai/zen)
- Free models: Nemotron 3 Ultra Free, Nemotron 3.5 Lightning Free, Muse Spark 1.3 Contributor Free, Big Pickle, MiMo-V2.5 Free, Ling 3.0 Flash Fin Free — [OpenCode Zen Docs](https://opencode.ai/docs/zen/)
- Models are "currently free while OpenCode is in beta" — [OpenCode Zen Docs](https://opencode.ai/docs/zen/)
- Availability: "May have occasional downtime during updates" — [opencode.asia](https://www.opencode.asia/zen-models)
- No SLA or uptime guarantee for free tier — [opencode.ai/zen](http://opencode.ai/zen)

### Inferences
- For a prompt-rewrite fallback, Pollinations.ai is the easiest zero-friction option (no key, OpenAI-compatible)
- Groq offers the best rate limits (30 RPM, 14.4K RPD) and fastest inference (LPU hardware) but requires signup
- Gemini API free tier has generous token limits but lower RPM; good for batch-style processing
- Cloudflare Workers AI requires the most setup (Workers deployment) but offers daily Neuron allowance
- OpenRouter free router is unpredictable (random model selection) — not ideal for consistent prompt-rewrite quality
- OpenCode Zen free tier at 100 requests/day is quite limited and explicitly has no uptime guarantee

### Gaps
- No independent reliability/uptime data found for Pollinations.ai free tier
- No benchmark data comparing output quality across these free tiers for prompt-rewrite tasks
- Cloudflare Workers AI Neuron-to-token conversion is opaque; hard to predict exact request counts

---

## Trade-offs of Each Alternative

### Takeaway
Pollinations.ai: easiest to use, no key, but non-commercial only and unpredictable quality. Groq: fastest and most generous rate limits, but requires signup and has lower daily caps. Gemini: generous token limits but lower RPM and variable capacity. Cloudflare: daily Neuron pool but complex setup. OpenRouter: unpredictable model selection. OpenCode Zen: zero-friction but only 100 req/day and no SLA.

### Cited Findings
- Pollinations.ai free tier is non-commercial; commercial use requires paid Pollen — [ayautomate.com](https://www.ayautomate.com/free-models/pollinations)
- Groq free tier: 30 RPM, 14,400 RPD; RPD is the binding constraint for most developers — [tokenmix.ai](https://tokenmix.ai/blog/groq-free-tier-limits-2026)
- Gemini API free tier: "Specified rate limits are not guaranteed and actual capacity may vary" — [Gemini API Rate Limits](https://ai.google.dev/gemini-api/docs/rate-limits)
- Gemini API free tier: Google may enforce free-tier quota even after billing upgrade in some cases — [Google Dev Forum](https://discuss.google.dev/t/gemini-api-enforcing-free-tier-quota-after-billing-upgrade/193978)
- Cloudflare Workers AI: billing based on Neurons (normalized compute units), making it hard to predict exact request counts — [freellm.net](https://freellm.net/providers/cloudflare-workers-ai)
- OpenRouter free models: "All prompts and completions for this model are logged by the provider and may be used to improve the model" (for some models) — [OpenRouter Free](https://openrouter.ai/models/openrouter/free)
- OpenCode Zen: "Availability, limits, and pricing can change" — [opencode.asia](https://www.opencode.asia/zen-models)
- OpenCode Zen free models are "currently free while OpenCode is in beta" — [OpenCode Zen Docs](https://opencode.ai/docs/zen/)
- Groq: "zero pricing changes recorded" — stable free tier — [agentdeals.dev](https://agentdeals.dev/vendor/groq)

### Inferences
- For a production tool: Groq free tier offers the best balance of rate limits, speed, and reliability
- For a quick prototype or internal tool: Pollinations.ai is the fastest to integrate
- For privacy-sensitive use: check each provider's data retention policy; OpenRouter logs some models' prompts
- For commercial use: Pollinations.ai free tier is non-commercial only; Groq and Gemini free tiers have more permissive terms

### Gaps
- No detailed Terms of Service comparison found for all providers
- No privacy/data retention audit found for Pollinations.ai specifically

---

## Graceful Degradation When AI Provider Is Unavailable

### Takeaway
Implement an ordered degradation ladder: (1) primary model with retries, (2) fallback model from alternative provider, (3) cached response, (4) deterministic template/rule-based response, (5) clear error message with alternative actions. The deterministic floor should always exist so users never get a hard failure.

### Cited Findings
- Degradation hierarchy: Level 0 (full quality) → Level 1 (fallback model) → Level 2 (cached response) → Level 3 (template response) → Level 4 (graceful error) — [prompt-engineering-patterns](https://github.com/Sayemnyc/prompt-engineering-patterns/blob/main/patterns/production/19-graceful-degradation.md)
- "Returning a 503 is a worse UX than returning a deterministic baseline output in 50 ms" — [zero-llm-fallback](https://github.com/224Sand/zero-llm-fallback)
- Fallback chain: fallback model → cached response → non-generative floor (canned answer, keyword search, template, or clear degradation message) — [LLM Inference Resilience Patterns on AWS](https://hidekazu-konishi.com/entry/llm_inference_resilience_patterns_on_aws.html)
- "The fallback isn't a degradation — it's a product feature" — [zero-llm-fallback](https://github.com/224Sand/zero-llm-fallback)
- Do not silently degrade: a degraded response should be observable (metric, flag) so operators know the primary path is failing — [LLM Inference Resilience Patterns on AWS](https://hidekazu-konishi.com/entry/llm_inference_resilience_patterns_on_aws.html)
- Keep the fallback simpler and more robust than the primary — a fallback that depends on the same throttled model is not a fallback — [LLM Inference Resilience Patterns on AWS](https://hidekazu-konishi.com/entry/llm_inference_resilience_patterns_on_aws.html)
- AWS Well-Architected: "Pre-defined fallback chains let orchestrators swap in alternatives, preserving forward progress with reduced quality rather than a complete stall" — [AWS Well-Architected Agentic AI Lens](https://docs.aws.amazon.com/wellarchitected/latest/agentic-ai-lens/agentrel04-bp03.html)
- Proactive health checking keeps fallback latency low — without it, the orchestrator waits for the preferred agent to time out before trying the fallback — [AWS Well-Architected](https://docs.aws.amazon.com/wellarchitected/latest/agentic-ai-lens/agentrel04-bp03.html)
- "I don't know" is the most underused fallback in production AI and the only one that scales without misrepresenting capability — [SFAI Labs](https://sfailabs.com/guides/how-ai-products-handle-errors-graceful-degradation-explained)
- Rule-based fallback is the audit-grade pattern for compliance-sensitive applications — [SFAI Labs](https://sfailabs.com/guides/how-ai-products-handle-errors-graceful-degradation-explolved)
- Metric: "handled-failure rate" — the fraction of failure events caught by a designed fallback surface rather than a generic error page — [SFAI Labs](https://sfailabs.com/guides/how-ai-products-handle-errors-graceful-degradation-explained)
- Metric: "expected quality" = (happy-path quality × happy-path rate) + (fallback-path quality × fallback-path rate) — [SFAI Labs](https://sfailabs.com/guides/how-ai-products-handle-errors-graceful-degradation-explained)

### Inferences
- For a prompt-rewrite tool: the deterministic floor could be a simple rule-based rewriter (e.g., synonym replacement, sentence restructuring templates) that produces lower-quality but still useful output
- The degradation should be visible to the user ("AI rewrite unavailable, showing basic rewrite") but not block their workflow
- A well-designed fallback chain can make the difference between a tool that works 99% of the time vs. one that works only when the primary provider is up

### Gaps
- No specific guidance found on building deterministic prompt-rewrite fallbacks (most guidance is for chatbots/support systems)
- No data found on user perception of degraded AI output quality

---

## Summary of Recommendations for the Specific Use Case

**Use case**: Single short prompt rewrite (few hundred tokens), 60s budget, depending on OpenCode Zen free tier.

**Recommended architecture**:
1. **Primary**: OpenCode Zen free tier with exponential backoff (3 attempts, 1s/2s/4s + jitter)
2. **Circuit breaker**: Trip after 5 consecutive failures, 30s cooldown
3. **Cache**: In-memory dict with 24h TTL for model list, 1-24h TTL for responses
4. **Fallback provider**: Pollinations.ai (no key, OpenAI-compatible) or Groq free tier (30 RPM, requires key)
5. **Deterministic floor**: Simple rule-based rewriter or cached response from a previous successful call
6. **Observability**: Log all degradation events; expose a metric for fallback usage rate
