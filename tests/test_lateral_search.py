from __future__ import annotations

"""Finding repositories that were not named after what they do.

GitHub repository search is lexical, so "instagram downloader" never reaches
`instaloader`, and "youtube downloader" never reaches `yt-dlp` — the two
repositories a person actually wanted. These tests cover the lateral channels
that close that gap (topics, name shapes, synonyms) and the stack/language the
user states outright, which is the strongest constraint the search ever gets.
"""

from backend.search.intent import interpret_task, normalize_language, normalize_stacks
from backend.search.lexicon import aliases_for, expand_terms, name_variants, topics_for
from backend.search.query import DEEP_LANES, SHALLOW_LANES, build_queries


def test_aliases_cover_the_words_authors_actually_use():
    downloader = aliases_for("downloader")
    assert "grabber" in downloader and "fetcher" in downloader
    assert "dl" in downloader, "the two-letter form is how half of these repos are named"
    assert "insta" in aliases_for("instagram")
    assert "yt" in aliases_for("youtube")
    assert "k8s" in aliases_for("kubernetes")
    # Both directions: the short form has to lead back to the long one.
    assert "instagram" in aliases_for("insta")
    assert "kubernetes" in aliases_for("k8s")


def test_morphology_links_a_verb_to_its_agent_noun():
    assert "downloader" in aliases_for("download")
    assert "download" in aliases_for("downloader")


def test_unknown_and_tiny_words_degrade_quietly():
    assert aliases_for("") == []
    assert aliases_for("ab") == []
    assert isinstance(aliases_for("zzqqxx"), list)


def test_expansion_is_bounded_and_never_repeats_the_input():
    terms = ["instagram", "downloader", "scraper", "parser"]
    out = expand_terms(terms, per_term=3, limit=8)
    assert len(out) <= 8
    assert not set(out) & set(terms)
    assert len(out) == len(set(out))


def test_name_variants_rebuild_the_shapes_repository_names_take():
    variants = name_variants(["instagram", "downloader"])
    assert "instagram-downloader" in variants
    assert "instagramdownloader" in variants
    # The abbreviated forms are the ones that reach `insta-dl`-style names.
    assert any(v.startswith("insta") and v != "instagram-downloader" for v in variants)


def test_topics_are_valid_github_slugs():
    intent = interpret_task("Next.js dashboard that reads Kubernetes metrics")
    topics = topics_for(intent)
    assert topics
    for topic in topics:
        assert topic == topic.lower()
        assert " " not in topic and "." not in topic
        assert not topic.startswith("-") and not topic.endswith("-")


def test_queries_reach_past_a_clever_name():
    intent = interpret_task("python tool to download instagram photos")
    queries = build_queries(intent)
    assert any(q.startswith("topic:") or " topic:" in q for q in queries), "no topic lane"
    assert any("in:name" in q for q in queries), "no name-shape lane"
    joined = " ".join(queries)
    assert "insta" in joined, "the abbreviated brand form never made it into a query"


def test_every_lane_keeps_the_language_constraint():
    """Widening the vocabulary must not widen the language."""
    intent = interpret_task("python tool to download instagram photos")
    assert intent.language == "Python"
    for query in build_queries(intent, depth="deep"):
        assert "language:Python" in query, f"lane escaped the language gate: {query}"


def test_lane_budget_is_respected_because_each_lane_is_an_api_call():
    intent = interpret_task("python playwright tool that intercepts network responses and extracts hls media urls")
    assert len(build_queries(intent)) <= SHALLOW_LANES
    assert len(build_queries(intent, depth="deep")) <= DEEP_LANES
    assert len(build_queries(intent, depth="deep")) >= len(build_queries(intent))
    for query in build_queries(intent, depth="deep"):
        assert len(query) <= 240


def test_a_stated_stack_becomes_a_constraint_even_when_the_text_never_says_it():
    """The point of asking: prose rarely names the framework, people do."""
    plain = interpret_task("something that scrapes a site and saves the results")
    assert plain.stacks == ()
    stated = interpret_task("something that scrapes a site and saves the results",
                            language="py", stacks="playwright, docker")
    assert stated.language == "Python", "py must normalise to GitHub's language name"
    assert "playwright" in stated.stacks and "docker" in stated.stacks
    assert any("playwright" in q for q in build_queries(stated))


def test_a_stated_stack_never_overrides_an_explicit_exclusion():
    intent = interpret_task("scraper for a site, avoid selenium", stacks="selenium, playwright")
    assert "selenium" not in intent.stacks
    assert "playwright" in intent.stacks
    assert "selenium" in intent.avoid


def test_language_and_stack_inputs_accept_what_people_type():
    assert normalize_language("PYTHON") == "Python"
    assert normalize_language("golang") == "Go"
    assert normalize_language("node.js") == "JavaScript"
    assert normalize_language("  ") is None
    # Unknown languages pass through rather than being dropped — GitHub knows
    # far more of them than any table here could list.
    assert normalize_language("Zig") == "Zig"
    assert normalize_stacks("FastAPI, Docker") == ("fastapi", "docker")
    assert normalize_stacks(["React", "react"]) == ("react",)
    assert normalize_stacks(None) == ()


def test_the_api_passes_language_and_stack_through_to_the_engine():
    import tempfile
    from pathlib import Path

    from backend.web import Application

    seen: dict = {}

    class _Engine:
        def search(self, task, **kwargs):
            seen.update(kwargs)
            return {"results": [], "queries": []}

    with tempfile.TemporaryDirectory() as td:
        app = Application(settings_path=Path(td) / "settings.json", search_engine=_Engine())
        status, _ = app.dispatch("POST", "/api/search", host="127.0.0.1:1", token=app.api_token,
                                 body={"task": "scrape a site", "language": "python", "stack": "playwright"})
    assert status == 200
    assert seen["language"] == "python"
    assert seen["stack"] == "playwright"


def test_the_api_rejects_a_stack_that_is_not_text():
    import tempfile
    from pathlib import Path

    from backend.web import Application

    with tempfile.TemporaryDirectory() as td:
        app = Application(settings_path=Path(td) / "settings.json")
        status, payload = app.dispatch("POST", "/api/search", host="127.0.0.1:1", token=app.api_token,
                                       body={"task": "x", "stack": {"no": 1}})
    assert status == 400
    assert "stack" in payload["error"]
