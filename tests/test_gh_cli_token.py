from __future__ import annotations

"""Tests for the `gh auth token` runtime bridge in GitHubClient.

Contract: env vars win, gh CLI is only consulted when no env token exists, gh
failures degrade silently to an unauthenticated client, and nothing ever
stores, logs, or echoes the token.
"""

import subprocess

import backend.search.github as gh_module
from backend.search.github import GitHubClient


def test_env_token_takes_priority_and_skips_gh(monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "env-token-123")

    def must_not_run(timeout=3.0):
        raise AssertionError("gh must not be called when an env token exists")

    monkeypatch.setattr(gh_module, "_gh_cli_token", must_not_run)
    client = GitHubClient()
    assert client.token == "env-token-123"


def test_explicit_token_beats_everything():
    client = GitHubClient(token="explicit")
    assert client.token == "explicit"


def test_gh_cli_token_used_when_no_env(monkeypatch):
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("GH_TOKEN", raising=False)
    monkeypatch.setattr(gh_module, "_gh_cli_token", lambda timeout=3.0: "gh-cli-token")
    client = GitHubClient()
    assert client.token == "gh-cli-token"


def test_gh_failure_degrades_to_unauthenticated(monkeypatch):
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("GH_TOKEN", raising=False)
    monkeypatch.setattr(gh_module, "_gh_cli_token", lambda timeout=3.0: "")
    client = GitHubClient()
    assert client.token is None


def test_gh_lookup_can_be_disabled(monkeypatch):
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("GH_TOKEN", raising=False)
    client = GitHubClient(use_gh_cli=False)
    assert client.token is None


def test_gh_cli_token_rejects_whitespace_and_oversized_output(monkeypatch):
    class Proc:
        def __init__(self, returncode=0, stdout=""):
            self.returncode = returncode
            self.stdout = stdout

    seen = {}

    def fake_run(argv, **kwargs):
        seen["argv"] = argv
        return fake_run.result

    monkeypatch.setattr(subprocess, "run", fake_run)

    fake_run.result = Proc(0, " ghp_oktoken123456789012 \n")
    assert gh_module._gh_cli_token() == "ghp_oktoken123456789012"
    assert seen["argv"][-2:] == ["auth", "token"]

    fake_run.result = Proc(0, "token with spaces")
    assert gh_module._gh_cli_token() == ""

    fake_run.result = Proc(0, "x" * 300)
    assert gh_module._gh_cli_token() == ""

    fake_run.result = Proc(1, "")
    assert gh_module._gh_cli_token() == ""


def test_gh_cli_token_survives_missing_binary(monkeypatch):
    def boom(argv, **kwargs):
        raise FileNotFoundError("gh not found")

    monkeypatch.setattr(subprocess, "run", boom)
    assert gh_module._gh_cli_token() == ""
