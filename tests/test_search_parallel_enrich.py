from __future__ import annotations

"""Tests for bounded parallel enrichment in the Repo Finder pipeline.

Guarantees that matter: result order matches input order, per-candidate
provider failures degrade to the same fallback as the sequential path, results
match the sequential implementation, and worker count stays bounded.
"""

import os
import threading
import time

from backend.search.pipeline import _enrich_many, _enrich_sequential, _worker_count


class SlowClient:
    """Enriches slowly and records concurrency to prove parallelism happens."""

    def __init__(self, *, delay=0.05, fail_names=()):
        self.delay = delay
        self.fail_names = set(fail_names)
        self.active = 0
        self.max_active = 0
        self.lock = threading.Lock()

    def enrich_repository(self, item, intent):
        with self.lock:
            self.active += 1
            self.max_active = max(self.max_active, self.active)
        try:
            time.sleep(self.delay)
            if item["full_name"] in self.fail_names:
                raise RuntimeError(f"enrichment failed for {item['full_name']}")
            merged = dict(item)
            merged["enriched"] = True
            return merged
        finally:
            with self.lock:
                self.active -= 1


class ManifestClient(SlowClient):
    """Adds the default-evidence shape a real enricher produces."""

    def enrich_repository(self, item, intent):
        merged = super().enrich_repository(item, intent)
        merged.setdefault("languages", {})
        merged.setdefault("readme", "")
        merged.setdefault("manifests", {})
        merged["manifest_scan_complete"] = True
        merged["source_snippets"] = []
        return merged


class _Engine:
    def __init__(self, client):
        self.client = client


def _items(n):
    return [{"full_name": f"owner/repo{i}"} for i in range(n)]


def test_worker_count_is_bounded_by_env_and_candidates():
    old = os.environ.pop("GRW_ENRICH_WORKERS", None)
    try:
        assert _worker_count(0) == 1
        assert _worker_count(2) == 2
        assert _worker_count(36) == 4
        os.environ["GRW_ENRICH_WORKERS"] = "2"
        assert _worker_count(36) == 2
        os.environ["GRW_ENRICH_WORKERS"] = "99"
        assert _worker_count(36) == 8
        os.environ["GRW_ENRICH_WORKERS"] = "garbage"
        assert _worker_count(36) == 4
    finally:
        os.environ.pop("GRW_ENRICH_WORKERS", None)
        if old is not None:
            os.environ["GRW_ENRICH_WORKERS"] = old


def test_enrich_many_preserves_input_order():
    client = SlowClient(delay=0.001)
    items = _items(10)
    errors: list[str] = []
    out = _enrich_many(_Engine(client), items, object(), errors)
    assert [x["full_name"] for x in out] == [x["full_name"] for x in items]
    assert all(x.get("enriched") for x in out)
    assert errors == []


def test_enrich_many_runs_concurrently():
    client = SlowClient(delay=0.05)
    _enrich_many(_Engine(client), _items(8), object(), [])
    assert client.max_active >= 2, f"expected parallel enrichment, max_active={client.max_active}"


def test_enrich_many_failure_falls_back_like_sequential():
    items = _items(6)
    client = SlowClient(delay=0.001, fail_names={item["full_name"] for item in items[:2]})
    errors: list[str] = []
    out = _enrich_many(_Engine(client), items, object(), errors)
    assert len(out) == 6
    assert out[0]["manifest_scan_complete"] is False
    assert out[1]["manifest_scan_complete"] is False
    assert out[2].get("enriched") is True
    assert len(errors) == 2
    assert all(err.startswith("enrich owner/repo") for err in errors)


def test_enrich_many_matches_sequential_results():
    items = _items(6)
    intent = object()
    errors_parallel: list[str] = []
    errors_sequential: list[str] = []
    parallel = _enrich_many(_Engine(ManifestClient(delay=0.001)), items, intent, errors_parallel)
    sequential = _enrich_sequential(_Engine(ManifestClient(delay=0.001)), items, intent, errors_sequential)
    assert parallel == sequential
    assert errors_parallel == errors_sequential


def test_single_item_uses_sequential_path():
    client = SlowClient(delay=0.001)
    out = _enrich_many(_Engine(client), _items(1), object(), [])
    assert len(out) == 1 and out[0].get("enriched") is True
