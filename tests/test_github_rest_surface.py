"""Tests for the REST surface added after 1.0.0: gists, branch protection,
ruleset editing, org/team administration, transfer, Codespaces and the raw
`gh api` console.

Every case asserts on the exact argv, because that is the only thing that
actually pins the contract with `gh` -- a wrong flag fails at runtime on the
user's machine, not here.
"""

import json

import pytest

from backend.github.gh import GhService, parse_gist_files


class Recorder:
    """Fake runner that records calls and replays queued payloads."""

    def __init__(self, *payloads):
        self.payloads = list(payloads)
        self.calls = []

    def __call__(self, argv, *, env, timeout, stdin=None):
        self.calls.append({"argv": list(argv), "stdin": stdin, "timeout": timeout})
        if self.payloads:
            return self.payloads.pop(0)
        return 0, json.dumps({}), ""

    @property
    def argv(self):
        return self.calls[-1]["argv"]


def _svc(*payloads):
    r = Recorder(*payloads)
    return GhService(runner=r, executable="gh"), r


# ------------------------------------------------------------------- gists

def test_gist_list_uses_the_owned_endpoint_by_default():
    gh, r = _svc((0, json.dumps([{"id": "abc"}]), ""))
    assert gh.gist_list()[0]["id"] == "abc"
    assert r.argv == ["gh", "api", "gists", "--paginate"]


def test_gist_list_public_uses_a_different_endpoint():
    """`gists/public` is a different feed, not a filter on `gists`."""
    gh, r = _svc((0, json.dumps([]), ""))
    gh.gist_list(public=True)
    assert r.argv == ["gh", "api", "gists/public", "--paginate"]


def test_gist_create_sends_files_as_json_on_stdin():
    """Nested file maps have no flat `-f` form, and argv is where user text
    ends up visible in process listings."""
    gh, r = _svc((0, json.dumps({"id": "deadbeef"}), ""))
    out = gh.gist_create("notes", "notes.md\n# hi\n\nrun.py\nprint(1)\n", public=True)
    assert out["id"] == "deadbeef"
    call = r.calls[-1]
    assert call["argv"][:4] == ["gh", "api", "--method", "POST"]
    assert "--input" in call["argv"] and "-" in call["argv"]
    body = json.loads(call["stdin"])
    assert body == {
        "description": "notes",
        "public": True,
        "files": {"notes.md": "# hi\n", "run.py": "print(1)\n"},
    }
    assert "notes.md" not in " ".join(call["argv"])


def test_parse_gist_files_uses_blank_lines_as_separators():
    files = parse_gist_files("a.txt\nline one\nline two\n\nb.txt\nonly\n")
    assert files == {"a.txt": "line one\nline two\n", "b.txt": "only\n"}


def test_parse_gist_files_rejects_paths_and_duplicates():
    with pytest.raises(ValueError, match="plain filename"):
        parse_gist_files("dir/file.txt\nbody\n")
    with pytest.raises(ValueError, match="duplicate"):
        parse_gist_files("a.txt\nx\n\na.txt\ny\n")
    with pytest.raises(ValueError, match="at least one file"):
        parse_gist_files("   \n\n")


def test_gist_update_can_remove_a_file_by_sending_null():
    gh, r = _svc((0, "{}", ""))
    gh.gist_update("deadbeef", delete_filename="old.txt")
    body = json.loads(r.calls[-1]["stdin"])
    assert body["files"] == {"old.txt": None}


def test_gist_update_refuses_an_empty_change():
    gh, _ = _svc()
    with pytest.raises(ValueError, match="nothing to update"):
        gh.gist_update("deadbeef")


def test_gist_id_must_be_hex():
    gh, _ = _svc()
    with pytest.raises(ValueError, match="invalid gist id"):
        gh.gist_view("../../../etc/passwd")
    with pytest.raises(ValueError, match="invalid gist id"):
        gh.gist_view("not-hex!")


def test_gist_delete_needs_the_exact_token():
    gh, r = _svc()
    with pytest.raises(ValueError, match="delete-gist:abc123"):
        gh.gist_delete("abc123", confirmation="nope")
    gh.gist_delete("abc123", confirmation="delete-gist:abc123")
    assert r.argv == ["gh", "api", "--method", "DELETE", "gists/abc123"]


# --------------------------------------------------------- branch protection

def test_branch_protection_get_url_encodes_slashes_in_branch_names():
    """`feature/login` is one path segment; an unencoded slash silently
    addresses a different branch."""
    gh, r = _svc((0, json.dumps({}), ""))
    gh.branch_protection_get("me/repo", "feature/login")
    assert r.argv == ["gh", "api", "repos/me/repo/branches/feature%2Flogin/protection"]


def test_branch_protection_token_quotes_the_branch_as_typed():
    """The URL path is percent-encoded but the confirmation token is not: the
    token is what the user reads off the screen and types back."""
    gh, r = _svc()
    with pytest.raises(ValueError, match=r"set-protection:me/repo:feature/login"):
        gh.branch_protection_set("me/repo", "feature/login", confirmation="set-protection:me/repo:feature%2Flogin")
    gh.branch_protection_set("me/repo", "feature/login", confirmation="set-protection:me/repo:feature/login")
    assert any("branches/feature%2Flogin/protection" in part for part in r.argv)


def test_branch_protection_set_requires_a_typed_token():
    gh, _ = _svc()
    with pytest.raises(ValueError, match="set-protection:me/repo:main"):
        gh.branch_protection_set("me/repo", "main", require_reviews=True, confirmation="yes")


def test_branch_protection_set_builds_the_documented_shape():
    gh, r = _svc((0, json.dumps({}), ""))
    gh.branch_protection_set(
        "me/repo", "main", enforce_admins=True, require_reviews=True,
        required_approving_review_count=2, require_status_checks=True,
        status_checks="ci/build, ci/test", restrictions='{"users":["ana"]}',
        confirmation="set-protection:me/repo:main",
    )
    call = r.calls[-1]
    assert call["argv"][:5] == ["gh", "api", "--method", "PUT", "repos/me/repo/branches/main/protection"]
    body = json.loads(call["stdin"])
    assert body["enforce_admins"] is True
    assert body["required_pull_request_reviews"] == {
        "dismiss_stale_reviews": True,
        "require_code_owner_reviews": False,
        "required_approving_review_count": 2,
    }
    assert body["required_status_checks"] == {"strict": False, "contexts": ["ci/build", "ci/test"]}
    assert body["restrictions"] == {"users": ["ana"]}


def test_branch_protection_rejects_impossible_review_counts():
    gh, _ = _svc()
    with pytest.raises(ValueError, match="between 1 and 6"):
        gh.branch_protection_set("me/repo", "main", require_reviews=True,
                                 required_approving_review_count=9,
                                 confirmation="set-protection:me/repo:main")


def test_branch_protection_rejects_unknown_restriction_fields():
    """A typo must fail here, not as a confusing 422 from GitHub."""
    gh, _ = _svc()
    with pytest.raises(ValueError, match="unknown restrictions field"):
        gh.branch_protection_set("me/repo", "main", restrictions='{"user": ["ana"]}',
                                 confirmation="set-protection:me/repo:main")


def test_branch_protection_delete_needs_the_exact_token():
    gh, r = _svc()
    with pytest.raises(ValueError, match="delete-protection"):
        gh.branch_protection_delete("me/repo", "main", confirmation="x")
    gh.branch_protection_delete("me/repo", "main", confirmation="delete-protection:me/repo:main")
    assert "DELETE" in r.argv


# ----------------------------------------------------------------- rulesets

def test_ruleset_create_sends_rules_array_on_stdin():
    gh, r = _svc((0, json.dumps({"id": 7}), ""))
    gh.ruleset_create("me/repo", name="no force pushes", rules='[{"type":"deletion"}]',
                      confirmation="create-ruleset:me/repo:no force pushes")
    body = json.loads(r.calls[-1]["stdin"])
    assert body == {"name": "no force pushes", "target": "branch",
                    "enforcement": "active", "rules": [{"type": "deletion"}]}


def test_ruleset_create_validates_enums_and_rules_shape():
    gh, _ = _svc()
    with pytest.raises(ValueError, match="target must be"):
        gh.ruleset_create("me/repo", name="x", rules="[]", target="widget",
                          confirmation="create-ruleset:me/repo:x")
    with pytest.raises(ValueError, match="enforcement must be"):
        gh.ruleset_create("me/repo", name="x", rules="[]", enforcement="maybe",
                          confirmation="create-ruleset:me/repo:x")
    with pytest.raises(ValueError, match="rules must be a JSON array"):
        gh.ruleset_create("me/repo", name="x", rules='{"type":"deletion"}',
                          confirmation="create-ruleset:me/repo:x")


def test_ruleset_update_needs_something_to_change():
    gh, _ = _svc()
    with pytest.raises(ValueError, match="nothing to update"):
        gh.ruleset_update("me/repo", 7, confirmation="update-ruleset:me/repo:7")


def test_ruleset_delete_targets_the_right_id():
    gh, r = _svc()
    gh.ruleset_delete("me/repo", 7, confirmation="delete-ruleset:me/repo:7")
    assert r.argv == ["gh", "api", "--method", "DELETE", "repos/me/repo/rulesets/7"]


# ------------------------------------------------------------- orgs / teams

def test_org_endpoints():
    gh, r = _svc((0, json.dumps([]), ""))
    gh.org_list()
    assert r.argv == ["gh", "api", "user/orgs", "--paginate"]
    gh.org_view("acme")
    assert r.argv == ["gh", "api", "orgs/acme"]
    gh.org_members("acme")
    assert r.argv == ["gh", "api", "orgs/acme/members", "--paginate"]
    gh.org_teams("acme")
    assert r.argv == ["gh", "api", "orgs/acme/teams", "--paginate"]
    gh.team_view("acme", "core")
    assert r.argv == ["gh", "api", "orgs/acme/teams/core"]


def test_team_add_member_is_a_put_on_the_membership():
    gh, r = _svc((0, json.dumps({}), ""))
    gh.team_add_member("acme", "core", "ana")
    assert r.argv == ["gh", "api", "--method", "PUT",
                      "orgs/acme/teams/core/memberships/ana"]


def test_team_remove_member_needs_the_exact_token():
    gh, r = _svc()
    with pytest.raises(ValueError, match="remove-team-member:acme:core:ana"):
        gh.team_remove_member("acme", "core", "ana", confirmation="x")
    gh.team_remove_member("acme", "core", "ana", confirmation="remove-team-member:acme:core:ana")
    assert "DELETE" in r.argv


def test_org_invitation_cancel_needs_the_exact_token():
    gh, r = _svc()
    with pytest.raises(ValueError, match="cancel-org-invitation:acme:9"):
        gh.org_invitation_cancel("acme", 9, confirmation="x")
    gh.org_invitation_cancel("acme", 9, confirmation="cancel-org-invitation:acme:9")
    assert r.argv == ["gh", "api", "--method", "DELETE", "orgs/acme/invitations/9"]


# ----------------------------------------------------------------- transfer

def test_repo_transfer_sends_new_owner_and_needs_the_token():
    gh, r = _svc((0, json.dumps({}), ""))
    with pytest.raises(ValueError, match=r"transfer:me/repo->acme"):
        gh.repo_transfer("me/repo", "acme", confirmation="x")
    gh.repo_transfer("me/repo", "acme", confirmation="transfer:me/repo->acme")
    call = r.calls[-1]
    assert call["argv"][:4] == ["gh", "api", "--method", "POST"]
    assert json.loads(call["stdin"]) == {"new_owner": "acme"}


def test_repo_transfer_validates_team_ids():
    gh, _ = _svc()
    with pytest.raises(ValueError, match="JSON array of integers"):
        gh.repo_transfer("me/repo", "acme", team_ids='["1"]',
                         confirmation="transfer:me/repo->acme")


# --------------------------------------------------------------- codespaces

def test_codespace_list_and_machines():
    gh, r = _svc((0, json.dumps([]), ""))
    gh.codespace_list()
    assert r.argv == ["gh", "api", "user/codespaces", "--paginate"]
    gh.codespace_machines()
    assert r.argv == ["gh", "api", "user/codespaces/machines"]


def test_codespace_create_sends_repository_and_machine():
    gh, r = _svc((0, json.dumps({}), ""))
    gh.codespace_create("me/repo", machine="basicLinux32gb", ref="main")
    call = r.calls[-1]
    assert call["argv"][:4] == ["gh", "api", "--method", "POST"]
    assert json.loads(call["stdin"]) == {
        "repository": "me/repo", "machine": "basicLinux32gb", "ref": "main",
    }


def test_codespace_start_stop_and_delete():
    gh, r = _svc()
    gh.codespace_start("my box")
    assert r.argv == ["gh", "api", "--method", "POST", "user/codespaces/my%20box/start"]
    gh.codespace_stop("my box")
    assert r.argv == ["gh", "api", "--method", "POST", "user/codespaces/my%20box/stop"]
    with pytest.raises(ValueError, match="delete-codespace:my box"):
        gh.codespace_delete("my box", confirmation="x")
    gh.codespace_delete("my box", confirmation="delete-codespace:my box")
    assert r.argv == ["gh", "api", "--method", "DELETE", "user/codespaces/my%20box"]


# ---------------------------------------------------------- custom gh api

def test_api_request_get_returns_parsed_json_with_provenance():
    gh, r = _svc((0, json.dumps({"login": "ana"}), ""))
    out = gh.api_request("user")
    assert out == {"method": "GET", "endpoint": "user", "data": {"login": "ana"}}
    assert r.argv == ["gh", "api", "--method", "GET", "user"]


def test_api_request_paginate_only_applies_to_get():
    gh, r = _svc((0, "[]", ""))
    gh.api_request("user/repos", paginate=True)
    assert "--paginate" in r.argv
    gh.api_request("user/repos", method="POST", body="{}", paginate=True)
    assert "--paginate" not in r.argv


def test_api_request_rejects_paths_that_could_escape_the_api_host():
    """No shell is involved, so the real risks are a leading dash becoming a
    flag and a path carrying a query/authority."""
    gh, _ = _svc()
    for bad in ("-X POST", "--paginate", "user?x=1", "https://evil.test/x",
                "user#frag", "user/../admin", "", "user repo"):
        with pytest.raises(ValueError):
            gh.api_request(bad)


def test_api_request_rejects_a_body_on_get():
    gh, _ = _svc()
    with pytest.raises(ValueError, match="not allowed with GET"):
        gh.api_request("user", method="GET", body='{"a":1}')


def test_api_request_delete_needs_the_exact_token():
    gh, r = _svc()
    with pytest.raises(ValueError, match=r"api-delete:DELETE repos/me/repo"):
        gh.api_request("repos/me/repo", method="DELETE")
    gh.api_request("repos/me/repo", method="DELETE", confirmation="api-delete:DELETE repos/me/repo")
    assert r.argv == ["gh", "api", "--method", "DELETE", "repos/me/repo"]


def test_api_request_rejects_unknown_methods():
    gh, _ = _svc()
    with pytest.raises(ValueError, match="method must be"):
        gh.api_request("user", method="TRACE")


def test_api_request_reports_non_json_without_crashing():
    gh, _ = _svc((0, "plain text body", ""))
    out = gh.api_request("some/endpoint")
    assert out["text"] == "plain text body"
    assert "data" not in out


def test_api_request_reports_an_empty_response_honestly():
    gh, _ = _svc((0, "", ""))
    assert gh.api_request("some/endpoint") == {
        "method": "GET", "endpoint": "some/endpoint", "status": "no content",
    }


def test_api_request_truncates_a_huge_non_json_response():
    gh, _ = _svc((0, "x" * 250_000, ""))
    out = gh.api_request("some/endpoint")
    assert out["status"].startswith("non-JSON response")
    assert len(out["text"]) == 200_000


def test_api_request_select_filter_must_be_one_line():
    gh, r = _svc((0, "[]", ""))
    gh.api_request("user/repos", select=".[].name")
    assert r.argv[-2:] == ["--jq", ".[].name"]
    with pytest.raises(ValueError, match="single line"):
        gh.api_request("user/repos", select=".[].name\n.[].id")
