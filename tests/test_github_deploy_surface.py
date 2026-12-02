"""Pages, deployment environments, deployments, and the transfer check.

These are the last endpoints that were reachable only from a terminal. The
assertions are on exact argv because a wrong flag only fails on the user's
machine.
"""

import json

import pytest

from backend.github.gh import GhService


class Recorder:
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

    @property
    def body(self):
        return json.loads(self.calls[-1]["stdin"])


def _svc(*payloads):
    r = Recorder(*payloads)
    return GhService(runner=r, executable="gh"), r


# -------------------------------------------------------------------- pages

def test_pages_get_is_a_plain_read():
    gh, r = _svc((0, json.dumps({"html_url": "https://x.pages.dev"}), ""))
    out = gh.pages_get("me/repo")
    assert out["html_url"].endswith("pages.dev")
    assert r.argv == ["gh", "api", "repos/me/repo/pages"]


def test_pages_create_sends_build_type_and_source_on_stdin():
    gh, r = _svc()
    gh.pages_create("me/repo", source_branch="gh-pages",
                    confirmation="create-pages:me/repo")
    call = r.calls[-1]
    assert call["argv"][:4] == ["gh", "api", "--method", "POST"]
    assert json.loads(call["stdin"]) == {
        "build_type": "legacy",
        "source": {"branch": "gh-pages", "path": "/"},
    }


def test_pages_create_needs_the_token_because_a_site_is_immediately_public():
    gh, _ = _svc()
    with pytest.raises(ValueError, match="create-pages:me/repo"):
        gh.pages_create("me/repo", confirmation="yes")


def test_pages_create_rejects_an_unknown_build_type():
    gh, _ = _svc()
    with pytest.raises(ValueError, match="build type must be"):
        gh.pages_create("me/repo", build_type="magic", confirmation="create-pages:me/repo")


def test_pages_create_without_a_branch_sends_no_source():
    gh, r = _svc()
    gh.pages_create("me/repo", build_type="workflow", confirmation="create-pages:me/repo")
    assert json.loads(r.calls[-1]["stdin"]) == {"build_type": "workflow"}


def test_pages_update_refuses_an_empty_change():
    gh, _ = _svc()
    with pytest.raises(ValueError, match="nothing to change"):
        gh.pages_update("me/repo", confirmation="update-pages:me/repo")


def test_pages_delete_needs_the_token():
    gh, r = _svc()
    with pytest.raises(ValueError, match="delete-pages:me/repo"):
        gh.pages_delete("me/repo", confirmation="x")
    gh.pages_delete("me/repo", confirmation="delete-pages:me/repo")
    assert r.argv == ["gh", "api", "--method", "DELETE", "repos/me/repo/pages"]


def test_pages_builds_read_the_builds_collection_and_its_latest_entry():
    gh, r = _svc()
    gh.pages_builds("me/repo")
    assert r.argv == ["gh", "api", "repos/me/repo/pages/builds"]
    gh.pages_build_latest("me/repo")
    assert r.argv == ["gh", "api", "repos/me/repo/pages/builds/latest"]


def test_a_pages_404_names_the_two_real_causes():
    """A bare 'Not Found' makes an ordinary unconfigured-Pages situation look
    like a bug. The user is told what to check."""
    from backend.github.gh import GhError
    gh, _ = _svc((1, "", "gh: Not Found (HTTP 404)"))
    with pytest.raises(GhError) as caught:
        gh.pages_get("me/repo")
    message = str(caught.value)
    assert "not" in message and "enabled" in message
    assert "me/repo/pages" in message


def test_pages_404_explanation_does_not_swallow_other_failures():
    from backend.github.gh import GhError
    gh, _ = _svc((1, "", "gh: Server Error (HTTP 500)"))
    with pytest.raises(GhError) as caught:
        gh.pages_get("me/repo")
    assert "500" in str(caught.value)


def test_requesting_a_rebuild_needs_the_token():
    gh, r = _svc()
    with pytest.raises(ValueError, match="rebuild-pages:me/repo"):
        gh.pages_build_request("me/repo", confirmation="x")
    gh.pages_build_request("me/repo", confirmation="rebuild-pages:me/repo")
    assert r.argv == ["gh", "api", "--method", "POST", "repos/me/repo/pages/builds"]


# ------------------------------------------------------------- environments

def test_environment_names_are_encoded_into_the_path():
    """`production/us` is one segment to the API; an unencoded slash would
    address a different environment."""
    gh, r = _svc()
    gh.environment_get("me/repo", "production/us")
    assert r.argv == ["gh", "api", "repos/me/repo/environments/production%2Fus"]


def test_environment_update_sends_the_documented_protection_shape():
    gh, r = _svc()
    gh.environment_update("me/repo", "production", wait_timer=30,
                          prevent_self_review=True,
                          reviewers='[{"type":"User","id":1}]',
                          deployment_branch_policy='{"protected_branches":true}',
                          confirmation="set-environment:me/repo:production")
    call = r.calls[-1]
    assert call["argv"][:4] == ["gh", "api", "--method", "PUT"]
    body = json.loads(call["stdin"])
    assert body["wait_timer"] == 30
    assert body["prevent_self_review"] is True
    assert body["reviewers"] == [{"type": "User", "id": 1}]
    assert body["deployment_branch_policy"] == {"protected_branches": True}


def test_environment_wait_timer_is_bounded():
    gh, r = _svc()
    gh.environment_update("me/repo", "prod", wait_timer=999999,
                          confirmation="set-environment:me/repo:prod")
    assert json.loads(r.calls[-1]["stdin"])["wait_timer"] == 43200


def test_environment_reviewers_must_be_an_array_of_objects():
    gh, _ = _svc()
    with pytest.raises(ValueError, match="array of objects"):
        gh.environment_update("me/repo", "prod", reviewers='["octocat"]',
                              confirmation="set-environment:me/repo:prod")


def test_environment_branch_policy_rejects_unknown_fields():
    gh, _ = _svc()
    with pytest.raises(ValueError, match="unknown deployment branch policy"):
        gh.environment_update("me/repo", "prod",
                              deployment_branch_policy='{"protected_branch":true}',
                              confirmation="set-environment:me/repo:prod")


def test_environment_delete_needs_the_token():
    gh, r = _svc()
    with pytest.raises(ValueError, match="delete-environment:me/repo:prod"):
        gh.environment_delete("me/repo", "prod", confirmation="x")
    gh.environment_delete("me/repo", "prod", confirmation="delete-environment:me/repo:prod")
    assert r.argv == ["gh", "api", "--method", "DELETE", "repos/me/repo/environments/prod"]


def test_environment_token_quotes_the_name_as_typed():
    gh, r = _svc()
    with pytest.raises(ValueError, match=r"set-environment:me/repo:production/us"):
        gh.environment_update("me/repo", "production/us",
                              confirmation="set-environment:me/repo:production%2Fus")
    gh.environment_update("me/repo", "production/us", confirmation="set-environment:me/repo:production/us")
    assert any("environments/production%2Fus" in part for part in r.argv)


# -------------------------------------------------------------- deployments

def test_deployment_list_puts_the_filter_in_a_query_arg_not_the_path():
    """A `?` in the path is rejected by the path validator on purpose."""
    gh, r = _svc()
    gh.deployment_list("me/repo", environment="production")
    assert r.argv == ["gh", "api", "repos/me/repo/deployments", "-f",
                      "environment=production", "--paginate"]


def test_deployment_list_without_a_filter_adds_no_query_arg():
    gh, r = _svc()
    gh.deployment_list("me/repo")
    assert "-f" not in r.argv


def test_deployment_create_sends_ref_and_optional_context():
    gh, r = _svc()
    gh.deployment_create("me/repo", ref="main", deployment="build",
                         environment="production", description="v1.2.3")
    body = json.loads(r.calls[-1]["stdin"])
    assert body["ref"] == "main"
    assert body["required_contexts"] == {"contexts": ["build"]}
    assert body["environment"] == "production"
    assert body["description"] == "v1.2.3"
    assert body["auto_merge"] is False


def test_deployment_create_rejects_a_bad_ref():
    gh, _ = _svc()
    with pytest.raises(ValueError, match="invalid ref"):
        gh.deployment_create("me/repo", ref="--upload-pack=evil")


def test_deployment_status_rejects_an_unknown_state():
    gh, _ = _svc()
    with pytest.raises(ValueError, match="state must be one of"):
        gh.deployment_status_create("me/repo", 7, state="vibes")


def test_deployment_status_requires_real_urls():
    gh, _ = _svc()
    with pytest.raises(ValueError, match="must be an http or https URL"):
        gh.deployment_status_create("me/repo", 7, state="success",
                                    target_url="javascript:alert(1)")


def test_deployment_status_create_posts_to_the_statuses_collection():
    gh, r = _svc()
    gh.deployment_status_create("me/repo", 7, state="success",
                                target_url="https://example.com",
                                environment_url="https://example.com/app")
    call = r.calls[-1]
    assert call["argv"][:4] == ["gh", "api", "--method", "POST"]
    assert call["argv"][4] == "repos/me/repo/deployments/7/statuses"
    body = json.loads(call["stdin"])
    assert body["state"] == "success"
    assert body["target_url"] == "https://example.com"
    # `environment_url` is GitHub's own field name and the argument's name. It
    # used to be sent as `log_url`, a different field pointing at the build log,
    # so the environment URL was never recorded and the log link pointed at the
    # deployed app. The old assertion here encoded that mismatch.
    assert body["environment_url"] == "https://example.com/app"
    assert "log_url" not in body


# --------------------------------------------------------- transfer check

def test_transfer_check_reports_the_current_owner_not_a_guess():
    gh, r = _svc((0, json.dumps({"full_name": "acme/repo",
                                 "owner": {"login": "acme"}}), ""))
    out = gh.repo_transfer_check("me/repo")
    assert out == {"requested": "me/repo", "current_owner": "acme",
                   "full_name": "acme/repo", "transferred": True}
    assert r.argv == ["gh", "api", "repos/me/repo"]


def test_transfer_check_says_not_transferred_while_it_still_sits_with_the_sender():
    gh, _ = _svc((0, json.dumps({"full_name": "me/repo",
                                 "owner": {"login": "me"}}), ""))
    out = gh.repo_transfer_check("me/repo")
    assert out["transferred"] is False


def test_transfer_check_survives_a_non_repository_reply():
    gh, _ = _svc((0, json.dumps([1, 2]), ""))
    assert gh.repo_transfer_check("me/repo")["full_name"] is None
