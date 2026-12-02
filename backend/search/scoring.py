from __future__ import annotations

import math
import re
from datetime import datetime, timezone
from typing import Iterable

from .evidence import EvidenceState, evaluate_candidate
from .intent import SearchIntent


def rrf_fuse(lanes: list[list[dict]], k: int = 60) -> dict[str, float]:
    # Treat duplicate query lanes as correlated evidence: each lane contributes at most one score per repo.
    scores: dict[str, float] = {}
    for lane in lanes:
        seen: set[str] = set()
        for rank, item in enumerate(lane, start=1):
            name = str(item.get("full_name") or "")
            if not name or name in seen:
                continue
            seen.add(name)
            scores[name] = scores.get(name, 0.0) + 1.0 / (k + rank)
    return scores


def _tokens(text: str) -> set[str]:
    return {x for x in re.findall(r"[a-z0-9][a-z0-9_.+-]{2,40}", text.lower()) if len(x) >= 3}


def _relevance(intent: SearchIntent, c: dict) -> float:
    hay = " ".join([
        str(c.get("full_name", "")), str(c.get("description", "")), " ".join(c.get("topics", []) or []),
        str(c.get("readme", ""))[:12000],
    ]).lower()
    wanted = set(intent.terms)
    for stack in intent.stacks:
        wanted.update(_tokens(stack))
    for mech in intent.must_have:
        wanted.update(_tokens(mech))
    if not wanted:
        return 0.0
    hit = sum(1 for term in wanted if term in hay)
    return hit / len(wanted)


def _health(c: dict) -> float:
    if c.get("archived"):
        return 0.0
    score = 0.55
    if c.get("license") and (c.get("license") or {}).get("spdx_id") not in {None, "NOASSERTION"}:
        score += 0.1
    updated = c.get("updated_at")
    if isinstance(updated, str):
        try:
            dt = datetime.fromisoformat(updated.replace("Z", "+00:00"))
            days = max(0, (datetime.now(timezone.utc) - dt).days)
            score += 0.2 * math.exp(-days / 730)
        except ValueError:
            pass
    if c.get("readme"):
        score += 0.1
    return min(score, 1.0)


def rank_candidates(intent: SearchIntent, candidates: list[dict], retrieval: dict[str, float]) -> list[dict]:
    max_rrf = max(retrieval.values(), default=1.0) or 1.0
    ranked: list[dict] = []
    for c in candidates:
        evidence = evaluate_candidate(intent, c)
        hard_fail = any(
            ev.state is EvidenceState.FAIL and (key.startswith("language:") or key.startswith("stack:") or key.startswith("avoid:"))
            for key, ev in evidence.items()
        )
        if hard_fail or c.get("archived"):
            continue
        required = [ev for key, ev in evidence.items() if key.startswith(("language:", "stack:", "must:"))]
        if required:
            constraint = sum(1.0 if e.state is EvidenceState.PASS else 0.42 for e in required) / len(required)
        else:
            constraint = 0.6
        rel = _relevance(intent, c)
        health = _health(c)
        rrf = retrieval.get(str(c.get("full_name")), 0.0) / max_rrf
        stars = max(0, int(c.get("stargazers_count") or 0))
        popularity = min(math.log10(stars + 1) / 6.0, 1.0)
        # Fit/relevance dominates. Popularity is intentionally weak.
        total = 100 * (0.46 * rel + 0.34 * constraint + 0.10 * rrf + 0.07 * health + 0.03 * popularity)
        item = dict(c)
        item["score"] = round(total, 2)
        item["score_breakdown"] = {
            "relevance": round(rel * 100, 1), "constraints": round(constraint * 100, 1),
            "retrieval": round(rrf * 100, 1), "health": round(health * 100, 1), "popularity": round(popularity * 100, 1),
        }
        item["evidence"] = {k: v.to_dict() for k, v in evidence.items()}
        item["missing"] = [k for k, v in evidence.items() if v.state is EvidenceState.UNKNOWN]
        item["risks"] = (["fork"] if c.get("fork") else []) + (["archived"] if c.get("archived") else [])
        ranked.append(item)
    ranked.sort(key=lambda x: (-x["score"], -x.get("stargazers_count", 0), x.get("full_name", "")))
    for i, item in enumerate(ranked):
        item["rank"] = i + 1
        if i:
            item["why_lower"] = f"Lower evidence-weighted fit than {ranked[0]['full_name']}"
    return ranked
