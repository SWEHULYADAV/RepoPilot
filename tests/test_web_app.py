from __future__ import annotations

import json
from pathlib import Path
import subprocess
import tempfile
import threading
import unittest
import urllib.error
import urllib.request

from backend.version import VERSION
from backend.web import Application, start_server


class FakeSearch:
    def search(self, task: str, *, limit: int = 10):
        return {"intent": {"task": task}, "queries": [task], "results": [{"full_name": "owner/repo", "score": 91.2}], "errors": [], "coverage": {"returned": 1}}


class FakeGh:
    def __init__(self):
        self.calls = []

    def auth_status(self):
        self.calls.append(("auth_status",))
        return {"hosts": {"github.com": {"state": "authenticated"}}}

    def repo_view(self, repo):
        self.calls.append(("repo_view", repo))
        return {"nameWithOwner": repo}

    def repo_delete(self, repo, *, confirmation):
        self.calls.append(("repo_delete", repo, confirmation))
        if confirmation != f"delete:{repo}":
            raise ValueError(f"confirmation must equal delete:{repo}")
        return "deleted"


class WebApplicationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        subprocess.run(["git", "init", "-b", "main"], cwd=self.repo, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        subprocess.run(["git", "config", "user.name", "Test User"], cwd=self.repo, check=True)
        subprocess.run(["git", "config", "user.email", "test@example.invalid"], cwd=self.repo, check=True)
        (self.repo / "a.txt").write_text("hello\n", encoding="utf-8")
        subprocess.run(["git", "add", "a.txt"], cwd=self.repo, check=True)
        subprocess.run(["git", "commit", "-m", "initial"], cwd=self.repo, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.gh = FakeGh()
        self.app = Application(
            settings_path=self.root / "settings.json",
            search_engine=FakeSearch(),
            gh_service=self.gh,
        )

    def tearDown(self):
        self.tmp.cleanup()

    def dispatch(self, method, path, body=None, host="127.0.0.1:4711"):
        return self.app.dispatch(method, path, body=body, host=host, token=self.app.api_token)

    def test_health_and_host_defense(self):
        status, payload = self.dispatch("GET", "/api/health")
        self.assertEqual(status, 200)
        self.assertEqual(payload["version"], VERSION)
        status, payload = self.dispatch("GET", "/api/health", host="evil.example")
        self.assertEqual(status, 403)
        self.assertIn("host", payload["error"].lower())

    def test_search_accepts_depth_and_models_with_strict_validation(self):
        status, _ = self.dispatch("POST", "/api/search", {"task": "find a Python CLI", "depth": "deep"})
        self.assertEqual(status, 200)
        status, _ = self.dispatch("POST", "/api/search", {"task": "find a Python CLI", "models": ["m-a", "m-b"]})
        self.assertEqual(status, 200)
        for bad in ({"task": "x", "depth": "deeper"}, {"task": "x", "depth": 3},
                    {"task": "x", "models": "m-a"}, {"task": "x", "models": [""]},
                    {"task": "x", "models": ["m-%d" % i for i in range(9)]},
                    {"task": "x", "models": [123]}):
            status, _ = self.dispatch("POST", "/api/search", bad)
            self.assertEqual(status, 400)

    def test_search_enhance_rewrites_task_and_reports_gaps(self):
        from backend.web import Application as WebApplication

        class EnhanceStub:
            def __init__(self):
                self.calls = []

            def search(self, task, *, limit=10, **kwargs):
                return {"results": []}

            def enhance(self, task, *, models=None):
                self.calls.append((task, models))
                return {"enhanced": task + " (enhanced)", "questions": ["q1"],
                        "assumptions": ["python"], "ai": {"enabled": True}}

        app = WebApplication(settings_path=self.root / "settings-enhance.json", search_engine=EnhanceStub())

        def dispatch(method, path, body=None):
            return app.dispatch(method, path, body=body, host="127.0.0.1:4711", token=app.api_token)

        status, payload = dispatch("POST", "/api/search/enhance", {"task": "tool", "models": ["m-a"]})
        self.assertEqual(status, 200)
        self.assertEqual(payload["enhanced"], "tool (enhanced)")
        self.assertEqual(payload["assumptions"], ["python"])
        self.assertEqual(app.search_engine.calls, [("tool", ["m-a"])])
        status, _ = dispatch("POST", "/api/search/enhance", {"task": "   "})
        self.assertEqual(status, 400)
        status, _ = dispatch("POST", "/api/search/enhance", {"task": "x", "models": "m-a"})
        self.assertEqual(status, 400)
        status, _ = dispatch("POST", "/api/search/enhance", {"stack": 1})
        self.assertEqual(status, 400)

    def test_browsercode_models_lists_verified_free_without_binary(self):
        from unittest.mock import patch
        from backend.search.providers.browsercode import BrowserCodeVerifier
        self.app.browsercode = BrowserCodeVerifier(
            catalog_loader=lambda: {"data": [
                {"id": "good-free", "cost": {"input": 0, "output": 0}},
                {"id": "paid", "cost": {"input": 1, "output": 0}},
            ]},
            dead_models_path=self.root / "dead.json",
            model_cache_path=self.root / "model-cache.json",
        )
        # This test is about catalog filtering. The verifier also filters against
        # bcode's local model registry, which would consult the real bcode and
        # drop the fake "good-free" id, so disable that filter here.
        with patch.object(BrowserCodeVerifier, "_bcode_resolvable_models",
                          lambda self, *, ttl_seconds=300.0: None):
            status, payload = self.dispatch("POST", "/api/browsercode/models", body={})
        self.assertEqual(status, 200)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["models"], ["good-free"])

    def test_search_quota_degrades_without_quota_capable_engine(self):
        status, payload = self.dispatch("POST", "/api/search/quota", body={})
        self.assertEqual(status, 200)
        self.assertFalse(payload["ok"])

    def test_search_requires_strict_task_payload(self):
        status, payload = self.dispatch("POST", "/api/search", {"task": "find a Python CLI", "limit": 5})
        self.assertEqual(status, 200)
        self.assertEqual(payload["results"][0]["full_name"], "owner/repo")
        status, payload = self.dispatch("POST", "/api/search", {"task": "x", "stack": 123})
        self.assertEqual(status, 400)
        status, payload = self.dispatch("POST", "/api/search", {"task": ["not", "text"]})
        self.assertEqual(status, 400)

    def test_project_library_and_status(self):
        status, payload = self.dispatch("POST", "/api/projects/add", {"path": str(self.repo), "favorite": True})
        self.assertEqual(status, 200)
        self.assertTrue(payload["projects"][0]["favorite"])
        status, payload = self.dispatch("GET", "/api/projects")
        self.assertEqual(status, 200)
        self.assertEqual(Path(payload["projects"][0]["path"]), self.repo.resolve())
        status, payload = self.dispatch("POST", "/api/git/action", {"path": str(self.repo), "operation": "status", "args": {}})
        self.assertEqual(status, 200)
        self.assertEqual(payload["branch"], "main")
        status, payload = self.dispatch("POST", "/api/projects/forget", {"path": str(self.repo)})
        self.assertEqual(status, 200)
        self.assertEqual(payload["projects"], [])

    def test_git_actions_are_allowlisted_and_type_checked(self):
        (self.repo / "a.txt").write_text("changed\n", encoding="utf-8")
        status, payload = self.dispatch("POST", "/api/git/action", {"path": str(self.repo), "operation": "stage", "args": {"paths": ["a.txt"]}})
        self.assertEqual(status, 200)
        self.assertTrue(payload["ok"])
        status, payload = self.dispatch("POST", "/api/git/action", {"path": str(self.repo), "operation": "commit", "args": {"message": "update"}})
        self.assertEqual(status, 200)
        self.assertEqual(len(payload["result"]), 40)
        status, _ = self.dispatch("POST", "/api/git/action", {"path": str(self.repo), "operation": "__dict__", "args": {}})
        self.assertEqual(status, 400)
        status, _ = self.dispatch("POST", "/api/git/action", {"path": str(self.repo), "operation": "stage", "args": {"paths": "a.txt"}})
        self.assertEqual(status, 400)

    def test_github_token_login_is_allowlisted_and_validated(self):
        from backend.web import Application as WebApplication

        class TokenGh(FakeGh):
            def __init__(self):
                super().__init__()
                self.token_calls = []

            def auth_login_token(self, token, host="github.com"):
                self.token_calls.append((token, host))
                if token == "bad":
                    raise ValueError("invalid token")
                return "logged in as testuser"

        gh = TokenGh()
        app = WebApplication(settings_path=self.root / "settings-token.json", search_engine=FakeSearch(), gh_service=gh)

        def dispatch(body):
            return app.dispatch("POST", "/api/github/action",
                                body={"operation": "auth_login_token", "args": body}, host="127.0.0.1:4711", token=app.api_token)

        status, payload = dispatch({"token": "ghp_abc123", "host": "github.com"})
        self.assertEqual(status, 200)
        self.assertEqual(gh.token_calls, [("ghp_abc123", "github.com")])
        status, payload = dispatch({"token": "bad", "host": "github.com"})
        self.assertEqual(status, 400)
        self.assertNotIn("ghp_abc123", payload.get("error", ""))

    def test_github_actions_are_separate_and_confirmation_survives(self):
        status, payload = self.dispatch("POST", "/api/github/action", {"operation": "repo_view", "args": {"repo": "owner/repo"}})
        self.assertEqual(status, 200)
        self.assertEqual(payload["nameWithOwner"], "owner/repo")
        status, payload = self.dispatch("POST", "/api/github/action", {"operation": "repo_delete", "args": {"repo": "owner/repo", "confirmation": "wrong"}})
        self.assertEqual(status, 400)
        status, payload = self.dispatch("POST", "/api/github/action", {"operation": "repo_delete", "args": {"repo": "owner/repo", "confirmation": "delete:owner/repo"}})
        self.assertEqual(status, 200)
        self.assertEqual(payload["result"], "deleted")


    def test_quick_push_route_is_explicit_and_safe(self):
        bare = self.root / "quick.git"
        subprocess.run(["git", "init", "--bare", "--initial-branch=main", str(bare)], cwd=self.root, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        (self.repo / "quick.txt").write_text("quick\n", encoding="utf-8")
        status, payload = self.dispatch("POST", "/api/git/quick-push", {
            "path": str(self.repo), "remote_url": str(bare), "name": "Quick User", "email": "quick@example.invalid",
            "branch_mode": "new", "new_branch": "feature/quick", "commit_message": "quick push",
        })
        self.assertEqual(status, 200, payload)
        self.assertTrue(payload["pushed"])
        self.assertEqual(payload["branch"], "feature/quick")
        ref = subprocess.run(["git", "show-ref", "--verify", "refs/heads/feature/quick"], cwd=bare, text=True, capture_output=True, check=True).stdout
        self.assertTrue(ref.strip())

    def test_actual_http_server_serves_health_and_rejects_hostile_host(self):
        server = start_server(self.app, host="127.0.0.1", port=0)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            port = server.server_address[1]
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=3) as response:
                data = json.loads(response.read().decode("utf-8"))
            self.assertEqual(data["version"], VERSION)
            req = urllib.request.Request(f"http://127.0.0.1:{port}/api/health", headers={"Host": "evil.example"})
            with self.assertRaises(urllib.error.HTTPError) as cm:
                urllib.request.urlopen(req, timeout=3)
            self.assertEqual(cm.exception.code, 403)
        finally:
            server.shutdown(); server.server_close(); thread.join(timeout=3)

    def test_actual_http_server_serves_static_ui_over_real_sockets(self):
        """Regression: static serving must respond over real HTTP, not just API routes.

        Guards against handler-flow bugs where '/' silently closes the connection
        (RemoteDisconnected) — the UI would show a blank page while all API
        tests still pass.
        """
        server = start_server(self.app, host="127.0.0.1", port=0)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            port = server.server_address[1]
            base = f"http://127.0.0.1:{port}"
            with urllib.request.urlopen(f"{base}/", timeout=3) as response:
                self.assertEqual(response.status, 200)
                body = response.read()
            self.assertIn(b"<!doctype html>", body.lower())
            for asset in ("/styles.css", "/app.js"):
                with urllib.request.urlopen(base + asset, timeout=3) as response:
                    self.assertEqual(response.status, 200)
                    self.assertTrue(response.read())
        finally:
            server.shutdown(); server.server_close(); thread.join(timeout=3)

    def test_browsercode_install_route_calls_installer_and_rediscovers_executable(self):
        import backend.web as web_module
        original = web_module.install_bcode
        try:
            web_module.install_bcode = lambda **kw: {"uv": "C:/x/uv.exe", "bcode": "C:/x/bcode.exe"}
            web_module._discover_executable = lambda: "C:/x/bcode.exe"
            status, payload = self.dispatch("POST", "/api/browsercode/install", body={})
            self.assertEqual(status, 200)
            self.assertTrue(payload["ok"])
            self.assertEqual(self.app.browsercode.executable, "C:/x/bcode.exe")
        finally:
            web_module.install_bcode = original

    def test_browsercode_install_route_surfaces_install_failure_as_400(self):
        import backend.web as web_module
        original = web_module.install_bcode
        try:
            def boom(**kw):
                raise OSError("network unreachable")
            web_module.install_bcode = boom
            status, payload = self.dispatch("POST", "/api/browsercode/install", body={})
            self.assertEqual(status, 400)
            self.assertIn("network unreachable", payload["error"])
        finally:
            web_module.install_bcode = original


if __name__ == "__main__":
    unittest.main()
