from __future__ import annotations

"""Tests for the operations added in the full-capability pass: reset, clean,
discard, gitignore management, remote branch deletion, clone --branch,
contributors, SSH key upload, and gh credential setup."""

import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from backend.git.service import GitService
from backend.github.gh import GhService


class _RepoCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.repo = self.root / "proj"
        self.repo.mkdir()
        subprocess.run(["git", "init", "-b", "main"], cwd=self.repo, capture_output=True, check=True)
        subprocess.run(["git", "config", "user.name", "T"], cwd=self.repo, capture_output=True, check=True)
        subprocess.run(["git", "config", "user.email", "t@example.invalid"], cwd=self.repo, capture_output=True, check=True)
        (self.repo / "a.txt").write_text("one\n", encoding="utf-8")
        subprocess.run(["git", "add", "."], cwd=self.repo, capture_output=True, check=True)
        subprocess.run(["git", "commit", "-m", "one"], cwd=self.repo, capture_output=True, check=True)
        self.svc = GitService(self.repo)

    def tearDown(self):
        self.tmp.cleanup()

    def _commit(self, name: str) -> str:
        (self.repo / "a.txt").write_text(f"content {name}\n", encoding="utf-8")
        subprocess.run(["git", "add", "."], cwd=self.repo, capture_output=True, check=True)
        out = subprocess.run(["git", "commit", "-m", name], cwd=self.repo, capture_output=True, text=True, check=True).stdout
        return subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=self.repo, capture_output=True, text=True).stdout.strip()


class ResetTests(_RepoCase):
    def test_soft_and_mixed_keep_working_tree(self):
        self._commit("two")
        self.svc.reset("HEAD~1", mode="soft")
        # HEAD moved back one commit, but the working tree keeps "content two".
        self.assertEqual((self.repo / "a.txt").read_text(encoding="utf-8"), "content two\n")
        staged = subprocess.run(["git", "diff", "--cached", "--name-only"], cwd=self.repo, capture_output=True, text=True).stdout
        self.assertIn("a.txt", staged)  # soft reset keeps the change staged
        self.svc.reset("HEAD", mode="mixed")  # same commit, index cleared
        staged = subprocess.run(["git", "diff", "--cached", "--name-only"], cwd=self.repo, capture_output=True, text=True).stdout
        self.assertEqual(staged.strip(), "")

    def test_hard_reset_requires_exact_confirmation(self):
        self._commit("two")
        with self.assertRaises(ValueError):
            self.svc.reset("HEAD~1", mode="hard", confirmation="yes")
        with self.assertRaises(ValueError):
            self.svc.reset("HEAD~1", mode="hard", confirmation=None)
        self.svc.reset("HEAD~1", mode="hard", confirmation="reset-hard:HEAD~1")
        log = subprocess.run(["git", "log", "--oneline"], cwd=self.repo, capture_output=True, text=True).stdout
        self.assertNotIn("two", log)
        content = (self.repo / "a.txt").read_text(encoding="utf-8")
        self.assertEqual(content, "one\n")

    def test_invalid_mode_rejected(self):
        with self.assertRaises(ValueError):
            self.svc.reset("HEAD", mode="nuclear")


class CleanTests(_RepoCase):
    def test_preview_lists_without_deleting(self):
        (self.repo / "junk.txt").write_text("junk\n", encoding="utf-8")
        preview = self.svc.clean_preview()
        self.assertIn("junk.txt", preview)
        self.assertTrue((self.repo / "junk.txt").exists())

    def test_clean_requires_confirmation_and_removes(self):
        (self.repo / "junk.txt").write_text("junk\n", encoding="utf-8")
        with self.assertRaises(ValueError):
            self.svc.clean_untracked(confirmation="do it")
        self.svc.clean_untracked(confirmation="clean-untracked")
        self.assertFalse((self.repo / "junk.txt").exists())


class DiscardTests(_RepoCase):
    def test_discard_requires_confirmation_and_restores(self):
        (self.repo / "a.txt").write_text("changed\n", encoding="utf-8")
        with self.assertRaises(ValueError):
            self.svc.discard_changes(["a.txt"])
        self.svc.discard_changes(["a.txt"], confirmation="discard-changes")
        self.assertEqual((self.repo / "a.txt").read_text(encoding="utf-8"), "one\n")


class GitignoreTests(_RepoCase):
    def test_get_empty_when_absent(self):
        self.assertEqual(self.svc.gitignore_get(), "")

    def test_append_dedupes_and_persists(self):
        out1 = self.svc.gitignore_append(["*.log", "build/"])
        out2 = self.svc.gitignore_append(["*.log"])
        self.assertIn("*.log", out1)
        self.assertIn("build/", out1)
        self.assertEqual(out1, out2)
        self.assertTrue((self.repo / ".gitignore").is_file())


class RemoteBranchDeleteTests(_RepoCase):
    def test_uses_push_delete_without_force(self):
        calls = []

        class Recorder(GitService):
            def _git(self, *args, **kwargs):  # type: ignore[override]
                calls.append(args)
                return subprocess.CompletedProcess(args, 0, "", "")

        Recorder(self.repo).branch_delete_remote("feature/x", "origin")
        self.assertEqual(calls[-1], ("push", "origin", "--delete", "--", "feature/x"))


class CloneBranchTests(_RepoCase):
    def test_clone_passes_branch_flag(self):
        calls = []

        class Recorder:
            def run(self, cwd, args, **kwargs):
                calls.append(args)

                class R:
                    returncode = 0
                    stdout = "true\n" if "rev-parse" in [str(a) for a in args] else ""
                    stderr = ""

                return R()

        import backend.git.service as svc_mod

        real_runner = svc_mod.GitRunner
        svc_mod.GitRunner = Recorder
        try:
            dest = self.root / "cloned"
            dest.mkdir()
            GitService.clone("https://example.com/x.git", dest, branch="dev")
        finally:
            svc_mod.GitRunner = real_runner
        self.assertIn("--branch", calls[0])
        self.assertIn("dev", calls[0])


class _GhCase(unittest.TestCase):
    def setUp(self):
        self.calls = []

        def runner(argv, *, env, timeout, stdin=None):
            self.calls.append({"argv": argv, "stdin": stdin})
            return 0, json.dumps([{"login": "a", "contributions": 5}]), ""

        self.gh = GhService(runner=runner, executable="gh")


class ContributorTests(_GhCase):
    def test_uses_rest_contributors_endpoint_with_jq_limit(self):
        out = self.gh.contributors("owner/repo", limit=5)
        argv = self.calls[-1]["argv"]
        self.assertIn("repos/owner/repo/contributors", " ".join(argv))
        self.assertTrue(any("--jq" in a for a in argv))
        self.assertTrue(out)


class SshKeyTests(_GhCase):
    def test_rejects_non_public_material(self):
        for bad in ("-----BEGIN OPENSSH PRIVATE KEY-----", "hello world", "", "ghp_token123"):
            with self.assertRaises(ValueError):
                self.gh.ssh_key_add(bad)

    def test_public_key_piped_via_stdin(self):
        self.gh.ssh_key_add("ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAI... user@host", title="laptop")
        call = self.calls[-1]
        self.assertEqual(call["argv"][:3], ["gh", "ssh-key", "add"])
        self.assertTrue(call["stdin"].startswith("ssh-ed25519 "))

    def test_list(self):
        self.gh.ssh_key_list()
        self.assertEqual(self.calls[-1]["argv"][:3], ["gh", "ssh-key", "list"])


class SetupGitCredentialsTests(_GhCase):
    def test_runs_gh_auth_setup_git(self):
        self.gh.setup_git_credentials("https")
        argv = self.calls[-1]["argv"]
        self.assertEqual(argv[:3], ["gh", "auth", "setup-git"])
        # `gh auth setup-git` has no --git-protocol flag, so the protocol is
        # validated but not forwarded; the host is what the command takes.
        self.assertIn("--hostname", argv)
        self.assertNotIn("--git-protocol", argv)

    def test_the_host_can_be_chosen(self):
        self.gh.setup_git_credentials(protocol="https", host="ghe.example.com")
        self.assertIn("ghe.example.com", self.calls[-1]["argv"])

    def test_invalid_protocol_rejected(self):
        with self.assertRaises(ValueError):
            self.gh.setup_git_credentials("ftp")


if __name__ == "__main__":
    unittest.main()
