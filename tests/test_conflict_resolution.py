from __future__ import annotations

"""Regression tests for the conflict-resolution overhaul, the nested-`.git`
write hole, per-path discard of untracked files, long commit messages, stash
reference validation, and the missing-tool error message.

Every test here corresponds to a defect reproduced against a real repository
during a full click-through of the UI.
"""

import subprocess
import tempfile
import unittest
from pathlib import Path

from backend.git.runner import GitError
from backend.git.service import GitService


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, encoding="utf-8", errors="replace")


class _ConflictCase(unittest.TestCase):
    """A repo with a real three-way conflict, per test."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self.tmp.name) / "proj"
        self.repo.mkdir()
        _git(self.repo, "init", "-b", "main")
        _git(self.repo, "config", "user.name", "T")
        _git(self.repo, "config", "user.email", "t@example.invalid")
        self.svc = GitService(self.repo)

    def tearDown(self):
        self.tmp.cleanup()

    def _commit(self, name: str, text: str, filename: str = "f.txt") -> None:
        (self.repo / filename).write_text(text, encoding="utf-8")
        _git(self.repo, "add", "-A")
        _git(self.repo, "commit", "-m", name)

    def _diverged_content_conflict(self) -> None:
        self._commit("base", "line1\nline2\nline3\n")
        _git(self.repo, "checkout", "-b", "feature")
        self._commit("feature-change", "line1\nFEATURE\nline3\n")
        _git(self.repo, "checkout", "main")
        self._commit("main-change", "line1\nMAIN\nline3\n")
        _git(self.repo, "checkout", "feature")

    def _modify_delete_conflict(self, *, delete_on_ours: bool) -> None:
        """delete_on_ours=True -> xy=DU (we deleted, they modified)."""
        self._commit("base", "gone\n", filename="gone.txt")
        _git(self.repo, "checkout", "-b", "feat")
        if delete_on_ours:
            (self.repo / "gone.txt").unlink()
        else:
            (self.repo / "gone.txt").write_text("mine\n", encoding="utf-8")
        _git(self.repo, "add", "-A")
        _git(self.repo, "commit", "-m", "feat change")
        _git(self.repo, "checkout", "main")
        if delete_on_ours:
            (self.repo / "gone.txt").write_text("theirs\n", encoding="utf-8")
        else:
            (self.repo / "gone.txt").unlink()
        _git(self.repo, "add", "-A")
        _git(self.repo, "commit", "-m", "main change")
        _git(self.repo, "checkout", "feat")


class ConflictDetectionTests(_ConflictCase):
    def test_content_conflict_reports_both_sides(self):
        self._diverged_content_conflict()
        with self.assertRaises(GitError):
            self.svc.merge("main")
        rows = self.svc.conflicts()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["kind"], "content")
        self.assertTrue(rows[0]["has_ours"])
        self.assertTrue(rows[0]["has_theirs"])

    def test_modify_delete_conflict_reports_the_side_that_is_missing(self):
        # The whole point: the UI must not offer a button that git will refuse.
        self._modify_delete_conflict(delete_on_ours=True)
        with self.assertRaises(GitError):
            self.svc.merge("main")
        row = self.svc.conflicts()[0]
        self.assertEqual(row["kind"], "delete_by_us")
        self.assertFalse(row["has_ours"])
        self.assertTrue(row["has_theirs"])

    def test_modify_delete_the_other_way(self):
        self._modify_delete_conflict(delete_on_ours=False)
        with self.assertRaises(GitError):
            self.svc.merge("main")
        row = self.svc.conflicts()[0]
        self.assertEqual(row["kind"], "delete_by_them")
        self.assertTrue(row["has_ours"])
        self.assertFalse(row["has_theirs"])

    def test_no_conflicts_returns_empty(self):
        self._commit("only", "x\n")
        self.assertEqual(self.svc.conflicts(), [])


class ConflictResolutionTests(_ConflictCase):
    def test_ours_then_finish_merge(self):
        self._diverged_content_conflict()
        with self.assertRaises(GitError):
            self.svc.merge("main")
        self.svc.resolve_conflict("f.txt", "ours")
        self.assertEqual(self.svc.conflicts(), [])
        head = self.svc.merge_continue()
        self.assertRegex(head, r"^[0-9a-f]{40}$")
        self.assertIsNone(self.svc.status()["operation"])
        self.assertFalse((self.repo / ".git" / "MERGE_HEAD").exists())

    def test_accepting_our_deletion_removes_the_file(self):
        self._modify_delete_conflict(delete_on_ours=True)
        with self.assertRaises(GitError):
            self.svc.merge("main")
        self.svc.resolve_conflict("gone.txt", "ours")
        # Accepting the deleting side must actually delete, not stage an add.
        self.assertFalse((self.repo / "gone.txt").exists())
        kinds = {f["kind"] for f in self.svc.status()["files"]}
        self.assertNotIn("conflict", kinds)
        self.svc.merge_continue()
        self.assertFalse((self.repo / "gone.txt").exists())

    def test_accepting_their_deletion_removes_the_file(self):
        self._modify_delete_conflict(delete_on_ours=False)
        with self.assertRaises(GitError):
            self.svc.merge("main")
        self.svc.resolve_conflict("gone.txt", "theirs")
        self.assertFalse((self.repo / "gone.txt").exists())
        self.svc.merge_continue()
        self.assertFalse((self.repo / "gone.txt").exists())

    def test_resolve_conflict_rejects_unknown_side(self):
        self._diverged_content_conflict()
        with self.assertRaises(GitError):
            self.svc.merge("main")
        with self.assertRaises(ValueError):
            self.svc.resolve_conflict("f.txt", "base")
        with self.assertRaises(ValueError):
            self.svc.resolve_conflict("f.txt", "whatever")

    def test_resolve_conflict_requires_an_actual_conflict(self):
        self._commit("clean", "x\n")
        with self.assertRaises(ValueError):
            self.svc.resolve_conflict("f.txt", "ours")


class ManualMergeTests(_ConflictCase):
    def test_conflict_detail_returns_the_working_tree_text(self):
        self._diverged_content_conflict()
        with self.assertRaises(GitError):
            self.svc.merge("main")
        detail = self.svc.conflict_detail("f.txt")
        self.assertIn("<<<<<<<", detail["content"])
        self.assertIn(">>>>>>>", detail["content"])
        self.assertFalse(detail["binary"])

    def test_hand_written_resolution_is_saved_and_staged(self):
        self._diverged_content_conflict()
        with self.assertRaises(GitError):
            self.svc.merge("main")
        self.svc.resolve_conflict_content("f.txt", "line1\nMERGED\nline3\n")
        self.assertEqual(self.svc.conflicts(), [])
        self.svc.merge_continue()
        self.assertEqual(
            (self.repo / "f.txt").read_text(encoding="utf-8").replace("\r\n", "\n"),
            "line1\nMERGED\nline3\n",
        )

    def test_resolution_left_with_conflict_markers_is_refused(self):
        self._diverged_content_conflict()
        with self.assertRaises(GitError):
            self.svc.merge("main")
        with self.assertRaises(ValueError) as ctx:
            self.svc.resolve_conflict_content(
                "f.txt", "<<<<<<< HEAD\na\n=======\nb\n>>>>>>> main\n")
        self.assertIn("marker", str(ctx.exception).lower())
        # The file on disk must be untouched by the refused write.
        self.assertIn("<<<<<<<", (self.repo / "f.txt").read_text(encoding="utf-8"))

    def test_conflict_detail_rejects_a_clean_path(self):
        self._commit("clean", "x\n")
        with self.assertRaises(ValueError):
            self.svc.conflict_detail("f.txt")


class MergeContinueTests(_ConflictCase):
    def test_refuses_when_nothing_is_in_progress(self):
        self._commit("only", "x\n")
        with self.assertRaises(ValueError):
            self.svc.merge_continue()

    def test_refuses_while_conflicts_remain_and_names_them(self):
        self._diverged_content_conflict()
        with self.assertRaises(GitError):
            self.svc.merge("main")
        with self.assertRaises(ValueError) as ctx:
            self.svc.merge_continue()
        self.assertIn("f.txt", str(ctx.exception))

    def test_uses_a_supplied_message(self):
        self._diverged_content_conflict()
        with self.assertRaises(GitError):
            self.svc.merge("main")
        self.svc.resolve_conflict("f.txt", "ours")
        self.svc.merge_continue(message="my own merge message")
        subject = _git(self.repo, "log", "-1", "--pretty=%s").stdout.strip()
        self.assertEqual(subject, "my own merge message")


class StashPopConflictTests(_ConflictCase):
    """A `git stash pop` conflict leaves an unmerged index with no MERGE_HEAD.

    That was invisible in the UI: the conflict list was gated on
    status.operation, which is None here, so the only resolve controls the app
    has were never rendered.
    """

    def test_switch_with_stash_leaves_a_reachable_conflict(self):
        self._commit("base", "g\n", filename="g.txt")
        _git(self.repo, "checkout", "-b", "other")
        self._commit("other", "other side\n", filename="g.txt")
        _git(self.repo, "checkout", "main")
        self._commit("main", "main side\n", filename="g.txt")
        (self.repo / "g.txt").write_text("main side\nDIRTY LOCAL\n", encoding="utf-8")

        result = self.svc.switch("other", mode="stash")
        self.assertTrue(result["stash_pop_conflict"])

        # operation is None -- this is exactly why the UI used to hide it.
        status = self.svc.status()
        self.assertIsNone(status["operation"])
        self.assertTrue(any(f["kind"] == "conflict" for f in status["files"]))
        # But conflicts() must still report it, so the UI has something to draw.
        rows = self.svc.conflicts()
        self.assertEqual([r["path"] for r in rows], ["g.txt"])
        self.assertTrue(rows[0]["has_ours"] and rows[0]["has_theirs"])


class NestedGitWriteTests(_ConflictCase):
    """`sub/.git/hooks/post-commit` is as much git internals as `.git/config`.

    Only the first path component used to be checked, so create_file and
    create_folder could plant a hook that runs on the next checkout.
    """

    def test_create_file_cannot_write_into_a_nested_git_dir(self):
        self._commit("only", "x\n")
        for target in ("nested/.git/hooks/evil", ".git/hooks/evil",
                       "a/b/.git/config", ".git/evil"):
            with self.subTest(target=target):
                with self.assertRaises(ValueError):
                    self.svc.create_file(target)
                self.assertFalse((self.repo / target).exists())

    def test_create_folder_cannot_write_into_a_nested_git_dir(self):
        self._commit("only", "x\n")
        for target in ("nested/.git/hooks", ".git/hooks", "x/.git/objects"):
            with self.subTest(target=target):
                with self.assertRaises(ValueError):
                    self.svc.create_folder(target)

    def test_staging_into_a_nested_git_dir_is_refused(self):
        self._commit("only", "x\n")
        (self.repo / "nested").mkdir()
        for target in (".git/config", "nested/.git/hooks/post-commit"):
            with self.subTest(target=target):
                with self.assertRaises(ValueError):
                    self.svc.stage([target])


class DiscardUntrackedTests(_ConflictCase):
    """`git checkout --` cannot touch a file git has never seen.

    The changes list shows untracked files with the same Discard control, so
    discarding one used to fail with "pathspec did not match any file(s) known
    to git".
    """

    def setUp(self):
        super().setUp()
        self._commit("only", "one\n")
        self.tracked = (self.repo / "f.txt").read_text(encoding="utf-8")

    def test_discard_restores_a_tracked_file(self):
        (self.repo / "f.txt").write_text("scratch\n", encoding="utf-8")
        trashed = self.svc.discard_changes(["f.txt"], confirmation="discard-changes")
        self.assertEqual(trashed, [])
        self.assertEqual((self.repo / "f.txt").read_text(encoding="utf-8"), self.tracked)

    def test_discard_moves_an_untracked_file_to_the_recoverable_trash(self):
        (self.repo / "loose.txt").write_text("precious\n", encoding="utf-8")
        trashed = self.svc.discard_changes(["loose.txt"], confirmation="discard-changes")
        self.assertEqual(trashed, ["loose.txt"])
        self.assertFalse((self.repo / "loose.txt").exists())
        # It must be restorable: an untracked file exists nowhere else in git.
        listed = self.svc.list_trash()
        self.assertEqual([row["original"] for row in listed], ["loose.txt"])
        self.svc.restore_trash(listed[0]["id"])
        self.assertEqual((self.repo / "loose.txt").read_text(encoding="utf-8"), "precious\n")

    def test_discard_handles_a_mix_of_tracked_and_untracked(self):
        (self.repo / "f.txt").write_text("scratch\n", encoding="utf-8")
        (self.repo / "loose.txt").write_text("new\n", encoding="utf-8")
        tracked, untracked = self.svc._split_tracked(["f.txt", "loose.txt"])
        self.assertEqual(tracked, ["f.txt"])
        self.assertEqual(untracked, ["loose.txt"])
        self.svc.discard_changes(["f.txt", "loose.txt"], confirmation="discard-changes")
        self.assertEqual((self.repo / "f.txt").read_text(encoding="utf-8"), self.tracked)
        self.assertFalse((self.repo / "loose.txt").exists())

    def test_discard_still_requires_confirmation(self):
        (self.repo / "f.txt").write_text("scratch\n", encoding="utf-8")
        (self.repo / "loose.txt").write_text("new\n", encoding="utf-8")
        for paths in (["f.txt"], ["loose.txt"], ["f.txt", "loose.txt"]):
            with self.subTest(paths=paths):
                with self.assertRaises(ValueError):
                    self.svc.discard_changes(paths)
        # Nothing may have been touched by the refused calls.
        self.assertEqual((self.repo / "f.txt").read_text(encoding="utf-8"), "scratch\n")
        self.assertTrue((self.repo / "loose.txt").exists())


class LongCommitMessageTests(_ConflictCase):
    def _stage_a_change(self) -> None:
        (self.repo / "f.txt").write_text("changed\n", encoding="utf-8")
        _git(self.repo, "add", "-A")

    def test_a_very_long_commit_message_does_not_hit_the_windows_arg_limit(self):
        # Windows caps one argv element at 32767 characters; passing a long
        # message with -m raised "WinError 206: The filename or extension is
        # too long", which reached the user as a bare HTTP 404.
        self._commit("only", "x\n")
        self._stage_a_change()
        message = "detailed changelog\n" + ("line of prose about the change\n" * 2500)
        self.assertGreater(len(message), 32767)
        head = self.svc.commit(message)
        self.assertRegex(head, r"^[0-9a-f]{40}$")
        stored = _git(self.repo, "log", "-1", "--pretty=%B").stdout
        self.assertIn("line of prose about the change", stored)

    def test_a_unicode_commit_message_round_trips(self):
        # git emits UTF-8 on a pipe; decoding it with the system ANSI codepage
        # used to raise UnicodeDecodeError and surface as a 500.
        self._commit("only", "x\n")
        self._stage_a_change()
        self.svc.commit("fix: café naïve — 你好 🎉")
        subject = _git(self.repo, "log", "-1", "--pretty=%s").stdout.strip()
        self.assertIn("café", subject)
        self.assertIn("你好", subject)


class StashRefValidationTests(_ConflictCase):
    def test_option_injection_through_a_stash_ref_is_refused(self):
        for bad in ("--help", "-h", "--stat", "refs/stash", "", "   ", "stash@{a}"):
            with self.subTest(ref=bad):
                for call in (
                    lambda r=bad: self.svc.stash_apply(r),
                    lambda r=bad: self.svc.stash_pop(r),
                    lambda r=bad: self.svc.stash_drop(r),
                    lambda r=bad: self.svc.stash_diff(r),
                    lambda r=bad: self.svc.stash_branch("b", r),
                ):
                    with self.assertRaises(ValueError):
                        call()

    def test_a_real_stash_ref_is_accepted(self):
        self._commit("only", "x\n")
        (self.repo / "s.txt").write_text("s\n", encoding="utf-8")
        self.svc.stash_save(message="probe", include_untracked=True)
        self.assertEqual([row["ref"] for row in self.svc.stash_list()], ["stash@{0}"])
        self.svc.stash_apply("stash@{0}")
        self.svc.stash_drop("stash@{0}")


class StashAlreadyExistsTests(_ConflictCase):
    def test_blocking_file_is_explained_instead_of_raw_git_text(self):
        # The single most common stash failure: the stash carries an untracked
        # file whose name is now taken in the work tree.
        self._commit("base", "x\n")
        (self.repo / "clash.txt").write_text("stashed\n", encoding="utf-8")
        self.svc.stash_save(message="with clash", include_untracked=True)
        (self.repo / "clash.txt").write_text("written since\n", encoding="utf-8")

        with self.assertRaises(GitError) as ctx:
            self.svc.stash_pop("stash@{0}")
        message = str(ctx.exception)
        self.assertIn("clash.txt", message)
        self.assertIn("still safe", message)
        self.assertNotIn("error: ", message)
        # The stash must survive the refusal.
        self.assertEqual(len(self.svc.stash_list()), 1)


class CompareRevisionsTests(_ConflictCase):
    def test_compare_accepts_revisions_not_just_branch_names(self):
        self._commit("one", "a\n")
        self._commit("two", "b\n")
        self._commit("three", "c\n")
        out = self.svc.compare("HEAD~2", "HEAD")
        self.assertIsInstance(out, str)
        self.assertNotIn("fatal", out.lower())

    def test_compare_still_rejects_a_traversal(self):
        self._commit("one", "a\n")
        for bad in ("../../etc", "a..b", "--upload-pack=x"):
            with self.subTest(ref=bad):
                with self.assertRaises(ValueError):
                    self.svc.compare(bad, "HEAD")
                with self.assertRaises(ValueError):
                    self.svc.compare("HEAD", bad)


if __name__ == "__main__":
    unittest.main()
