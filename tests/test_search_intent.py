import pytest
from backend.search.intent import interpret_task
from backend.search.query import build_queries


def test_go_api_fiber_is_go_not_english_go():
    x = interpret_task("Build a Go API using Fiber")
    assert x.language == "Go"
    assert "fiber" in x.stacks


def test_go_cli_shell_completion_does_not_become_shell_language():
    x = interpret_task("Build a Go CLI with Cobra and shell completion")
    assert x.language == "Go"
    assert "cobra" in x.stacks
    assert "shell completion" in x.must_have


def test_parse_java_bytecode_in_python_targets_python():
    x = interpret_task("Parse Java bytecode in Python")
    assert x.language == "Python"


def test_avoid_frameworks_are_not_required():
    x = interpret_task("avoid using Selenium and Puppeteer; use Playwright")
    assert "playwright" in x.stacks
    assert "selenium" not in x.stacks
    assert "puppeteer" not in x.stacks
    assert set(x.avoid) >= {"selenium", "puppeteer"}


def test_no_need_for_docker_marks_avoid():
    x = interpret_task("No need for Docker; Python only")
    assert x.language == "Python"
    assert "docker" in x.avoid
    assert "docker" not in x.stacks


@pytest.mark.parametrize("text,bad", [
    ("Kubernetes node health dashboard in Python", "nodejs"),
    ("express results as JSON in Python", "express"),
    ("fiber optic telemetry in Rust", "fiber"),
])
def test_ambiguous_common_words_do_not_trigger_frameworks(text, bad):
    x = interpret_task(text)
    assert bad not in x.stacks


def test_cloudflare_workers_is_stack_not_generic_worker_mechanism():
    x = interpret_task("TypeScript API for Cloudflare Workers")
    assert x.language == "TypeScript"
    assert "cloudflare workers" in x.stacks
    assert "task queue worker" not in x.must_have


def test_task_only_offline_mode_becomes_requirement():
    x = interpret_task("Python CLI that must support offline mode")
    assert "offline mode" in x.must_have


def test_network_media_mechanisms_detected():
    x = interpret_task("Python Playwright browser automation that intercepts network responses and extracts m3u8 media URLs")
    assert x.language == "Python"
    assert "playwright" in x.stacks
    assert "network interception" in x.must_have
    assert "media url extraction" in x.must_have


def test_queries_include_readme_and_language_and_are_bounded():
    x = interpret_task("Python Playwright browser automation that intercepts network responses")
    queries = build_queries(x)
    assert any("in:readme" in q for q in queries)
    assert any("language:Python" in q for q in queries)
    assert 3 <= len(queries) <= 10
    assert all(len(q) <= 240 for q in queries)
