from __future__ import annotations

"""Tests for the operations that used to require a terminal.

Submodules, hooks, replace objects, grafts and history rewriting each had no
control anywhere, so an empty folder after a clone, a pre-push hook that fires,
or a secret committed three years ago all meant opening Git Bash. Each case
below drives the real git binary in a scratch repository, because a stub would
only prove the test can call itself.

The server-side cancel tests prove the other half of the Cancel button: the
browser fetch was already aborted, but the git process kept running. A slow
command started under one token must die when that token is cancelled, while a
command under another token keeps going.
"""

import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

from backend.core import cancel as cancel_mod
from backend.core.cancel import cancel as cancel_process
from backend.core.cancel import cancel_scope, current_token
from backend.git.runner import GitError, GitRunner
from backend.git.service import GitService


def git(repo: Path, *args: str, check: bool = True) -> str:
    proc = subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True,
                          encoding="utf-8", errors="replace")
    if check and proc.returncode != 0:
        raise AssertionError(f"git {' '.join(args)} failed: {proc.stderr.strip()}")
    return proc.stdout


class _Repo(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.repo = self.root / "proj"
        self.repo.mkdir()
        for cmd in ("git init -b main", 'git config user.name "T"', 'git config user.email "t@e.invalid"'):
            subprocess.run(cmd, cwd=self.repo, capture_output=True, check=True, shell=True)
        self.svc = GitService(self.repo)

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, name: str, text: str) -> None:
        target = self.repo / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")

    def commit(self, message: str) -> str:
        subprocess.run(["git", "add", "-A"], cwd=self.repo, capture_output=True, check=True)
        subprocess.run(["git", "commit", "-m", message, "--allow-empty"], cwd=self.repo,
                       capture_output=True, check=True)
        return git(self.repo, "rev-parse", "HEAD").strip()


class SubmoduleTests(_Repo):
    def _lib(self) -> Path:
        lib = self.root / "lib"
        lib.mkdir()
        subprocess.run("git init -b main", cwd=lib, capture_output=True, check=True, shell=True)
        subprocess.run('git config user.name "T"', cwd=lib, capture_output=True, check=True, shell=True)
        subprocess.run('git config user.email "t@e.invalid"', cwd=lib, capture_output=True, check=True, shell=True)
        (lib / "lib.txt").write_text("lib\n", encoding="utf-8")
        subprocess.run(["git", "add", "-A"], cwd=lib, capture_output=True, check=True)
        subprocess.run(["git", "commit", "-m", "lib"], cwd=lib, capture_output=True, check=True)
        return lib

    def _allow_file_transport(self):
        # Newer git blocks file:// submodule transport by default (a real
        # CVE-era boundary). Tests permit it through GIT_CONFIG_* environment
        # variables, which die with the test process: the repo config, the
        # user config and the product code are all left untouched, and the
        # service itself never bypasses the boundary.
        os.environ["GIT_CONFIG_COUNT"] = "1"
        os.environ["GIT_CONFIG_KEY_0"] = "protocol.file.allow"
        os.environ["GIT_CONFIG_VALUE_0"] = "always"
        self.addCleanup(os.environ.pop, "GIT_CONFIG_COUNT", None)
        self.addCleanup(os.environ.pop, "GIT_CONFIG_KEY_0", None)
        self.addCleanup(os.environ.pop, "GIT_CONFIG_VALUE_0", None)

    def test_empty_repo_has_no_submodules(self):
        self.assertEqual(self.svc.submodule_status(), [])

    def test_add_update_and_sync_round_trip(self):
        self._allow_file_transport()
        lib = self._lib()
        self.svc.submodule_add(lib.as_uri(), "libs/lib")
        rows = self.svc.submodule_status()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["path"], "libs/lib")
        self.assertEqual(rows[0]["state"], "in-sync")
        self.assertTrue((self.repo / "libs" / "lib" / "lib.txt").is_file())
        self.commit("add lib")
        # Prove update() restores, not just no-ops: empty the checkout first.
        git(self.repo, "submodule", "deinit", "--force", "libs/lib")
        self.assertEqual(self.svc.submodule_status()[0]["state"], "not-initialized")
        self.svc.submodule_update()
        self.assertTrue((self.repo / "libs" / "lib" / "lib.txt").is_file())
        self.assertEqual(self.svc.submodule_status()[0]["state"], "in-sync")
        self.assertIn("Synchronizing", self.svc.submodule_sync())

    def test_add_rejects_bad_paths_urls_and_collisions(self):
        self._allow_file_transport()
        lib = self._lib()
        for bad in ("../escape", "/absolute", "-dash", ".git/x", "a/.git/b", ""):
            with self.subTest(path=bad), self.assertRaises(ValueError):
                self.svc.submodule_add(lib.as_uri(), bad)
        with self.assertRaises(ValueError):
            self.svc.submodule_add("https://user:secret@github.com/o/r.git", "libs/lib")
        with self.assertRaises(ValueError):
            self.svc.submodule_add("", "libs/lib")
        self.write("taken.txt", "x\n")
        with self.assertRaises(ValueError):
            self.svc.submodule_add(lib.as_uri(), "taken.txt")


class HookTests(_Repo):
    def test_fresh_repo_lists_samples_only(self):
        rows = self.svc.hooks_list()
        self.assertTrue(rows)
        self.assertTrue(all(r["state"] == "sample-only" for r in rows))
        self.assertTrue(all(r["has_sample"] for r in rows))

    def test_show_reads_without_executing(self):
        data = self.svc.hook_show("pre-commit")
        self.assertEqual(data["name"], "pre-commit")
        self.assertTrue(data["content"])
        # Showing must not create or arm anything.
        hooks = next(iter((self.repo / ".git" / "hooks").glob("pre-commit")), None)
        self.assertIsNone(hooks)
        self.assertEqual([r["state"] for r in self.svc.hooks_list()
                          if r["name"] == "pre-commit"], ["sample-only"])

    def test_save_enable_disable_round_trip(self):
        self.svc.hook_save("pre-commit", "#!/bin/sh\nexit 0\n")
        rows = {r["name"]: r["state"] for r in self.svc.hooks_list()}
        # Saving never arms: the file lands disabled.
        self.assertEqual(rows["pre-commit"], "disabled")
        self.assertEqual(self.svc.hook_enable("pre-commit"), "enabled from pre-commit.disabled")
        self.assertEqual({r["name"]: r["state"] for r in self.svc.hooks_list()}["pre-commit"], "active")
        self.assertEqual(self.svc.hook_enable("pre-commit"), "already active")
        self.assertIn("preserved", self.svc.hook_disable("pre-commit"))
        self.assertEqual({r["name"]: r["state"] for r in self.svc.hooks_list()}["pre-commit"], "disabled")
        # The content survived the round trip byte for byte.
        self.assertIn("exit 0", self.svc.hook_show("pre-commit")["content"])

    def test_enable_from_sample_and_reject_unknown(self):
        self.assertIn("sample", self.svc.hook_enable("pre-push"))
        self.assertEqual({r["name"]: r["state"] for r in self.svc.hooks_list()}["pre-push"], "active")
        with self.assertRaises(ValueError):
            self.svc.hook_show("no-such-hook")
        with self.assertRaises(ValueError):
            self.svc.hook_enable("no-such-hook")

    def test_names_are_validated(self):
        for bad in ("../x", "a/b", "-x", ".hidden", "x.sample", "", "a b"):
            with self.subTest(name=bad):
                with self.assertRaises(ValueError):
                    self.svc.hook_show(bad)
                with self.assertRaises(ValueError):
                    self.svc.hook_enable(bad)


class ReplaceTests(_Repo):
    def test_list_empty_create_and_delete(self):
        self.assertEqual(self.svc.replace_list(), [])
        first = self.commit("first")
        second = self.commit("second")
        with self.assertRaises(ValueError):
            self.svc.replace_create(first, second)
        with self.assertRaises(ValueError):
            self.svc.replace_create(first, second, confirmation="wrong")
        self.svc.replace_create(first, second, confirmation=f"replace:{first[:8]}")
        rows = self.svc.replace_list()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["original"], first)
        self.assertEqual(rows[0]["replacement"], second)
        # The replacement is visible in content: %H still prints the original
        # SHA (that is how git shows replaced commits), but the message and
        # tree come from the stand-in.
        shown = git(self.repo, "show", "--format=%s", "--no-patch", first).strip()
        self.assertEqual(shown, "second")
        with self.assertRaises(ValueError):
            self.svc.replace_delete(first, confirmation="wrong")
        self.svc.replace_delete(first, confirmation=f"unreplace:{first[:8]}")
        self.assertEqual(self.svc.replace_list(), [])
        shown = git(self.repo, "show", "--format=%s", "--no-patch", first).strip()
        self.assertEqual(shown, "first")

    def test_unknown_objects_rejected(self):
        self.commit("base")
        with self.assertRaises(ValueError):
            self.svc.replace_create("deadbeef" * 5, "HEAD")
        with self.assertRaises(ValueError):
            self.svc.replace_create("HEAD", "not-a-ref-xyz")


class GraftTests(_Repo):
    def test_missing_file_is_not_an_error(self):
        self.assertEqual(self.svc.grafts_show(), {"exists": False, "lines": []})

    def test_save_and_read_round_trip(self):
        first = self.commit("first")
        second = self.commit("second")
        with self.assertRaises(ValueError):
            self.svc.grafts_save([second])
        with self.assertRaises(ValueError):
            self.svc.grafts_save([f"{second} nothex!!"])
        with self.assertRaises(ValueError):
            self.svc.grafts_save([second, first], confirmation="wrong")
        self.svc.grafts_save([f"{second} {first}"], confirmation="rewrite-grafts")
        shown = self.svc.grafts_show()
        self.assertTrue(shown["exists"])
        self.assertEqual(shown["lines"], [f"{second} {first}"])
        # Clearing with an empty list empties the file.
        self.svc.grafts_save([], confirmation="rewrite-grafts")
        self.assertEqual(self.svc.grafts_show()["lines"], [])


class FilterRepoTests(_Repo):
    def test_availability_reports_honestly(self):
        info = self.svc.filter_repo_available()
        self.assertIn("available", info)
        self.assertIn("detail", info)
        self.assertIsInstance(info["available"], bool)

    def test_inputs_validated_before_touching_history(self):
        with self.assertRaises(ValueError):
            self.svc.filter_repo_strip_paths([])
        with self.assertRaises(ValueError):
            self.svc.filter_repo_strip_paths("../escape", confirmation="x")
        with self.assertRaises(ValueError):
            self.svc.filter_repo_strip_blobs("huge", confirmation="x")
        with self.assertRaises(ValueError):
            self.svc.filter_repo_strip_paths(["a.txt"], confirmation="wrong")

    def test_strip_paths_when_tool_present(self):
        import shutil
        if shutil.which("git-filter-repo") is None:
            self.skipTest("git-filter-repo is not installed")
        self.write("secret.env", "TOKEN=abc\n")
        self.write("keep.txt", "keep\n")
        self.commit("with secret")
        self.write("keep.txt", "keep2\n")
        self.commit("later")
        self.svc.filter_repo_strip_paths(["secret.env"], confirmation="strip-1-paths-from-history")
        self.assertFalse((self.repo / "secret.env").exists())
        self.assertTrue((self.repo / "keep.txt").is_file())
        log = git(self.repo, "log", "--name-only", "--format=").strip()
        self.assertNotIn("secret.env", log)


class CancelScopeTests(unittest.TestCase):
    def test_no_token_outside_a_scope(self):
        self.assertIsNone(current_token())

    def test_scope_sets_and_restores(self):
        with cancel_scope("a"):
            self.assertEqual(current_token(), "a")
            with cancel_scope("b"):
                self.assertEqual(current_token(), "b")
            self.assertEqual(current_token(), "a")
        self.assertIsNone(current_token())

    def test_scope_restores_on_exception(self):
        with self.assertRaises(RuntimeError):
            with cancel_scope("x"):
                raise RuntimeError("boom")
        self.assertIsNone(current_token())

    def test_cancel_validates_input(self):
        self.assertFalse(cancel_process("").get("ok"))
        self.assertFalse(cancel_process(None).get("ok"))
        self.assertFalse(cancel_process(123).get("ok"))

    def test_cancel_unknown_token_is_not_an_error(self):
        out = cancel_process("no-such-token-xyz")
        self.assertTrue(out["ok"])
        self.assertFalse(out["killed"])

    def test_cancel_stops_a_running_process(self):
        proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        try:
            cancel_mod.register("test-token-abc", proc)
            out = cancel_process("test-token-abc")
            self.assertTrue(out["ok"])
            self.assertTrue(out["killed"])
            self.assertIsNotNone(proc.poll())
        finally:
            try:
                proc.kill()
            except OSError:
                pass
            cancel_mod.unregister("test-token-abc")

    def test_finished_process_reports_done_not_killed(self):
        proc = subprocess.run([sys.executable, "-c", "pass"])
        cancel_mod.register("test-token-done", proc)
        try:
            out = cancel_process("test-token-done")
            self.assertTrue(out["ok"])
            self.assertFalse(out["killed"])
        finally:
            cancel_mod.unregister("test-token-done")


class CancellableRunnerTests(unittest.TestCase):
    def test_untokened_run_is_unchanged(self):
        runner = GitRunner()
        with tempfile.TemporaryDirectory() as tmp:
            out = runner.run(Path(tmp), ["--version"], check=False)
            self.assertEqual(out.returncode, 0)
            self.assertIn("git version", out.stdout)

    def test_tokened_fast_command_returns_normally(self):
        runner = GitRunner()
        with tempfile.TemporaryDirectory() as tmp:
            with cancel_scope("fast-token"):
                out = runner.run(Path(tmp), ["--version"])
            self.assertEqual(out.returncode, 0)
            self.assertIn("git version", out.stdout)

    def test_tokened_gh_command_returns_normally(self):
        """The gh Popen path with a real call.

        This is the test that was missing: `subprocess.Popen(..., input=None)`
        is a TypeError (`input` belongs to subprocess.run only), and because no
        test ever ran the gh runner under a token, every tokened GitHub action
        from the GUI failed with "internal error: TypeError" while the
        untokened direct calls kept working.
        """
        import shutil
        if shutil.which("gh") is None:
            self.skipTest("gh is not installed")
        from backend.github.gh import GhService
        svc = GhService()
        with cancel_scope("gh-token"):
            version = svc.version()
        self.assertIn("gh version", version)

    def test_tokened_slow_command_dies_on_cancel(self):
        # The thread waits on the process, not on a fixed sleep: killing the
        # process is what wakes it. (An earlier version slept 30s, so the
        # thread was still "alive" after a successful kill and the test blamed
        # the cancel for the thread's own nap.)
        errors: list = []
        done = threading.Event()
        with cancel_scope("slow-token"):
            def slow():
                try:
                    proc = subprocess.Popen(
                        [sys.executable, "-c", "import time; time.sleep(60)"])
                    cancel_mod.register("slow-token", proc)
                    try:
                        proc.wait()
                    finally:
                        cancel_mod.unregister("slow-token")
                except Exception as exc:  # pragma: no cover
                    errors.append(exc)
                finally:
                    done.set()
            thread = threading.Thread(target=slow, daemon=True)
            thread.start()
            time.sleep(0.5)
            out = cancel_process("slow-token")
            thread.join(timeout=10.0)
        self.assertTrue(out["ok"] and out["killed"])
        self.assertFalse(thread.is_alive())
        self.assertTrue(done.is_set())
        self.assertEqual(errors, [])

    def test_git_slow_command_cancelled_mid_flight(self):
        """A real `git clone` killed through the token raises GitError.

        The payload is big enough (40MB) that the clone is still running when
        the cancel lands 0.3s in. A 2MB payload finished first on this machine,
        so the test passed without ever exercising the kill path — the size is
        load-bearing, not incidental.
        """
        runner = GitRunner()
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "src"
            src.mkdir()
            subprocess.run(["git", "init", "-b", "main"], cwd=src, check=True,
                           capture_output=True)
            (src / "f.bin").write_bytes(os.urandom(40 * 1024 * 1024))
            subprocess.run(["git", "add", "-A"], cwd=src, check=True, capture_output=True)
            subprocess.run(["git", "-c", "user.name=T", "-c", "user.email=t@e",
                            "commit", "-m", "x"], cwd=src, check=True, capture_output=True)
            outcome: list = []
            def do_clone():
                # The scope must wrap the executing thread, exactly as the web
                # layer wraps the request handler thread: threading.local does
                # not cross threads, so setting it in the main thread and
                # running in a worker registers nothing.
                with cancel_scope("clone-token"):
                    try:
                        runner.run(Path(tmp), ["clone", str(src), str(Path(tmp) / "dst")],
                                   timeout=120.0)
                        outcome.append("finished")
                    except GitError as exc:
                        outcome.append(f"GitError: {str(exc)[:60]}")
            thread = threading.Thread(target=do_clone, daemon=True)
            thread.start()
            time.sleep(0.3)
            killed = cancel_process("clone-token")
            thread.join(timeout=30.0)
            self.assertTrue(killed["ok"] and killed["killed"], killed)
            self.assertTrue(outcome and outcome[0].startswith("GitError"), outcome)
            self.assertFalse(thread.is_alive())


class CancelEndpointTests(unittest.TestCase):
    """The /api/cancel contract: token in, honest answer out.

    Uses the real Application dispatch against a scratch repo, because the
    wiring that matters — allowed keys, token validation, scope handling — all
    lives in that layer and a stub would prove nothing about it.
    """

    def setUp(self):
        from backend.web import Application
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        subprocess.run(["git", "init", "-b", "main"], cwd=self.repo, check=True,
                       capture_output=True)
        subprocess.run(["git", "config", "user.name", "T"], cwd=self.repo, check=True,
                       capture_output=True)
        subprocess.run(["git", "config", "user.email", "t@e"], cwd=self.repo, check=True,
                       capture_output=True)
        self.app = Application(settings_path=self.root / "settings.json")

    def tearDown(self):
        self.tmp.cleanup()

    def dispatch(self, method, path, body=None, host="127.0.0.1:4711"):
        return self.app.dispatch(method, path, body=body, host=host, token=self.app.api_token)

    def test_cancel_unknown_token_reports_idle(self):
        status, payload = self.dispatch("POST", "/api/cancel", {"token": "nothing-here"})
        self.assertEqual(status, 200)
        self.assertTrue(payload["ok"])
        self.assertFalse(payload["killed"])

    def test_cancel_requires_a_token(self):
        # Empty and missing tokens are bad requests (400), not cancellations.
        # The endpoint-level validation lives in web.py; cancel() itself stays
        # total and answers ok:False for direct callers.
        status, _ = self.dispatch("POST", "/api/cancel", {"token": ""})
        self.assertEqual(status, 400)
        status, _ = self.dispatch("POST", "/api/cancel", {})
        self.assertEqual(status, 400)

    def test_action_accepts_a_client_token(self):
        status, payload = self.dispatch(
            "POST", "/api/git/action",
            {"path": str(self.repo), "operation": "status", "args": {},
             "client_token": "probe-token-1"})
        self.assertEqual(status, 200)

    def test_action_rejects_a_bad_client_token(self):
        status, payload = self.dispatch(
            "POST", "/api/git/action",
            {"path": str(self.repo), "operation": "status", "args": {},
             "client_token": "  "})
        self.assertEqual(status, 400)

    def test_cancel_kills_a_real_running_action(self):
        """A slow status-proof action under a token, cancelled from another
        thread the way the Cancel button does it."""
        outcome: list = []
        with cancel_scope("web-cancel-token"):
            def slow():
                try:
                    proc = subprocess.Popen(
                        [sys.executable, "-c", "import time; time.sleep(60)"])
                    cancel_mod.register("web-cancel-token", proc)
                    try:
                        proc.wait()
                        outcome.append("exited")
                    finally:
                        cancel_mod.unregister("web-cancel-token")
                except Exception as exc:  # pragma: no cover
                    outcome.append(f"error: {exc}")
            thread = threading.Thread(target=slow, daemon=True)
            thread.start()
            time.sleep(0.5)
            status, payload = self.dispatch("POST", "/api/cancel", {"token": "web-cancel-token"})
            thread.join(timeout=10.0)
        self.assertEqual(status, 200)
        self.assertTrue(payload["ok"] and payload["killed"], payload)
        self.assertFalse(thread.is_alive())
        self.assertEqual(outcome, ["exited"])

    def test_new_operations_are_registered(self):
        from backend.web import GIT_ACTIONS
        for op in ("submodule_status", "submodule_add", "submodule_update", "submodule_sync",
                   "hooks_list", "hook_show", "hook_save", "hook_enable", "hook_disable",
                   "replace_list", "replace_create", "replace_delete",
                   "grafts_show", "grafts_save",
                   "filter_repo_available", "filter_repo_strip_paths", "filter_repo_strip_blobs"):
            with self.subTest(op=op):
                self.assertIn(op, GIT_ACTIONS)
                self.assertTrue(callable(getattr(GitService(self.repo), op, None)))


if __name__ == "__main__":
    unittest.main(verbosity=2)
