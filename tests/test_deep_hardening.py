from __future__ import annotations

from pathlib import Path
import subprocess

import pytest

from backend.git.runner import GitRunner
from backend.git.service import GitService
from backend.search.intent import interpret_task
from backend.search.query import build_queries


def sh(cwd: Path, *args: str, check: bool = True) -> str:
    proc = subprocess.run(["git", *args], cwd=cwd, text=True, capture_output=True, check=check)
    return proc.stdout.strip()


def make_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    sh(repo, "init", "-b", "main")
    sh(repo, "config", "user.name", "Deep Test")
    sh(repo, "config", "user.email", "deep@example.invalid")
    (repo / "file.txt").write_text("base\n", encoding="utf-8")
    sh(repo, "add", "file.txt")
    sh(repo, "commit", "-m", "base")
    return repo


def test_status_parses_rename_as_one_change(tmp_path):
    repo = make_repo(tmp_path)
    sh(repo, "mv", "file.txt", "renamed.txt")
    status = GitService(repo).status()
    assert status["total_files"] == 1
    assert status["files"] == [{"path": "renamed.txt", "old_path": "file.txt", "xy": "R ", "kind": "renamed"}]


def test_status_handles_unborn_branch_and_untracked_pagination(tmp_path):
    repo = tmp_path / "new"
    repo.mkdir()
    sh(repo, "init", "-b", "main")
    folder = repo / "src"
    folder.mkdir()
    for i in range(12):
        (folder / f"f{i:02d}.txt").write_text("x\n", encoding="utf-8")
    service = GitService(repo)
    first = service.status(limit=5, offset=0)
    second = service.status(limit=5, offset=5)
    assert first["branch"] == "main"
    assert first["total_files"] == 12
    assert len(first["files"]) == 5
    assert first["truncated"] is True
    assert first["next_offset"] == 5
    assert len(second["files"]) == 5
    assert second["offset"] == 5


def test_unstage_selected_works_before_first_commit(tmp_path):
    repo = tmp_path / "new"
    repo.mkdir()
    sh(repo, "init", "-b", "main")
    (repo / "a.txt").write_text("a\n", encoding="utf-8")
    service = GitService(repo)
    service.stage(["a.txt"])
    service.unstage(["a.txt"])
    status = service.status()
    assert status["files"][0]["kind"] == "untracked"


def test_quick_push_first_commit_works_on_fresh_repository(tmp_path):
    repo = tmp_path / "fresh"
    repo.mkdir()
    sh(repo, "init", "-b", "main")
    (repo / "README.md").write_text("hello\n", encoding="utf-8")
    remote = tmp_path / "remote.git"
    sh(tmp_path, "init", "--bare", "--initial-branch=main", str(remote))
    result = GitService(repo).quick_push(
        remote_url=str(remote),
        name="First User",
        email="first@example.invalid",
        branch_mode="current",
        commit_message="initial import",
    )
    assert result["pushed"] is True
    assert result["branch"] == "main"
    assert sh(remote, "show-ref", "--verify", "refs/heads/main")


class WindowsArgLimitRunner(GitRunner):
    def run(self, cwd, args, *, timeout=60.0, check=True, stdin=None):
        approx = len(self.executable) + sum(len(str(x)) + 1 for x in args)
        if approx > 30_000:
            raise RuntimeError("simulated Windows command-line length limit")
        return super().run(cwd, args, timeout=timeout, check=check, stdin=stdin)


def test_staging_many_selected_paths_does_not_depend_on_command_line_length(tmp_path):
    repo = make_repo(tmp_path)
    paths = []
    for i in range(1200):
        rel = f"bulk/segment_{i:04d}_long_filename_for_windows_limit.txt"
        path = repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x\n", encoding="utf-8")
        paths.append(rel)
    service = GitService(repo, runner=WindowsArgLimitRunner())
    service.stage(paths)
    staged = sh(repo, "diff", "--cached", "--name-only").splitlines()
    assert len(staged) == len(paths)


def test_merge_conflict_is_detected_and_can_be_aborted_without_git_bash(tmp_path):
    repo = make_repo(tmp_path)
    sh(repo, "switch", "-c", "feature")
    (repo / "file.txt").write_text("feature\n", encoding="utf-8")
    sh(repo, "commit", "-am", "feature")
    sh(repo, "switch", "main")
    (repo / "file.txt").write_text("main\n", encoding="utf-8")
    sh(repo, "commit", "-am", "main")
    service = GitService(repo)
    with pytest.raises(Exception):
        service.merge("feature")
    assert service.status()["operation"] == "merge"
    service.merge_abort()
    assert service.status()["operation"] is None
    assert service.status()["clean"] is True


def test_search_negation_does_not_swallow_positive_stack_and_avoid_terms_do_not_pollute_queries():
    intent = interpret_task("Python browser automation: avoid Selenium, use Playwright")
    assert intent.stacks == ("playwright",)
    assert intent.avoid == ("selenium",)
    assert all("selenium" not in q.lower() for q in build_queries(intent))


def test_search_avoids_common_word_framework_false_positives_and_understands_go_cobra():
    assert "react" not in interpret_task("Python tool that should react to filesystem changes").stacks
    assert "cobra" not in interpret_task("Python computer vision tool to identify cobra snakes").stacks
    intent = interpret_task("Go Cobra CLI with shell completion")
    assert intent.language == "Go"
    assert "cobra" in intent.stacks
    assert "shell completion" in intent.must_have


def test_query_planner_never_emits_qualifier_only_lanes():
    intent = interpret_task("Python CLI for log rotation")
    queries = build_queries(intent)
    forbidden = {"language:Python", "in:readme language:Python", "in:name,description,readme language:Python"}
    assert not forbidden.intersection(queries)


def test_rebase_conflict_can_be_aborted_without_git_bash(tmp_path):
    repo = make_repo(tmp_path)
    sh(repo, "switch", "-c", "feature")
    (repo / "file.txt").write_text("feature\n", encoding="utf-8")
    sh(repo, "commit", "-am", "feature")
    sh(repo, "switch", "main")
    (repo / "file.txt").write_text("main\n", encoding="utf-8")
    sh(repo, "commit", "-am", "main")
    sh(repo, "switch", "feature")
    service = GitService(repo)
    with pytest.raises(Exception):
        service.rebase("main")
    assert service.status()["operation"] == "rebase"
    service.rebase_abort()
    assert service.status()["operation"] is None
    assert service.status()["clean"] is True


def test_cherry_pick_conflict_can_continue_after_resolution_without_git_bash(tmp_path):
    repo = make_repo(tmp_path)
    base = sh(repo, "rev-parse", "HEAD")
    sh(repo, "switch", "-c", "side")
    (repo / "file.txt").write_text("side\n", encoding="utf-8")
    sh(repo, "commit", "-am", "side")
    side_sha = sh(repo, "rev-parse", "HEAD")
    sh(repo, "switch", "main")
    (repo / "file.txt").write_text("main\n", encoding="utf-8")
    sh(repo, "commit", "-am", "main")
    service = GitService(repo)
    with pytest.raises(Exception):
        service.cherry_pick(side_sha)
    assert service.status()["operation"] == "cherry-pick"
    (repo / "file.txt").write_text("resolved\n", encoding="utf-8")
    service.stage(["file.txt"])
    service.cherry_pick_continue()
    assert service.status()["operation"] is None
    assert service.status()["clean"] is True
    assert sh(repo, "rev-parse", "HEAD") != base


def test_large_network_git_operations_have_long_running_time_budget(tmp_path, monkeypatch):
    import backend.git.service as service_module
    calls = []

    class RecordingRunner(GitRunner):
        def run(self, cwd, args, *, timeout=60.0, check=True, stdin=None):
            calls.append((tuple(str(x) for x in args), timeout))
            return super().run(cwd, args, timeout=timeout, check=check, stdin=stdin)

    monkeypatch.setattr(service_module, "GitRunner", RecordingRunner)
    repo = make_repo(tmp_path)
    remote = tmp_path / "large.git"
    sh(tmp_path, "init", "--bare", "--initial-branch=main", str(remote))
    service = service_module.GitService(repo, runner=RecordingRunner())
    service.remote_add("origin", str(remote))
    service.push("origin", "main", set_upstream=True)
    service.fetch("origin")
    clone = tmp_path / "clone"
    service_module.GitService.clone(str(remote), clone)

    network = [(args, timeout) for args, timeout in calls if args and args[0] in {"push", "fetch", "pull", "clone"}]
    assert network
    assert all(timeout >= 900 for _, timeout in network)


def test_stage_all_and_unstage_all_work_on_unborn_repository(tmp_path):
    repo = tmp_path / "fresh-all"
    repo.mkdir()
    sh(repo, "init", "-b", "main")
    for name in ("a.txt", "b.txt"):
        (repo / name).write_text(name, encoding="utf-8")
    service = GitService(repo)
    service.stage_all()
    assert {item["kind"] for item in service.status()["files"]} == {"staged"}
    service.unstage_all()
    assert {item["kind"] for item in service.status()["files"]} == {"untracked"}


@pytest.mark.parametrize(
    ("mode", "new_branch", "expected_branch"),
    [("main", None, "main"), ("new", "feature/first", "feature/first")],
)
def test_quick_push_branch_modes_work_before_first_commit(tmp_path, mode, new_branch, expected_branch):
    repo = tmp_path / f"fresh-{mode}"
    repo.mkdir()
    sh(repo, "init", "-b", "main")
    (repo / "README.md").write_text("hello\n", encoding="utf-8")
    remote = tmp_path / f"{mode}.git"
    sh(tmp_path, "init", "--bare", "--initial-branch=main", str(remote))
    result = GitService(repo).quick_push(
        remote_url=str(remote),
        name="First User",
        email="first@example.invalid",
        branch_mode=mode,
        new_branch=new_branch,
        commit_message="initial import",
    )
    assert result["branch"] == expected_branch
    assert sh(remote, "show-ref", "--verify", f"refs/heads/{expected_branch}")


def test_diff_previews_untracked_text_file_without_staging_it(tmp_path):
    repo = tmp_path / "repo-untracked-preview"
    service = GitService.init(repo)
    (repo / "notes.txt").write_text("alpha\nbeta\n", encoding="utf-8")

    preview = service.diff(path="notes.txt")

    assert "Untracked file preview" in preview
    assert "alpha" in preview and "beta" in preview
    assert service.status()["files"][0]["kind"] == "untracked"
