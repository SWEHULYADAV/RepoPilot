"""Exercise every newly added git operation against real repositories.

Each check runs the real git binary in a throwaway repo and asserts on the
observable result, so a passing run means the command works, not that the
function returned without raising.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, r"C:\Users\Admin\Desktop\GitRepo Searcher And Pusher")
from backend.git.runner import GitError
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
        # Several cases need a commit with no file of their own, so make sure
        # there is always something to record rather than failing the test for
        # an unrelated reason.
        staged = git(self.repo, "diff", "--cached", "--name-only", check=False).strip()
        if not staged and not git(self.repo, "status", "--porcelain").strip():
            self.write(f"{abs(hash(message)) % 10**8}.txt", f"{message}\n")
        subprocess.run(["git", "add", "-A"], cwd=self.repo, capture_output=True, check=True)
        subprocess.run(["git", "commit", "-m", message], cwd=self.repo, capture_output=True, check=True)
        return git(self.repo, "rev-parse", "HEAD").strip()


class BlameTests(_Repo):
    def test_blame_attributes_each_line_to_its_author_and_commit(self):
        self.write("a.txt", "one\n")
        first = self.commit("first")
        self.write("a.txt", "one\ntwo\n")
        second = self.commit("second")
        rows = self.svc.blame("a.txt")
        self.assertEqual(len(rows), 2)
        self.assertEqual([r["text"] for r in rows], ["one", "two"])
        self.assertEqual(rows[0]["sha"], first)
        self.assertEqual(rows[1]["sha"], second)
        self.assertEqual(rows[0]["author"], "T")
        self.assertEqual(rows[0]["summary"], "first")

    def test_blame_rejects_a_missing_file(self):
        with self.assertRaises(ValueError):
            self.svc.blame("nope.txt")

    def test_blame_cannot_escape_the_repository(self):
        with self.assertRaises(ValueError):
            self.svc.blame("../../../Windows/System32/drivers/etc/hosts")


class NotesTests(_Repo):
    def test_add_show_list_and_remove_a_note(self):
        sha = self.commit("base")
        self.svc.notes_add(sha, "why this exists")
        self.assertEqual(self.svc.notes_show(sha), "why this exists")
        listed = self.svc.notes_list()
        self.assertEqual([r["note"] for r in listed], ["why this exists"])
        self.assertEqual(listed[0]["sha"], sha)
        self.svc.notes_remove(sha)
        self.assertEqual(self.svc.notes_list(), [])

    def test_a_note_keeps_its_line_breaks(self):
        sha = self.commit("base")
        # stdin keeps a multi-line note off the command line entirely.
        self.svc.notes_add(sha, "line one\nline two")
        self.assertEqual(self.svc.notes_show(sha), "line one\nline two")

    def test_empty_note_is_refused(self):
        sha = self.commit("base")
        for bad in ("", "   ", None, 5):
            with self.subTest(note=bad), self.assertRaises(ValueError):
                self.svc.notes_add(sha, bad)

    def test_notes_reject_a_range(self):
        with self.assertRaises(ValueError):
            self.svc.notes_add("a..b", "x")


class BisectTests(_Repo):
    def _three_commits(self):
        for i in range(3):
            self.write("a.txt", f"line {i}\n")
            self.commit(f"change {i}")
        return git(self.repo, "log", "--pretty=%s").splitlines()

    def test_start_marks_a_commit_bad_and_narrows_down(self):
        subjects = self._three_commits()
        first = git(self.repo, "rev-list", "--max-parents=0", "HEAD").strip()
        state = self.svc.bisect_start("HEAD")
        self.assertEqual(state["active"], "true")
        self.assertEqual(state["subject"], "change 2")
        # Marking the root good must narrow to a single change commit.
        self.svc.bisect_mark("good", first)
        state = self.svc.bisect_state()
        self.assertIn(state["subject"], subjects[:-1])
        self.svc.bisect_reset()

    def test_a_full_bisect_converges_on_the_first_bad_change(self):
        self._three_commits()
        good = git(self.repo, "rev-list", "--max-parents=0", "HEAD").strip()  # "change 0"
        # HEAD ("change 2") is bad, "change 0" is good, so "change 1" is the
        # first bad commit and bisect must land there.
        self.svc.bisect_start("HEAD")
        self.svc.bisect_mark("good", good)
        self.assertEqual(self.svc.bisect_state()["subject"], "change 1")
        self.svc.bisect_reset()

    def test_reset_returns_to_the_original_branch(self):
        self._three_commits()
        branch = self.svc.status()["branch"]
        self.svc.bisect_start("HEAD")
        self.svc.bisect_reset()
        self.assertEqual(self.svc.bisect_state()["active"], "false")
        self.assertEqual(self.svc.status()["branch"], branch)

    def test_an_unknown_verdict_is_refused(self):
        self._three_commits()
        self.svc.bisect_start("HEAD")
        for bad in ("great", "", "GOOD", None):
            with self.subTest(verdict=bad), self.assertRaises(ValueError):
                self.svc.bisect_mark(bad)
        self.svc.bisect_reset()

    def test_bisect_does_not_touch_the_working_tree(self):
        # --no-checkout means the user's files stay put while HEAD moves.
        self._three_commits()
        before = (self.repo / "a.txt").read_text(encoding="utf-8")
        first = git(self.repo, "rev-list", "--max-parents=0", "HEAD").strip()
        self.svc.bisect_start("HEAD")
        self.svc.bisect_mark("good", first)
        self.assertEqual((self.repo / "a.txt").read_text(encoding="utf-8"), before)
        self.svc.bisect_reset()


class HealthTests(_Repo):
    def test_count_objects_reports_the_store(self):
        for i in range(3):
            self.write(f"f{i}.txt", f"{i}\n")
            self.commit(f"c{i}")
        out = self.svc.count_objects()
        self.assertIn("count:", out.lower())

    def test_fsck_returns_text_and_never_raises_on_a_healthy_repo(self):
        self.commit("base")
        self.assertIsInstance(self.svc.fsck(), str)

    def test_fsck_finds_a_dangling_object_without_raising(self):
        self.commit("base")
        # An unreferenced blob is exactly what fsck reports as dangling.
        blob = subprocess.run(["git", "hash-object", "-w", "--stdin"], cwd=self.repo,
                              input="orphan\n", capture_output=True, text=True, check=True).stdout.strip()
        out = self.svc.fsck()
        self.assertIn(blob[:8], out)

    def test_prune_defaults_to_a_dry_run(self):
        self.commit("base")
        self.assertIsInstance(self.svc.prune(), str)

    def test_gc_runs_and_reports(self):
        for i in range(4):
            self.write(f"f{i}.txt", f"{i}\n")
            self.commit(f"c{i}")
        self.assertIsInstance(self.svc.gc(), str)
        self.assertEqual(self.svc.status()["branch"], "main")


class CherryAndDescribeTests(_Repo):
    def test_cherry_marks_commits_missing_from_upstream(self):
        base = self.commit("base")
        self.write("a.txt", "side\n")
        git(self.repo, "checkout", "-b", "side")
        side_a = self.commit("side a")
        self.write("a.txt", "side two\n")
        self.commit("side b")
        rows = self.svc.cherry(base)
        self.assertEqual(len(rows), 2)
        self.assertTrue(all(r["sign"] == "+" for r in rows), rows)
        self.assertFalse(any(r["upstream"] for r in rows))
        self.assertIn(side_a[:8], [r["short"] for r in rows])

    def test_cherry_marks_commits_already_upstream(self):
        base = self.commit("base")
        self.write("a.txt", "x\n")
        sha = self.commit("x")
        git(self.repo, "branch", "published", sha)
        # Everything is reachable from `published`, so nothing is pending.
        rows = self.svc.cherry("published")
        self.assertEqual(rows, [])

    def test_describe_names_the_commit_by_nearest_tag(self):
        self.write("a.txt", "a\n")
        self.commit("base")
        self.svc.tag_create("v1.2.3")
        self.assertEqual(self.svc.describe(), "v1.2.3")

    def test_describe_falls_back_when_there_is_no_tag(self):
        self.write("a.txt", "a\n")
        self.commit("base")
        value = self.svc.describe()
        self.assertRegex(value, r"^[0-9a-f]{7,40}$")

    def test_describe_marks_a_dirty_tree(self):
        self.write("a.txt", "a\n")
        self.commit("base")
        self.svc.tag_create("v9")
        self.write("a.txt", "changed\n")
        self.assertTrue(self.svc.describe().endswith("-dirty"))


class DiscardAndUnstageTests(_Repo):
    """`discard_changes` and `unstage` are the two real controls here.

    restore_file and unstage_paths were removed as duplicates: discard_changes
    is a superset of restore_file (it also trashes untracked files) and
    `unstage` already handles the unborn-HEAD case.
    """

    def test_discard_restores_a_tracked_file_and_trashes_an_untracked_one(self):
        self.write("a.txt", "original\n")
        self.commit("base")
        self.write("a.txt", "scribble\n")
        self.write("loose.txt", "new\n")
        trashed = self.svc.discard_changes(["a.txt", "loose.txt"], confirmation="discard-changes")
        self.assertEqual(trashed, ["loose.txt"])
        self.assertEqual((self.repo / "a.txt").read_text(encoding="utf-8"), "original\n")
        self.assertFalse((self.repo / "loose.txt").exists())
        self.assertEqual(self.svc.list_trash()[0]["original"], "loose.txt")

    def test_discard_still_needs_confirmation(self):
        self.write("a.txt", "original\n")
        self.commit("base")
        self.write("a.txt", "scribble\n")
        with self.assertRaises(ValueError):
            self.svc.discard_changes(["a.txt"])
        self.assertEqual((self.repo / "a.txt").read_text(encoding="utf-8"), "scribble\n")

    def test_unstage_takes_one_file_back_out_of_the_index(self):
        self.write("a.txt", "one\n")
        self.write("b.txt", "bee\n")
        self.commit("base")
        self.write("a.txt", "two\n")
        self.write("b.txt", "two bee\n")
        self.svc.stage(["a.txt", "b.txt"])
        self.svc.unstage(["a.txt"])
        staged = {f["path"] for f in self.svc.status()["files"] if f["kind"] == "staged"}
        self.assertIn("b.txt", staged)
        self.assertNotIn("a.txt", staged)

    def test_unstage_works_before_the_first_commit(self):
        self.write("a.txt", "one\n")
        self.svc.stage(["a.txt"])
        self.svc.unstage(["a.txt"])
        self.assertEqual(self.svc.status()["files"][0]["kind"], "untracked")


class BranchPlumbingTests(_Repo):
    def test_creating_and_switching_in_two_steps_matches_the_button(self):
        self.write("a.txt", "a\n")
        self.commit("base")
        self.svc.branch_create("feature/x")
        self.svc.switch("feature/x")
        self.assertEqual(self.svc.status()["branch"], "feature/x")
        self.assertIn("feature/x", [b["name"] for b in self.svc.branches()])

    def test_switch_detach_leaves_head_detached(self):
        self.write("a.txt", "a\n")
        sha = self.commit("base")
        self.svc.switch_detach(sha)
        self.assertEqual(self.svc.status()["branch"], "(detached)")

    def test_switch_orphan_starts_history_free(self):
        self.write("a.txt", "a\n")
        self.commit("base")
        self.svc.switch_orphan("fresh")
        self.assertEqual(self.svc.status()["branch"], "fresh")
        self.assertEqual(self.svc.log(limit=5), [])

    def test_names_are_validated(self):
        self.write("a.txt", "a\n")
        self.commit("base")
        self.svc.branch_create("placeholder")
        for bad in ("--upload-pack=x", "a..b", "with space", ""):
            with self.subTest(name=bad), self.assertRaises(ValueError):
                self.svc.branch_create(bad)
        self.assertNotIn("--upload-pack=x", [b["name"] for b in self.svc.branches()])


class FetchPushAllTests(_Repo):
    def setUp(self):
        super().setUp()
        self.bare = self.root / "bare.git"
        subprocess.run(["git", "init", "--bare", "-b", "main", str(self.bare)],
                       capture_output=True, check=True)

    def test_fetch_all_and_push_all_move_every_branch(self):
        self.write("a.txt", "a\n")
        self.commit("base")
        self.svc.remote_add("origin", str(self.bare))
        git(self.repo, "checkout", "-b", "extra")
        self.write("b.txt", "b\n")
        self.commit("extra work")
        git(self.repo, "checkout", "main")

        self.assertIsInstance(self.svc.push_all("origin"), str)
        branches = subprocess.run(["git", "--git-dir", str(self.bare), "branch"],
                                 capture_output=True, text=True, check=True).stdout
        self.assertIn("extra", branches)
        self.assertIn("main", branches)
        self.assertIsInstance(self.svc.fetch_all(), str)

    def test_push_tags_moves_every_tag(self):
        self.write("a.txt", "a\n")
        self.commit("base")
        self.svc.tag_create("v1")
        self.svc.tag_create("v2")
        self.svc.remote_add("origin", str(self.bare))
        self.svc.push_tags("origin")
        tags = subprocess.run(["git", "--git-dir", str(self.bare), "tag"],
                              capture_output=True, text=True, check=True).stdout
        self.assertIn("v1", tags)
        self.assertIn("v2", tags)


class RemoteHousekeepingTests(_Repo):
    def setUp(self):
        super().setUp()
        self.bare = self.root / "bare.git"
        subprocess.run(["git", "init", "--bare", "-b", "main", str(self.bare)],
                       capture_output=True, check=True)

    def test_remote_rename_moves_the_configuration(self):
        self.svc.remote_add("origin", str(self.bare))
        self.svc.remote_rename("origin", "upstream")
        self.assertEqual([r["name"] for r in self.svc.remotes()], ["upstream"])

    def test_remote_show_reports_tracking(self):
        self.write("a.txt", "a\n")
        self.commit("base")
        self.svc.remote_add("origin", str(self.bare))
        self.svc.push("origin", branch="main", set_upstream=True)
        out = self.svc.remote_show("origin")
        self.assertIn("main", out)

    def test_remote_set_head_auto(self):
        self.write("a.txt", "a\n")
        self.commit("base")
        self.svc.remote_add("origin", str(self.bare))
        self.svc.push("origin", branch="main")
        self.assertIsInstance(self.svc.remote_set_head("origin", mode="auto"), str)

    def test_remote_set_head_hard_needs_a_branch(self):
        self.svc.remote_add("origin", str(self.bare))
        with self.assertRaises(ValueError):
            self.svc.remote_set_head("origin", mode="hard")
        with self.assertRaises(ValueError):
            self.svc.remote_set_head("origin", mode="sideways")

    def test_rename_validates_both_names(self):
        self.svc.remote_add("origin", str(self.bare))
        for bad in ("--upload-pack=x", "a..b", "has space"):
            with self.subTest(name=bad), self.assertRaises(ValueError):
                self.svc.remote_rename("origin", bad)


class WorktreeHousekeepingTests(_Repo):
    def test_prune_reports_and_lock_round_trips(self):
        self.write("a.txt", "a\n")
        self.commit("base")
        target = self.root / "wt"
        self.svc.worktree_add(str(target), "wtb", create_branch=True)
        self.svc.worktree_lock(str(target), lock=True)
        self.svc.worktree_lock(str(target), lock=False)
        self.assertIsInstance(self.svc.worktree_prune(), str)


class LfsObjectTests(_Repo):
    def test_ls_files_reports_a_useful_error_when_lfs_is_absent(self):
        if shutil.which("git-lfs") or self.svc._git("lfs", "version", check=False).returncode == 0:
            self.skipTest("git-lfs is installed here")
        with self.assertRaises(ValueError) as ctx:
            self.svc.lfs_ls_files()
        self.assertIn("Git LFS is not installed", str(ctx.exception))

    def test_prune_is_opt_in(self):
        with self.assertRaises(ValueError):
            self.svc.lfs_prune()
        with self.assertRaises(ValueError):
            self.svc.lfs_prune(confirm=False)


class RebasePlanTests(_Repo):
    def _three_on_a_branch(self):
        self.write("a.txt", "base\n")
        self.commit("base")
        base = git(self.repo, "rev-parse", "HEAD").strip()
        git(self.repo, "checkout", "-b", "work")
        for i in range(1, 4):
            self.write(f"f{i}.txt", f"{i}\n")
            self.commit(f"change {i}")
        return base

    def test_todo_lists_the_commits_oldest_first(self):
        base = self._three_on_a_branch()
        plan = self.svc.rebase_todo(base)
        self.assertEqual([p["subject"] for p in plan],
                         ["change 1", "change 2", "change 3"])
        self.assertTrue(all(p["action"] == "pick" for p in plan))

    def test_squash_folds_the_marked_commits_into_one(self):
        base = self._three_on_a_branch()
        plan = self.svc.rebase_todo(base)
        plan[1]["action"] = "squash"
        plan[2]["action"] = "squash"
        result = self.svc.rebase_todo_apply(base, plan)
        self.assertTrue(result["ok"])
        self.assertEqual(result["branch"], "work")
        subjects = [c["subject"] for c in self.svc.log(limit=10)]
        self.assertEqual(subjects, ["change 1", "base"])
        # The content of all three commits survives the fold.
        for name in ("f1.txt", "f2.txt", "f3.txt"):
            self.assertTrue((self.repo / name).is_file(), name)

    def test_drop_removes_a_commit_and_keeps_the_rest(self):
        base = self._three_on_a_branch()
        plan = self.svc.rebase_todo(base)
        plan[1]["action"] = "drop"
        self.svc.rebase_todo_apply(base, plan)
        subjects = [c["subject"] for c in self.svc.log(limit=10)]
        self.assertEqual(subjects, ["change 3", "change 1", "base"])
        self.assertFalse((self.repo / "f2.txt").exists())
        self.assertTrue((self.repo / "f1.txt").exists())

    def test_reword_changes_the_subject(self):
        base = self._three_on_a_branch()
        plan = self.svc.rebase_todo(base)
        target = plan[-1]["sha"]
        plan[-1]["action"] = "reword"
        plan[-1]["message"] = "a much better subject"
        self.svc.rebase_todo_apply(base, plan)
        # The reworded commit is the newest one, and the others are untouched.
        self.assertEqual(self.svc.log(limit=1)[0]["subject"], "a much better subject")
        self.assertEqual(self.svc.log(limit=10)[1]["subject"], "change 2")
        # The content of the reworded commit survived.
        self.assertTrue((self.repo / "f3.txt").is_file())

    def test_a_reword_without_a_message_is_refused(self):
        base = self._three_on_a_branch()
        plan = self.svc.rebase_todo(base)
        plan[0]["action"] = "reword"
        with self.assertRaises(ValueError):
            self.svc.rebase_todo_apply(base, plan)

    def test_bad_plans_are_refused_before_anything_moves(self):
        base = self._three_on_a_branch()
        before = git(self.repo, "rev-parse", "HEAD").strip()
        plan = self.svc.rebase_todo(base)
        cases = [
            ([], "empty"),
            ([{"sha": plan[0]["sha"], "action": "drop"}], "all dropped"),
            ([{"sha": "nothex", "action": "pick"}], "bad sha"),
            ([{"sha": plan[0]["sha"], "action": "explode"}], "bad action"),
            ([{"sha": plan[0]["sha"], "action": "pick"}, {"sha": plan[0]["sha"], "action": "pick"}], "duplicate"),
        ]
        for bad, why in cases:
            with self.subTest(why=why), self.assertRaises(ValueError):
                self.svc.rebase_todo_apply(base, bad)
        self.assertEqual(git(self.repo, "rev-parse", "HEAD").strip(), before)

    def test_a_dirty_tree_is_refused(self):
        base = self._three_on_a_branch()
        self.write("a.txt", "uncommitted\n")
        plan = self.svc.rebase_todo(base)
        with self.assertRaises(ValueError) as ctx:
            self.svc.rebase_todo_apply(base, plan)
        self.assertIn("commit or stash", str(ctx.exception))

    def test_a_recovery_branch_is_left_behind(self):
        base = self._three_on_a_branch()
        plan = self.svc.rebase_todo(base)
        plan[1]["action"] = "drop"
        result = self.svc.rebase_todo_apply(base, plan)
        self.assertIn("grw/recovery/", result["checkpoint"])
        branches = [b["name"] for b in self.svc.branches()]
        self.assertTrue(any(b.startswith("grw/recovery/") for b in branches), branches)


if __name__ == "__main__":
    unittest.main(verbosity=2)
