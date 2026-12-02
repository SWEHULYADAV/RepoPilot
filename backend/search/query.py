from __future__ import annotations

from .intent import SearchIntent
from .lexicon import expand_terms, name_variants, topics_for

# How many retrieval lanes one search may spend. Every lane is a GitHub search
# API call, and that API allows 30/minute signed in (10 unauthenticated), so
# the budget is a real constraint rather than a style choice.
SHALLOW_LANES = 10
DEEP_LANES = 14


def _quote(term: str) -> str:
    return f'"{term}"' if " " in term else term


def build_queries(intent: SearchIntent, *, depth: str = "shallow") -> list[str]:
    """Retrieval lanes for one intent, most precise first.

    The first lanes are literal: the user's own words, which is what matches
    when a repository is named plainly. The lateral lanes that follow exist
    because good repositories often are *not* named plainly — `instaloader`,
    `yt-dlp`, `gallery-dl` — so we also ask by topic, by the shapes a name
    takes, and by the synonyms authors reach for (see `lexicon.py`).

    Every lane keeps the `language:` qualifier when one was established, so
    widening the vocabulary never widens the language. Results are fused by
    reciprocal rank (`rrf_fuse`), which rewards a repository that several
    independent lanes agree on and costs little when a lane returns junk.
    """
    lang = f" language:{intent.language}" if intent.language else ""
    stack_terms = " ".join(_quote(x) for x in intent.stacks[:2])
    mech_terms = " ".join(_quote(x) for x in intent.must_have[:2])
    lexical = " ".join(intent.terms[:7])
    short_lexical = " ".join(intent.terms[:4])
    topics = topics_for(intent)
    variants = name_variants(intent.terms)
    synonyms = expand_terms(intent.terms[:4])

    candidates: list[str] = []
    # -- literal lanes: the user's words, as written --------------------------
    if lexical:
        candidates.append(f"{lexical}{lang}")
        candidates.append(f"{lexical} in:readme{lang}")
    # -- lateral lane 1: topics, which survive a clever name ------------------
    if len(topics) >= 2:
        candidates.append(" ".join(f"topic:{t}" for t in topics[:3]) + lang)
    # -- lateral lane 2: the shapes the name itself would take ----------------
    if variants:
        candidates.append(" ".join(variants[:3]) + f" in:name{lang}")
    if stack_terms or mech_terms:
        candidates.append(f"{stack_terms} {mech_terms}{lang}".strip())
    # -- lateral lane 3: the words other authors would have used --------------
    if synonyms and short_lexical:
        candidates.append(f"{' '.join(synonyms[:4])} in:name,description{lang}".strip())
    if lexical:
        candidates.append(f"{lexical} fork:false archived:false{lang}")
    if stack_terms:
        candidates.append(f"{stack_terms} in:name,description,readme{lang}".strip())
        if lexical:
            candidates.append(f"{_quote(intent.stacks[0])} {lexical[:120]}{lang}".strip())
    if mech_terms:
        candidates.append(f"{mech_terms} in:readme{lang}".strip())
        candidates.append(f"{_quote(intent.must_have[0])} {stack_terms}{lang}".strip())
    # -- deeper lateral lanes, only when the budget allows --------------------
    if topics:
        candidates.append(f"topic:{topics[0]} {short_lexical}{lang}".strip())
    if variants and short_lexical:
        candidates.append(f"{variants[0]} {short_lexical} in:name,description{lang}".strip())
    if synonyms:
        candidates.append(f"{' '.join(synonyms[:3])} in:readme{lang}".strip())

    budget = DEEP_LANES if str(depth or "").strip().lower() == "deep" else SHALLOW_LANES
    out: list[str] = []
    for q in candidates:
        q = " ".join(q.split())[:240].strip()
        if q and q not in out:
            out.append(q)
    return out[:budget]
