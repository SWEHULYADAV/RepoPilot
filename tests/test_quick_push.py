from __future__ import annotations

from pathlib import Path
import subprocess

import pytest

from backend.git.service import GitService


def sh(cwd: Path, *args: str, check: bool = True) -> str:
    p = subprocess.run(["git", *args], cwd=cwd, text=True, capture_output=True, check=check)
    return p.stdout.strip()


@pytest.fixture
def repo(tmp_path):
    path = tmp_path / "repo"
    path.mkdir()
    sh(path, "init", "-b", "main")
    sh(path, "config", "user.name", "Initial")
    sh(path, "config", "user.email", "initial@example.invalid")
    (path / "README.md").write_text("start\n", encoding="utf-8")
    sh(path, "add", "README.md")
    sh(path, "commit", "-m", "initial")
    return path


def test_quick_push_configures_identity_creates_branch_commits_and_pushes(repo, tmp_path):
    bare = tmp_path / "remote.git"
    sh(tmp_path, "init", "--bare", "--initial-branch=main", str(bare))
    (repo / "feature.txt").write_text("feature\n", encoding="utf-8")
    service = GitService(repo)
    result = service.quick_push(
        remote_url=str(bare),
        name="Team User",
        email="team@example.invalid",
        branch_mode="new",
        new_branch="feature/gui",
        commit_message="add feature",
    )
    assert result["pushed"] is True
    assert result["branch"] == "feature/gui"
    assert sh(repo, "config", "user.name") == "Team User"
    assert sh(repo, "config", "user.email") == "team@example.invalid"
    assert sh(bare, "show-ref", "--verify", "refs/heads/feature/gui")
    assert service.status()["clean"] is True


def test_quick_push_refuses_to_silently_replace_existing_remote(repo, tmp_path):
    first = tmp_path / "first.git"; second = tmp_path / "second.git"
    sh(tmp_path, "init", "--bare", "--initial-branch=main", str(first))
    sh(tmp_path, "init", "--bare", "--initial-branch=main", str(second))
    service = GitService(repo)
    service.remote_add("origin", str(first))
    with pytest.raises(ValueError, match="already points"):
        service.quick_push(
            remote_url=str(second), name="User", email="u@example.invalid",
            branch_mode="current", commit_message="noop",
        )


def test_revert_and_cherry_pick_create_automatic_recovery_branches(repo):
    service = GitService(repo)
    (repo / "x.txt").write_text("x\n", encoding="utf-8")
    sh(repo, "add", "x.txt"); sh(repo, "commit", "-m", "add x")
    sha = sh(repo, "rev-parse", "HEAD")
    checkpoint = service.revert(sha)
    assert checkpoint.startswith("grw/recovery/")
    assert checkpoint in [b["name"] for b in service.branches()]

    service.branch_create("source"); service.switch("source")
    (repo / "y.txt").write_text("y\n", encoding="utf-8")
    sh(repo, "add", "y.txt"); sh(repo, "commit", "-m", "add y")
    ysha = sh(repo, "rev-parse", "HEAD")
    service.switch("main")
    checkpoint2 = service.cherry_pick(ysha)
    assert checkpoint2.startswith("grw/recovery/")
    assert (repo / "y.txt").is_file()


def test_quick_push_remote_mismatch_fails_before_identity_or_branch_mutation(repo, tmp_path):
    first = tmp_path / "first-preflight.git"
    second = tmp_path / "second-preflight.git"
    sh(tmp_path, "init", "--bare", "--initial-branch=main", str(first))
    sh(tmp_path, "init", "--bare", "--initial-branch=main", str(second))
    service = GitService(repo)
    service.remote_add("origin", str(first))

    with pytest.raises(ValueError, match="already points"):
        service.quick_push(
            remote_url=str(second),
            name="Mutating User",
            email="mutating@example.invalid",
            branch_mode="new",
            new_branch="feature/should-not-exist",
            commit_message="should not happen",
        )

    assert service.status()["branch"] == "main"
    assert sh(repo, "config", "user.name") == "Initial"
    assert sh(repo, "config", "user.email") == "initial@example.invalid"
    assert "feature/should-not-exist" not in [row["name"] for row in service.branches()]


def test_quick_push_blocks_oversized_regular_github_file_before_mutating_repo(repo):
    huge = repo / "huge.bin"
    with huge.open("wb") as fh:
        fh.seek(101 * 1024 * 1024)
        fh.write(b"x")
    service = GitService(repo)

    with pytest.raises(ValueError, match="100 MiB|Git LFS"):
        service.quick_push(
            remote_url="https://github.com/example/project.git",
            name="Large User",
            email="large@example.invalid",
            branch_mode="new",
            new_branch="feature/large",
            commit_message="large file",
        )

    assert service.status()["branch"] == "main"
    assert service.remotes() == []
    assert sh(repo, "config", "user.name") == "Initial"
    assert "feature/large" not in [row["name"] for row in service.branches()]


def test_quick_push_unreachable_remote_fails_before_identity_branch_or_remote_mutation(repo, tmp_path):
    service = GitService(repo)
    missing = tmp_path / "missing-remote.git"

    with pytest.raises(Exception, match="remote connectivity|repository|does not appear|fatal"):
        service.quick_push(
            remote_url=str(missing),
            name="Network User",
            email="network@example.invalid",
            branch_mode="new",
            new_branch="feature/network-preflight",
            commit_message="should not happen",
        )

    assert service.status()["branch"] == "main"
    assert service.remotes() == []
    assert sh(repo, "config", "user.name") == "Initial"
    assert "feature/network-preflight" not in [row["name"] for row in service.branches()]


def _seed_remote_branch(tmp_path: Path, bare: Path, label: str) -> None:
    seed = tmp_path / f"seed-{label}"
    seed.mkdir()
    sh(seed, "init", "-b", "main")
    sh(seed, "config", "user.name", "Seed")
    sh(seed, "config", "user.email", "seed@example.invalid")
    (seed / "remote-only.txt").write_text("remote\n", encoding="utf-8")
    sh(seed, "add", "remote-only.txt")
    sh(seed, "commit", "-m", "remote commit")
    sh(seed, "push", str(bare), "main")


def test_quick_push_diverged_remote_branch_fails_before_identity_branch_or_remote_mutation(repo, tmp_path):
    bare = tmp_path / "diverged.git"
    sh(tmp_path, "init", "--bare", "--initial-branch=main", str(bare))
    _seed_remote_branch(tmp_path, bare, "diverged")
    service = GitService(repo)
    service.branch_create("work")
    service.switch("work")

    with pytest.raises(ValueError, match="not present locally"):
        service.quick_push(
            remote_url=str(bare),
            name="Diverged User",
            email="diverged@example.invalid",
            branch_mode="main",
            commit_message="should not happen",
        )

    assert service.status()["branch"] == "work"
    assert service.remotes() == []
    assert sh(repo, "config", "user.name") == "Initial"
    assert sh(repo, "config", "user.email") == "initial@example.invalid"


def test_quick_push_on_unborn_repo_with_existing_remote_branch_fails_with_clear_message(tmp_path):
    fresh = tmp_path / "unborn"
    fresh.mkdir()
    sh(fresh, "init", "-b", "main")
    bare = tmp_path / "unborn-remote.git"
    sh(tmp_path, "init", "--bare", "--initial-branch=main", str(bare))
    _seed_remote_branch(tmp_path, bare, "unborn")
    service = GitService(fresh)
    (fresh / "new.txt").write_text("new\n", encoding="utf-8")

    with pytest.raises(ValueError, match="clone or pull"):
        service.quick_push(
            remote_url=str(bare),
            name="Unborn User",
            email="unborn@example.invalid",
            branch_mode="current",
            commit_message="should not happen",
        )

    assert service.remotes() == []


def test_git_services_for_the_same_repository_share_one_lock(repo, tmp_path):
    other = tmp_path / "other"
    other.mkdir()
    sh(other, "init", "-b", "main")
    assert GitService(repo)._lock is GitService(repo)._lock
    assert GitService(repo)._lock is not GitService(other)._lock


def test_quick_push_blocks_oversized_committed_github_blob_even_when_worktree_clean(repo):
    huge = repo / "committed-huge.bin"
    with huge.open("wb") as fh:
        fh.seek(101 * 1024 * 1024)
        fh.write(b"x")
    sh(repo, "add", "committed-huge.bin")
    sh(repo, "commit", "-m", "add huge local blob")
    service = GitService(repo)
    assert service.status()["clean"] is True

    with pytest.raises(ValueError, match="100 MiB|Git LFS"):
        service.quick_push(
            remote_url="https://github.com/example/project.git",
            name="Large User",
            email="large@example.invalid",
            branch_mode="current",
            commit_message="unused",
        )
