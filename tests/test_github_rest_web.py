"""The REST console is the one place in the app where a user supplies a path
and a body, so the web layer is where a mistake must fail loudly rather than
reaching `gh`. These cases pin the envelope handling: unknown operations,
wrong argument names, and confirmations that must survive the round trip.
"""

import json
import unittest

from backend.web import GITHUB_ACTIONS, Application


class _FakeSearch:
    def status(self, *, query="", configured_model=None):
        return {"ok": True}


class _FakeGh:
    """Records calls and echoes back enough for the UI shape to be checked."""

    def __init__(self):
        self.calls = []

    def api_request(self, endpoint, *, method="GET", body="", select="",
                    paginate=False, confirmation=None):
        self.calls.append(("api_request", endpoint, method, body, select, paginate, confirmation))
        if method == "DELETE" and confirmation != f"api-delete:DELETE {endpoint}":
            raise ValueError(f"confirmation must equal api-delete:DELETE {endpoint}")
        return {"method": method, "endpoint": endpoint, "data": {"ok": True}}

    def gist_create(self, description, files, *, public=False):
        self.calls.append(("gist_create", description, files, public))
        return {"id": "abc123", "html_url": "https://gist.github.com/abc123"}

    def gist_delete(self, gist_id, *, confirmation):
        self.calls.append(("gist_delete", gist_id, confirmation))
        if confirmation != f"delete-gist:{gist_id}":
            raise ValueError(f"confirmation must equal delete-gist:{gist_id}")
        return {"ok": True}

    def branch_protection_set(self, repo, branch, *, confirmation, **kwargs):
        self.calls.append(("branch_protection_set", repo, branch, confirmation))
        if confirmation != f"set-protection:{repo}:{branch}":
            raise ValueError(f"confirmation must equal set-protection:{repo}:{branch}")
        return {"ok": True}

    def codespace_list(self):
        self.calls.append(("codespace_list",))
        return [{"name": "my box", "state": "Available"}]

    def org_list(self):
        self.calls.append(("org_list",))
        return [{"login": "acme"}]

    def repo_transfer(self, repo, new_owner, *, team_ids="", confirmation=None):
        self.calls.append(("repo_transfer", repo, new_owner, confirmation))
        if confirmation != f"transfer:{repo}->{new_owner}":
            raise ValueError(f"confirmation must equal transfer:{repo}->{new_owner}")
        return {"full_name": f"{new_owner}/moved"}

    def repo_transfer_check(self, repo):
        self.calls.append(("repo_transfer_check", repo))
        return {"requested": repo, "current_owner": "me",
                "full_name": repo, "transferred": False}

    def pages_get(self, repo):
        self.calls.append(("pages_get", repo))
        return {"html_url": None, "status": "not_configured"}

    def environment_list(self, repo):
        self.calls.append(("environment_list", repo))
        return {"total_count": 0, "environments": []}

    def deployment_list(self, repo, *, environment="", limit=30):
        self.calls.append(("deployment_list", repo, environment))
        return []


class RestSurfaceWebTests(unittest.TestCase):
    def setUp(self):
        import tempfile
        from pathlib import Path
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.gh = _FakeGh()
        self.app = Application(settings_path=Path(self.tmp.name) / "settings.json",
                               search_engine=_FakeSearch(), gh_service=self.gh)

    def dispatch(self, path, body):
        return self.app.dispatch("POST", path, body=body,
                                 host="127.0.0.1:4711", token=self.app.api_token)

    def test_every_new_operation_is_reachable_through_the_action_route(self):
        """The UI can only call what this set allows, so a method that exists
        but is missing here is invisible in the app."""
        expected = {
            "gist_list", "gist_view", "gist_create", "gist_update", "gist_delete",
            "branch_protection_get", "branch_protection_set", "branch_protection_delete",
            "ruleset_view", "ruleset_create", "ruleset_update", "ruleset_delete",
            "org_list", "org_view", "org_members", "org_teams", "team_view",
            "team_add_member", "team_remove_member", "org_invitations", "org_invitation_cancel",
            "repo_transfer",
            "codespace_list", "codespace_view", "codespace_machines", "codespace_create",
            "codespace_start", "codespace_stop", "codespace_delete",
            "api_request",
            "pages_get", "pages_create", "pages_update", "pages_delete",
            "pages_builds", "pages_build_latest", "pages_build_request",
            "environment_list", "environment_get", "environment_update", "environment_delete",
            "deployment_list", "deployment_create", "deployment_statuses", "deployment_status_create",
            "repo_transfer_check",
        }
        self.assertTrue(expected.issubset(GITHUB_ACTIONS),
                        f"missing from GITHUB_ACTIONS: {sorted(expected - GITHUB_ACTIONS)}")

    def test_api_request_passes_every_argument_through(self):
        status, payload = self.dispatch("/api/github/action", {
            "operation": "api_request",
            "args": {"endpoint": "user/repos", "method": "GET",
                     "select": ".[].name", "paginate": True},
        })
        self.assertEqual(status, 200)
        self.assertEqual(payload["endpoint"], "user/repos")
        self.assertIn(("api_request", "user/repos", "GET", "", ".[].name", True, None),
                      self.gh.calls)

    def test_api_request_delete_without_the_token_is_a_400(self):
        status, _ = self.dispatch("/api/github/action", {
            "operation": "api_request",
            "args": {"endpoint": "repos/me/repo", "method": "DELETE"},
        })
        self.assertEqual(status, 400)

    def test_unknown_operation_is_still_rejected(self):
        status, _ = self.dispatch("/api/github/action",
                                  {"operation": "definitely_not_a_thing", "args": {}})
        self.assertEqual(status, 400)

    def test_wrong_argument_names_are_rejected_before_calling_gh(self):
        """A typo in an argument would otherwise raise TypeError deep inside
        the service and surface as an opaque 500."""
        status, _ = self.dispatch("/api/github/action", {
            "operation": "api_request", "args": {"endpoint": "user", "verb": "GET"},
        })
        self.assertEqual(status, 400)
        self.assertEqual(self.gh.calls, [])

    def test_gist_create_returns_the_created_gist(self):
        status, payload = self.dispatch("/api/github/action", {
            "operation": "gist_create",
            "args": {"description": "notes", "files": "a.txt\nhello\n", "public": True},
        })
        self.assertEqual(status, 200)
        self.assertEqual(payload["id"], "abc123")

    def test_gist_delete_confirmation_survives_the_round_trip(self):
        status, payload = self.dispatch("/api/github/action", {
            "operation": "gist_delete",
            "args": {"gist_id": "abc123", "confirmation": "delete-gist:abc123"},
        })
        self.assertEqual(status, 200)
        self.assertEqual(payload, {"ok": True})

    def test_branch_protection_set_confirmation_survives(self):
        status, _ = self.dispatch("/api/github/action", {
            "operation": "branch_protection_set",
            "args": {"repo": "me/repo", "branch": "main", "require_reviews": True,
                     "confirmation": "set-protection:me/repo:main"},
        })
        self.assertEqual(status, 200)

    def test_transfer_confirmation_survives(self):
        status, payload = self.dispatch("/api/github/action", {
            "operation": "repo_transfer",
            "args": {"repo": "me/repo", "new_owner": "acme",
                     "confirmation": "transfer:me/repo->acme"},
        })
        self.assertEqual(status, 200)
        self.assertEqual(payload["full_name"], "acme/moved")

    def test_transfer_check_reports_where_the_repository_actually_is(self):
        status, payload = self.dispatch("/api/github/action", {
            "operation": "repo_transfer_check", "args": {"repo": "me/repo"},
        })
        self.assertEqual(status, 200)
        self.assertFalse(payload["transferred"])

    def test_pages_and_deployment_reads_pass_through(self):
        status, payload = self.dispatch("/api/github/action",
                                        {"operation": "pages_get", "args": {"repo": "me/repo"}})
        self.assertEqual(status, 200)
        self.assertEqual(payload["status"], "not_configured")
        status, payload = self.dispatch("/api/github/action",
                                        {"operation": "environment_list", "args": {"repo": "me/repo"}})
        self.assertEqual(status, 200)
        self.assertEqual(payload["environments"], [])
        status, payload = self.dispatch("/api/github/action", {
            "operation": "deployment_list", "args": {"repo": "me/repo", "environment": "prod"},
        })
        self.assertEqual(status, 200)
        self.assertEqual(payload, [])
        self.assertIn(("deployment_list", "me/repo", "prod"), self.gh.calls)

    def test_read_only_new_operations_return_lists_untouched(self):
        status, payload = self.dispatch("/api/github/action", {"operation": "codespace_list", "args": {}})
        self.assertEqual(status, 200)
        self.assertEqual(payload[0]["name"], "my box")
        status, payload = self.dispatch("/api/github/action", {"operation": "org_list", "args": {}})
        self.assertEqual(status, 200)
        self.assertEqual(payload[0]["login"], "acme")

    def test_client_token_is_optional_but_must_be_a_non_empty_string(self):
        status, _ = self.dispatch("/api/github/action",
                                  {"operation": "codespace_list", "args": {}, "client_token": "op-1"})
        self.assertEqual(status, 200)
        status, _ = self.dispatch("/api/github/action",
                                  {"operation": "codespace_list", "args": {}, "client_token": "  "})
        self.assertEqual(status, 400)


if __name__ == "__main__":
    unittest.main()
