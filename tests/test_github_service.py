import json
import pytest
from backend.github.gh import GhService


class FakeRunner:
    def __init__(self):
        self.calls=[]
    def __call__(self, argv, *, env, timeout, stdin=None):
        self.calls.append({"argv":argv,"env":env,"timeout":timeout,"stdin":stdin})
        if "--json" in argv:
            return 0, json.dumps([{"nameWithOwner":"me/repo"}]), ""
        return 0, "https://github.com/me/repo\n", ""


def test_auth_login_uses_browser_flow_and_hostname():
    r=FakeRunner(); gh=GhService(runner=r, executable="gh")
    gh.auth_login("ghe.example.com")
    assert r.calls[-1]["argv"] == ["gh","auth","login","--hostname","ghe.example.com","--web","--git-protocol","https"]


def test_auth_login_token_pipes_token_via_stdin_only():
    r=FakeRunner(); gh=GhService(runner=r, executable="gh")
    gh.auth_login_token("ghp_secret123", "github.com")
    call=r.calls[-1]
    assert call["argv"] == ["gh","auth","login","--hostname","github.com","--git-protocol","https","--with-token"]
    assert call["stdin"] == "ghp_secret123"
    assert "ghp_secret123" not in " ".join(call["argv"])
    assert all("ghp_secret123" not in str(v) for v in call["env"].values())
    with pytest.raises(ValueError): gh.auth_login_token("  ", "github.com")
    with pytest.raises(ValueError): gh.auth_login_token("has space", "github.com")


def test_auth_login_token_error_never_echoes_token():
    def bad_runner(argv, *, env, timeout, stdin=None):
        return 1, "", "Bad credentials"
    gh=GhService(runner=bad_runner, executable="gh")
    with pytest.raises(Exception) as exc:
        gh.auth_login_token("ghp_secret123", "github.com")
    assert "ghp_secret123" not in str(exc.value)


def test_rate_limit_parses_core_and_search_buckets():
    from backend.search.github import GitHubClient, GitHubAPIError

    class StubClient(GitHubClient):
        def __init__(self, payload=None, error=None):
            super().__init__(token="t")
            self.payload = payload
            self.error = error

        def _get(self, path, *, accept="application/vnd.github+json"):
            assert path == "/rate_limit"
            if self.error:
                raise GitHubAPIError(self.error)
            return self.payload

    ok = StubClient({"resources": {"core": {"limit": 5000, "remaining": 4890, "reset": 1700000000},
                                   "search": {"limit": 30, "remaining": 28, "reset": 1700000060}}}).rate_limit()
    assert ok == {"ok": True, "core": {"limit": 5000, "remaining": 4890, "reset": 1700000000},
                  "search": {"limit": 30, "remaining": 28, "reset": 1700000060}, "authenticated": True}
    bad = StubClient(error="HTTP Error 403: rate limited").rate_limit()
    assert bad["ok"] is False and "reason" in bad


def test_repo_create_from_source_and_push():
    r=FakeRunner(); gh=GhService(runner=r, executable="gh")
    gh.repo_create("me/new", visibility="private", description="x", source="/tmp/project", remote="origin", push=True)
    argv=r.calls[-1]["argv"]
    assert argv[:4] == ["gh","repo","create","me/new"]
    assert "--private" in argv and "--source" in argv and "/tmp/project" in argv and "--push" in argv


def test_repo_rename_and_delete_require_exact_confirmations():
    r=FakeRunner(); gh=GhService(runner=r, executable="gh")
    with pytest.raises(ValueError): gh.repo_rename("me/old","new",confirmation="yes")
    gh.repo_rename("me/old","new",confirmation="rename:me/old->new")
    assert r.calls[-1]["argv"] == ["gh","repo","rename","-R","me/old","new","--yes"]
    with pytest.raises(ValueError): gh.repo_delete("me/new",confirmation=None)
    gh.repo_delete("me/new",confirmation="delete:me/new")
    assert r.calls[-1]["argv"] == ["gh","repo","delete","me/new","--yes"]


def test_pr_issue_release_and_actions_are_explicit_argv():
    r=FakeRunner(); gh=GhService(runner=r, executable="gh")
    gh.pr_create("me/repo", title="Fix", body="Body", base="main", head="feature/x", draft=True)
    assert r.calls[-1]["argv"] == ["gh","pr","create","-R","me/repo","--title","Fix","--body","Body","--base","main","--head","feature/x","--draft"]
    gh.issue_create("me/repo", title="Bug", body="broken")
    assert r.calls[-1]["argv"] == ["gh","issue","create","-R","me/repo","--title","Bug","--body","broken"]
    gh.release_create("me/repo","v1.0.0",title="v1",notes="notes",verify_tag=True)
    assert r.calls[-1]["argv"] == ["gh","release","create","v1.0.0","-R","me/repo","--title","v1","--notes","notes","--verify-tag"]
    gh.workflow_run("me/repo","ci.yml",ref="main")
    assert r.calls[-1]["argv"] == ["gh","workflow","run","ci.yml","-R","me/repo","--ref","main"]


def test_repo_view_requests_permission_fields():
    r=FakeRunner(); gh=GhService(runner=r, executable="gh")
    gh.repo_view("me/repo")
    argv=r.calls[-1]["argv"]
    fields=argv[argv.index("--json")+1]
    assert "viewerPermission" in fields and "viewerCanAdminister" in fields and "viewerPossibleCommitEmails" in fields


def test_secret_environment_is_not_forwarded():
    r=FakeRunner(); gh=GhService(runner=r, executable="gh")
    gh.version(parent_env={"PATH":"/bin","GH_TOKEN":"x","GITHUB_TOKEN":"y","HOME":"/tmp"})
    env=r.calls[-1]["env"]
    assert "GH_TOKEN" not in env and "GITHUB_TOKEN" not in env


def test_secret_set_uses_stdin_not_command_line():
    r=FakeRunner(); gh=GhService(runner=r, executable="gh")
    gh.secret_set("me/repo","API_TOKEN","super-secret")
    call=r.calls[-1]
    assert "super-secret" not in call["argv"]
    assert call["stdin"] == "super-secret"
    assert call["argv"] == ["gh","secret","set","API_TOKEN","-R","me/repo"]


def test_option_like_repo_selector_rejected():
    gh=GhService(runner=FakeRunner(), executable="gh")
    with pytest.raises(ValueError): gh.repo_view("--help")


class FakeApiRunner:
    def __init__(self, payload):
        self.payload = payload
        self.calls = []

    def __call__(self, argv, *, env, timeout, stdin=None):
        self.calls.append({"argv": argv, "env": env, "timeout": timeout, "stdin": stdin})
        return 0, json.dumps(self.payload), ""


def test_ruleset_list_uses_gh_api_rulesets_endpoint():
    r = FakeApiRunner([{"id": 1, "name": "main protection", "enforcement": "active"}])
    gh = GhService(runner=r, executable="gh")
    result = gh.ruleset_list("me/repo")
    assert result[0]["name"] == "main protection"
    assert r.calls[-1]["argv"] == ["gh", "api", "repos/me/repo/rulesets", "--paginate"]


def test_collaborator_invitations_list_and_cancel():
    r = FakeApiRunner([{"id": 42, "invitee": {"login": "amit"}}])
    gh = GhService(runner=r, executable="gh")
    result = gh.collaborator_invitations("me/repo")
    assert result[0]["id"] == 42
    gh.collaborator_invitation_cancel("me/repo", 42)
    assert r.calls[-1]["argv"] == ["gh", "api", "--method", "DELETE", "repos/me/repo/invitations/42"]


class TestRealGhCliCompatibility:
    """Flags and error wording checked against the real `gh` binary.

    `gh ssh-key list --json` and `gh auth setup-git --git-protocol` do not exist
    in gh 2.x; both failed on every machine with "unknown flag". These paths were
    only ever exercised against a fake runner, so nothing caught them.
    """

    @staticmethod
    def _svc(*payloads):
        calls = []

        def runner(argv, *, env=None, timeout=None, stdin=None):
            calls.append(argv)
            return payloads[min(len(calls) - 1, len(payloads) - 1)]

        return GhService(runner=runner, executable="gh"), calls

    def test_ssh_key_list_sends_no_json_flag(self):
        svc, calls = self._svc((0, "ssh-ed25519 AAAAC3Nz laptop", ""))
        rows = svc.ssh_key_list()
        assert "--json" not in calls[0]
        assert rows[0]["key"] == "ssh-ed25519"
        assert rows[0]["title"] == "AAAAC3Nz"
        assert rows[0]["account"] == "laptop"

    def test_setup_git_credentials_sends_no_git_protocol_flag(self):
        svc, calls = self._svc((0, "", ""))
        svc.setup_git_credentials(protocol="https")
        assert "--git-protocol" not in calls[0]
        assert "--hostname" in calls[0]
        assert "setup-git" in calls[0]

    def test_a_missing_scope_becomes_an_instruction(self):
        raw = ('warning:  HTTP 404: Not Found (https://api.github.com/user/keys?per_page=100)\n'
               'This API operation needs the "admin:public_key" scope. To request it, run:  '
               'gh auth refresh -h github.com -s admin:public_key')
        svc, _ = self._svc((1, "", raw))
        with pytest.raises(Exception) as ctx:
            svc.ssh_key_list()
        message = str(ctx.value)
        assert "admin:public_key" in message
        assert "gh auth refresh -h github.com -s admin:public_key" in message
        assert "HTTP 404" not in message

    def test_the_requires_wording_is_also_matched(self):
        raw = ('This API operation requires the "delete_repo" scope. To request it, run:  '
               'gh auth refresh -h github.com -s delete_repo')
        svc, _ = self._svc((1, "", raw))
        with pytest.raises(Exception) as ctx:
            svc.repo_delete(repo="o/r", confirmation="delete:o/r")
        assert "delete_repo" in str(ctx.value)

    def test_an_unrelated_error_is_left_alone(self):
        svc, _ = self._svc((1, "", "HTTP 403: Upgrade to GitHub Pro or make this repository public."))
        with pytest.raises(Exception) as ctx:
            svc.ruleset_list(repo="o/r")
        assert "GitHub Pro" in str(ctx.value)
