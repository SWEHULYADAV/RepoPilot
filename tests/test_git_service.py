from pathlib import Path
import subprocess
import pytest

from backend.git.service import GitService


def sh(cwd: Path, *args: str) -> str:
    p = subprocess.run(["git", *args], cwd=cwd, text=True, capture_output=True, check=True)
    return p.stdout.strip()


@pytest.fixture
def repo(tmp_path):
    p = tmp_path / "repo"
    p.mkdir()
    sh(p, "init", "-b", "main")
    sh(p, "config", "user.name", "Test User")
    sh(p, "config", "user.email", "test@example.invalid")
    (p / "README.md").write_text("one\n")
    sh(p, "add", "README.md")
    sh(p, "commit", "-m", "initial")
    return p


def test_status_stage_commit_and_diff(repo):
    s = GitService(repo)
    (repo / "a.txt").write_text("hello\n")
    status = s.status()
    assert any(x["path"] == "a.txt" and x["kind"] == "untracked" for x in status["files"])
    s.stage(["a.txt"])
    assert "a.txt" in s.diff(staged=True)
    s.commit("add a")
    assert s.status()["clean"] is True


def test_branch_create_switch_rename_delete(repo):
    s = GitService(repo)
    s.branch_create("feature/x")
    s.switch("feature/x")
    assert s.status()["branch"] == "feature/x"
    s.branch_rename("feature/x", "feature/y")
    assert s.status()["branch"] == "feature/y"
    s.switch("main")
    s.branch_delete("feature/y")
    assert "feature/y" not in [b["name"] for b in s.branches()]


def test_unsafe_option_like_branch_is_rejected(repo):
    s = GitService(repo)
    with pytest.raises(ValueError):
        s.branch_create("--help")


def test_remote_push_fetch_pull_round_trip(repo, tmp_path):
    bare = tmp_path / "remote.git"
    sh(tmp_path, "init", "--bare", "--initial-branch=main", str(bare))
    s = GitService(repo)
    s.remote_add("origin", str(bare))
    s.push("origin", "main", set_upstream=True)
    clone = tmp_path / "clone"
    GitService.clone(str(bare), clone)
    sh(clone, "config", "user.name", "Other")
    sh(clone, "config", "user.email", "other@example.invalid")
    (clone / "from_clone.txt").write_text("remote\n")
    sh(clone, "add", "from_clone.txt")
    sh(clone, "commit", "-m", "remote change")
    sh(clone, "push", "origin", "main")
    s.fetch("origin")
    s.pull("origin", "main", strategy="ff-only")
    assert (repo / "from_clone.txt").is_file()


def test_stash_and_tag(repo):
    s = GitService(repo)
    (repo / "README.md").write_text("changed\n")
    s.stash_save("wip")
    assert s.status()["clean"] is True
    assert s.stash_list()
    s.stash_pop()
    assert not s.status()["clean"]
    sh(repo, "restore", "README.md")
    s.tag_create("v1.0.0")
    assert "v1.0.0" in s.tags()
    s.tag_delete("v1.0.0")
    assert "v1.0.0" not in s.tags()


def test_revert_and_cherry_pick_with_recovery_branch(repo):
    s = GitService(repo)
    (repo / "b.txt").write_text("b\n")
    sh(repo, "add", "b.txt")
    sh(repo, "commit", "-m", "add b")
    sha = sh(repo, "rev-parse", "HEAD")
    checkpoint = s.create_recovery_branch("before-revert")
    assert checkpoint.startswith("grw/recovery/")
    s.revert(sha)
    assert not (repo / "b.txt").exists()
    s.branch_create("pick-source")
    s.switch("pick-source")
    (repo / "c.txt").write_text("c\n")
    sh(repo, "add", "c.txt")
    sh(repo, "commit", "-m", "add c")
    csha = sh(repo, "rev-parse", "HEAD")
    s.switch("main")
    s.cherry_pick(csha)
    assert (repo / "c.txt").exists()


def test_remote_url_with_credentials_rejected(repo):
    s = GitService(repo)
    with pytest.raises(ValueError):
        s.remote_add("origin", "https://user:token@github.com/a/b.git")


def test_worktree_add_and_remove(repo, tmp_path):
    s = GitService(repo)
    path = tmp_path / "wt"
    s.worktree_add(path, "feature/wt", create_branch=True)
    assert (path / ".git").is_file()
    assert any(Path(w["path"]) == path for w in s.worktrees())
    s.worktree_remove(path)
    assert not path.exists()


def test_switch_fails_on_conflicting_local_changes_by_default(repo):
    s = GitService(repo)
    s.branch_create("feature/x")
    s.switch("feature/x")
    (repo / "README.md").write_text("feature version\n")
    sh(repo, "add", "README.md"); sh(repo, "commit", "-m", "feature edits README")
    s.switch("main")
    (repo / "README.md").write_text("conflicting local edit\n")
    with pytest.raises(Exception, match="overwritten|local changes"):
        s.switch("feature/x")
    assert s.status()["branch"] == "main"


def test_switch_stash_mode_carries_and_restores_changes(repo):
    s = GitService(repo)
    s.branch_create("feature/x"); s.switch("feature/x")
    (repo / "on_feature.txt").write_text("feature\n")
    sh(repo, "add", "on_feature.txt"); sh(repo, "commit", "-m", "add feature file")
    s.switch("main")
    (repo / "README.md").write_text("uncommitted local edit\n")
    result = s.switch("feature/x", mode="stash")
    assert result["switched"] is True and result["stashed"] is True and result["stash_pop_conflict"] is False
    assert s.status()["branch"] == "feature/x"
    assert (repo / "README.md").read_text() == "uncommitted local edit\n"


def test_switch_stash_mode_keeps_stash_when_pop_conflicts(repo):
    s = GitService(repo)
    s.branch_create("feature/x"); s.switch("feature/x")
    (repo / "README.md").write_text("feature version\n")
    sh(repo, "add", "README.md"); sh(repo, "commit", "-m", "feature edits README")
    s.switch("main")
    (repo / "README.md").write_text("conflicting local edit\n")
    result = s.switch("feature/x", mode="stash")
    assert result["switched"] is True and result["stashed"] is True and result["stash_pop_conflict"] is True
    assert s.status()["branch"] == "feature/x"
    assert s.stash_list(), "stash must be kept, not dropped, when the pop conflicts"


def test_switch_merge_mode_carries_non_conflicting_changes(repo):
    s = GitService(repo)
    s.branch_create("feature/x"); s.switch("feature/x")
    (repo / "new_on_feature.txt").write_text("feature\n")
    sh(repo, "add", "new_on_feature.txt"); sh(repo, "commit", "-m", "add feature file")
    s.switch("main")
    (repo / "untouched.txt").write_text("carried\n")
    result = s.switch("feature/x", mode="merge")
    assert result["switched"] is True
    assert (repo / "untouched.txt").read_text() == "carried\n"
    assert (repo / "new_on_feature.txt").exists()


def test_conflicts_lists_files_and_resolve_conflict_picks_a_side(repo):
    s = GitService(repo)
    s.branch_create("feature/x"); s.switch("feature/x")
    (repo / "README.md").write_text("feature version\n")
    sh(repo, "add", "README.md"); sh(repo, "commit", "-m", "feature edits README")
    s.switch("main")
    (repo / "README.md").write_text("main version\n")
    sh(repo, "add", "README.md"); sh(repo, "commit", "-m", "main edits README")
    with pytest.raises(Exception):
        s.merge("feature/x")
    assert [c["path"] for c in s.conflicts()] == ["README.md"]
    s.resolve_conflict("README.md", "theirs")
    assert s.conflicts() == []
    assert (repo / "README.md").read_text() == "feature version\n"


def test_stash_named_untracked_toggle_diff_and_branch(repo):
    s = GitService(repo)
    (repo / "README.md").write_text("changed\n")
    (repo / "new_untracked.txt").write_text("new\n")
    s.stash_save("wip work", include_untracked=True)
    assert s.status()["clean"] is True
    entry = s.stash_list()[0]
    assert "wip work" in entry["message"]
    assert "README.md" in s.stash_diff(entry["ref"])
    s.stash_branch("from-stash", entry["ref"])
    assert s.status()["branch"] == "from-stash"
    assert (repo / "new_untracked.txt").is_file()
    assert s.stash_list() == []


def test_stash_save_without_untracked_leaves_new_files(repo):
    s = GitService(repo)
    (repo / "README.md").write_text("changed\n")
    (repo / "new_untracked.txt").write_text("new\n")
    s.stash_save("tracked only", include_untracked=False)
    assert any(f["path"] == "new_untracked.txt" for f in s.status()["files"])
    assert s.status()["files"][0]["kind"] == "untracked" or len(s.status()["files"]) == 1


def test_remote_test_set_push_url_and_default_remote(repo, tmp_path):
    bare = tmp_path / "remote.git"
    sh(tmp_path, "init", "--bare", "--initial-branch=main", str(bare))
    s = GitService(repo)
    s.remote_add("origin", str(bare))
    result = s.remote_test("origin")
    assert result["ok"] is True
    s.remote_set_push_url("origin", str(bare))
    remotes = {r["name"]: r for r in s.remotes()}
    assert remotes["origin"]["push"] == str(bare)
    s.set_default_remote("origin")
    assert sh(repo, "config", "remote.pushDefault") == "origin"


def test_remote_test_reports_failure_for_unreachable_remote(repo, tmp_path):
    s = GitService(repo)
    s.remote_add("origin", str(tmp_path / "does-not-exist.git"))
    result = s.remote_test("origin")
    assert result["ok"] is False and result["detail"]


def test_tag_push_and_delete_remote(repo, tmp_path):
    bare = tmp_path / "remote.git"
    sh(tmp_path, "init", "--bare", "--initial-branch=main", str(bare))
    s = GitService(repo)
    s.remote_add("origin", str(bare))
    s.push("origin", "main", set_upstream=True)
    s.tag_create("v1.0.0")
    s.push("origin", "v1.0.0")
    assert sh(bare, "tag") == "v1.0.0"
    s.tag_delete_remote("v1.0.0", "origin")
    assert sh(bare, "tag") == ""


def test_lfs_track_untrack_and_status(repo):
    s = GitService(repo)
    assert s.lfs_available() is True
    s.lfs_track("*.bin")
    assert "*.bin" in s.lfs_tracked_patterns()
    assert isinstance(s.lfs_status(), str)
    s.lfs_untrack("*.bin")
    assert "*.bin" not in s.lfs_tracked_patterns()


def test_file_crud_create_and_move(repo):
    s = GitService(repo)
    rel = s.create_file("notes/todo.txt")
    assert (repo / rel).is_file()
    with pytest.raises(ValueError):
        s.create_file("notes/todo.txt")
    folder_rel = s.create_folder("assets")
    assert (repo / folder_rel).is_dir()
    moved = s.move_path("notes/todo.txt", "notes/done.txt")
    assert (repo / moved).is_file()
    assert not (repo / "notes/todo.txt").exists()


def test_reflog_reports_head_movements(repo):
    s = GitService(repo)
    s.branch_create("feature/y"); s.switch("feature/y"); s.switch("main")
    rows = s.reflog(limit=10)
    assert rows and all({"sha", "short", "selector", "action", "date"} <= set(r) for r in rows)


def test_recoverable_trash_and_restore(repo):
    s = GitService(repo)
    f = repo / "notes.txt"
    f.write_text("keep\n")
    trash_id = s.trash_file("notes.txt")
    assert not f.exists()
    entries = s.list_trash()
    assert any(x["id"] == trash_id for x in entries)
    s.restore_trash(trash_id)
    assert f.read_text() == "keep\n"
