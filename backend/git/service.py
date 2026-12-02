from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import re
import shutil
import threading
import uuid
from typing import Any

from backend.core.safety import credentialed_remote, normalize_project_path, validate_ref
import re as _re

_REV_OK = _re.compile(r"^[A-Za-z0-9._/~^{}:-]{1,120}$")


def _validate_revision(ref: str) -> str:
    """Validate a revision expression (HEAD~1, abc123, v1.0, origin/main).

    Unlike validate_ref (branch names), revisions may contain ~ and ^ for
    ancestry. Still refuses leading dashes, whitespace, and shell metachars.
    """
    if not isinstance(ref, str) or not ref.strip():
        raise ValueError("ref is required")
    value = ref.strip()
    if value.startswith("-") or not _REV_OK.match(value):
        raise ValueError("invalid revision")
    return value


def _validate_range_part(ref: str) -> str:
    """Validate one side of an `A..B` range.

    `_validate_revision` allows `..` because ancestry expressions need `.`, but
    a range endpoint containing `..` silently composes into something else:
    compare("a..b", "HEAD") built "a..b..HEAD", which git rejects as an unknown
    revision. Each side must therefore be a single revision.
    """
    value = _validate_revision(ref)
    if ".." in value:
        raise ValueError("each side of a range must be a single revision, not a range")
    return value
from .runner import GitRunner, GitError

_TRANSCRIPT_LIMIT = 4000


_PERCENT_STEP = _re.compile(r"^([A-Za-z][A-Za-z ]*):\s+\d{1,3}%")


def _transcript(result) -> str:
    """Human-readable transcript of a git command (stderr first: git reports
    network progress there).  Progress steps are collapsed to their final
    state, secrets are redacted and the whole thing is length-capped, so it is
    safe and readable to hand straight to the UI and the activity log."""
    from backend.observability import redact

    lines: list[str] = []
    latest: dict[str, int] = {}
    for chunk in (result.stderr, result.stdout):
        if not chunk:
            continue
        # Split on newlines only: splitlines() would also break on the
        # carriage returns that --progress uses to redraw a single line.
        for piece in chunk.split(chr(10)):
            line = piece.split(chr(13))[-1].rstrip()
            if not line:
                continue
            step = _PERCENT_STEP.match(line)
            if step:
                # 'Writing objects: 33%' ... '100%, done.' is one step, not five.
                label = step.group(1)
                if label in latest:
                    lines[latest[label]] = line
                    continue
                latest[label] = len(lines)
            lines.append(line)
    body = redact(chr(10).join(lines))
    if len(body) > _TRANSCRIPT_LIMIT:
        body = body[:_TRANSCRIPT_LIMIT] + chr(10) + "… (output truncated)"
    return body

NETWORK_TIMEOUT = 1800.0
REMOTE_PROBE_TIMEOUT = 180.0


class GitService:
    # ponytail: class-level, keyed by repo path so every request-scoped GitService
    # built for the same repo (backend/web.py constructs a fresh instance per HTTP
    # request) shares one real lock instead of each getting its own no-op lock.
    # Dict grows one entry per distinct repo path opened this process; fine for a
    # local dev tool, add an eviction policy if that ever matters.
    _repo_locks: dict[str, threading.RLock] = {}
    _registry_lock = threading.Lock()

    def __init__(self, repo: Path | str, runner: GitRunner | None = None):
        self.repo = normalize_project_path(str(repo))
        self.runner = runner or GitRunner()
        if not (self.repo / ".git").exists():
            # worktrees use a .git file, normal repos use a directory; bare repos are not workspace targets.
            probe = self.runner.run(self.repo, ["rev-parse", "--is-inside-work-tree"], check=False)
            if probe.returncode != 0 or probe.stdout.strip() != "true":
                raise ValueError(f"not a working Git repository: {self.repo}")
        key = str(self.repo)
        with GitService._registry_lock:
            lock = GitService._repo_locks.get(key)
            if lock is None:
                lock = threading.RLock()
                GitService._repo_locks[key] = lock
        self._lock = lock

    @classmethod
    def init(cls, path: Path | str, *, initial_branch: str = "main") -> "GitService":
        target = Path(path).expanduser().resolve()
        target.mkdir(parents=True, exist_ok=True)
        validate_ref(initial_branch)
        runner = GitRunner()
        runner.run(target, ["init", "-b", initial_branch])
        return cls(target, runner)

    @classmethod
    def clone(cls, remote: str, destination: Path | str, *, branch: str | None = None) -> "GitService":
        if credentialed_remote(remote):
            raise ValueError("remote URL must not contain embedded credentials")
        dest = Path(destination).expanduser().resolve()
        if dest.exists() and any(dest.iterdir()):
            raise ValueError("clone destination must be empty or absent")
        dest.parent.mkdir(parents=True, exist_ok=True)
        args = ["clone"]
        if branch:
            args += ["--branch", validate_ref(branch)]
        args += ["--", remote, str(dest)]
        runner = GitRunner()
        runner.run(dest.parent, args, timeout=NETWORK_TIMEOUT)
        return cls(dest, runner)

    def _git(self, *args: str, check: bool = True, timeout: float = 60.0, stdin: str | None = None):
        with self._lock:
            return self.runner.run(self.repo, list(args), check=check, timeout=timeout, stdin=stdin)

    def _relative(self, raw: str | Path, *, must_exist: bool = False) -> str:
        p = (self.repo / raw).resolve() if not Path(raw).is_absolute() else Path(raw).resolve()
        try:
            rel = p.relative_to(self.repo)
        except ValueError as exc:
            raise ValueError("path escapes repository") from exc
        # Every path component is checked, not just the first: `sub/.git/hooks/x`
        # is just as much git internals as `.git/x`, and writing a hook there is
        # code execution the next time the user checks out a branch.
        if not rel.parts or ".git" in rel.parts:
            raise ValueError("refusing .git/internal path")
        if must_exist and not p.exists():
            raise ValueError(f"path does not exist: {rel}")
        return rel.as_posix()

    def set_identity(self, name: str, email: str, *, global_scope: bool = False) -> None:
        if not name.strip() or not email.strip() or "\n" in name or "\n" in email:
            raise ValueError("valid name and email are required")
        args = ["config"] + (["--global"] if global_scope else [])
        cwd = Path.home() if global_scope else self.repo
        self.runner.run(cwd, [*args, "user.name", name.strip()])
        self.runner.run(cwd, [*args, "user.email", email.strip()])

    def _operation_state(self) -> str | None:
        git_dir_raw = self._git("rev-parse", "--git-dir").stdout.strip()
        git_dir = (self.repo / git_dir_raw).resolve() if not Path(git_dir_raw).is_absolute() else Path(git_dir_raw).resolve()
        if (git_dir / "rebase-merge").exists() or (git_dir / "rebase-apply").exists():
            return "rebase"
        if (git_dir / "CHERRY_PICK_HEAD").exists():
            return "cherry-pick"
        if (git_dir / "REVERT_HEAD").exists():
            return "revert"
        if (git_dir / "MERGE_HEAD").exists():
            return "merge"
        return None

    def _unmerged_stages(self) -> dict[str, set[int]]:
        """Map each unmerged path to the index stages that exist for it.

        Stage 1 is the merge base, 2 is ours, 3 is theirs. A modify/delete
        conflict is missing one of 2/3, which is exactly the case where
        `git checkout --ours|--theirs` fails with "does not have our version".
        Knowing the stages up front lets the UI hide the buttons that cannot
        work instead of offering the user a dead end.
        """
        stages: dict[str, set[int]] = {}
        out = self._git("ls-files", "--unmerged", "-z").stdout
        for record in out.split("\0"):
            if not record:
                continue
            # "<mode> <sha> <stage>\t<path>"
            meta, _, path = record.partition("\t")
            parts = meta.split()
            if not path or len(parts) < 3:
                continue
            try:
                stage = int(parts[2])
            except ValueError:
                continue
            stages.setdefault(path, set()).add(stage)
        return stages

    def conflicts(self) -> list[dict[str, Any]]:
        _, _, _, files = self._status_snapshot()
        conflicted = [f for f in files if f["kind"] == "conflict"]
        if not conflicted:
            return []
        try:
            stages = self._unmerged_stages()
        except GitError:
            stages = {}
        out: list[dict[str, Any]] = []
        for f in conflicted:
            present = stages.get(f["path"], set())
            has_ours, has_theirs = 2 in present, 3 in present
            if f["xy"] in {"AA", "DD"} or (has_ours and has_theirs):
                kind = "content"
            elif has_ours and not has_theirs:
                kind = "delete_by_them"
            elif has_theirs and not has_ours:
                kind = "delete_by_us"
            else:
                kind = "content"
            out.append({
                "path": f["path"],
                "xy": f["xy"],
                "kind": kind,
                "has_ours": has_ours,
                "has_theirs": has_theirs,
            })
        return out

    def conflict_detail(self, path: str) -> dict[str, Any]:
        """Everything the UI needs to render one conflict, including the
        working-tree text so it can offer a real edit box."""
        rel = self._relative(path)
        _, _, _, files = self._status_snapshot()
        match = next((f for f in files if f["path"] == rel and f["kind"] == "conflict"), None)
        if match is None:
            raise ValueError(f"no unmerged conflict on this path: {rel}")
        stages = self._unmerged_stages().get(rel, set())
        absolute = self.repo / rel
        try:
            content = absolute.read_text(encoding="utf-8", errors="replace")
            binary = False
        except (OSError, ValueError):
            content, binary = "", True
        return {
            "path": rel,
            "xy": match["xy"],
            "kind": "content",
            "has_ours": 2 in stages,
            "has_theirs": 3 in stages,
            "exists": absolute.exists(),
            "binary": binary,
            "content": "" if binary else content,
        }

    def resolve_conflict(self, path: str, side: str) -> None:
        """Take one side of a conflict and stage it.

        `git checkout --ours/--theirs` cannot express "accept the deletion" for
        a modify/delete conflict, so the missing side is handled explicitly:
        keeping the deletion means removing the file from the work tree and the
        index, keeping the file means restoring that stage.
        """
        if side not in {"ours", "theirs"}:
            raise ValueError("side must be ours or theirs")
        rel = self._relative(path)
        stages = self._unmerged_stages().get(rel)
        if stages is None:
            raise ValueError(f"no unmerged conflict on this path: {rel}")
        want_stage = 2 if side == "ours" else 3
        if want_stage in stages:
            self._git("checkout", f"--{side}", "--", rel)
            self._git("add", "--", rel)
            return
        # The chosen side deleted the file, so accepting it means the file goes.
        # `git rm --force` is the command that expresses "accept the deletion":
        # it drops the file from the work tree and the index in one step.
        # `git add -A` must not be used here — the file is still present on disk
        # (git leaves the other side's content in the tree), so `add -A` would
        # stage it as a fresh ADD and silently keep the file.
        self._git("rm", "--force", "--quiet", "--ignore-unmatch", "--", rel)
        remaining = self._unmerged_stages().get(rel)
        if remaining:
            raise ValueError(f"could not resolve {rel}; it is still unmerged (stages {sorted(remaining)})")

    def resolve_conflict_content(self, path: str, content: str) -> None:
        """Write a hand-merged file and stage it. This is what makes manual
        resolution possible without leaving the app."""
        if not isinstance(content, str):
            raise ValueError("content must be text")
        rel = self._relative(path)
        _, _, _, files = self._status_snapshot()
        if not any(f["path"] == rel and f["kind"] == "conflict" for f in files):
            raise ValueError(f"no unmerged conflict on this path: {rel}")
        if "<<<<<<<" in content or ">>>>>>>" in content:
            raise ValueError("remove the <<<<<<< / ======= / >>>>>>> markers before saving")
        target = self.repo / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        self._git("add", "--", rel)

    def _status_snapshot(self) -> tuple[str, int, int, list[dict[str, Any]]]:
        out = self._git("status", "--porcelain=v1", "-z", "-b", "--untracked-files=all").stdout
        records = out.split("\0")
        header = records[0] if records else ""
        branch = "(detached)"
        ahead = behind = 0
        if header.startswith("## "):
            summary = header[3:]
            import re
            unborn = re.match(r"(?:No commits yet|Initial commit) on (.+)$", summary)
            if unborn:
                branch = unborn.group(1).strip()
            elif summary.startswith("HEAD (no branch)") or summary.startswith("HEAD detached"):
                branch = "(detached)"
            else:
                branch = summary.split("...", 1)[0].split(" ", 1)[0]
            m = re.search(r"\[ahead (\d+)(?:, behind (\d+))?\]", summary)
            if m:
                ahead = int(m.group(1)); behind = int(m.group(2) or 0)
            else:
                m = re.search(r"\[behind (\d+)\]", summary)
                if m: behind = int(m.group(1))
        files: list[dict[str, Any]] = []
        index = 1
        while index < len(records):
            rec = records[index]
            index += 1
            if not rec or len(rec) < 3:
                continue
            xy = rec[:2]
            path = rec[3:] if rec[2] == " " else rec[2:].lstrip()
            old_path: str | None = None
            if ("R" in xy or "C" in xy) and index < len(records):
                old_path = records[index] or None
                index += 1
            if xy == "??":
                kind = "untracked"
            elif "U" in xy or xy in {"AA", "DD"}:
                kind = "conflict"
            elif "R" in xy:
                kind = "renamed"
            elif "C" in xy:
                kind = "copied"
            elif xy[0] not in {" ", "?"}:
                kind = "staged"
            elif xy[1] == "D":
                kind = "deleted"
            else:
                kind = "modified"
            item: dict[str, Any] = {"path": path, "xy": xy, "kind": kind}
            if old_path is not None:
                item["old_path"] = old_path
            files.append(item)
        return branch, ahead, behind, files

    def status(self, *, limit: int = 500, offset: int = 0) -> dict[str, Any]:
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 5000:
            raise ValueError("status limit must be an integer from 1 to 5000")
        if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0:
            raise ValueError("status offset must be a non-negative integer")
        branch, ahead, behind, all_files = self._status_snapshot()
        total = len(all_files)
        page = all_files[offset: offset + limit]
        next_offset = offset + len(page) if offset + len(page) < total else None
        prev_offset = max(0, offset - limit) if offset > 0 else None
        return {
            "branch": branch,
            "ahead": ahead,
            "behind": behind,
            "files": page,
            "total_files": total,
            "clean": total == 0,
            "offset": offset,
            "limit": limit,
            "truncated": next_offset is not None,
            "next_offset": next_offset,
            "prev_offset": prev_offset,
            "operation": self._operation_state(),
            # The status strip shows "pushes to <url>", so the remote belongs
            # with the rest of the project state. `git remote -v` reads no
            # files and takes no locks, so this is far cheaper than the
            # `git status` above it.
            "remotes": self.remotes(),
        }

    def _pathspec_stdin(self, paths: list[str]) -> str:
        if not paths:
            raise ValueError("at least one path is required")
        rels = [self._relative(p) for p in paths]
        return "\0".join(rels) + "\0"

    def stage(self, paths: list[str]) -> None:
        payload = self._pathspec_stdin(paths)
        self._git("add", "--pathspec-from-file=-", "--pathspec-file-nul", stdin=payload)

    def stage_all(self) -> None:
        self._git("add", "-A", "--", ".")

    def unstage_all(self) -> None:
        has_head = self._git("rev-parse", "--verify", "HEAD", check=False).returncode == 0
        if has_head:
            self._git("restore", "--staged", "--", ".")
        else:
            self._git("rm", "--cached", "-r", "--ignore-unmatch", "--", ".")

    def unstage(self, paths: list[str]) -> None:
        payload = self._pathspec_stdin(paths)
        has_head = self._git("rev-parse", "--verify", "HEAD", check=False).returncode == 0
        if has_head:
            self._git("restore", "--staged", "--pathspec-from-file=-", "--pathspec-file-nul", stdin=payload)
        else:
            self._git("rm", "--cached", "--ignore-unmatch", "--pathspec-from-file=-", "--pathspec-file-nul", stdin=payload)

    def diff(self, *, staged: bool = False, path: str | None = None) -> str:
        args = ["diff"] + (["--cached"] if staged else [])
        rel: str | None = None
        if path is not None:
            rel = self._relative(path)
            args.extend(["--", rel])
        out = self._git(*args).stdout
        if out or staged or rel is None:
            return out

        # `git diff` intentionally omits untracked files. Give the GUI a bounded
        # read-only preview so users can inspect a new file before staging it.
        tracked = self._git("ls-files", "--error-unmatch", "--", rel, check=False)
        candidate = self.repo / rel
        if tracked.returncode != 0 and candidate.is_file():
            try:
                with candidate.open("rb") as fh:
                    raw = fh.read(256 * 1024 + 1)
            except OSError:
                return ""
            if b"\x00" in raw[:8192]:
                return f"Untracked binary file: {rel} ({candidate.stat().st_size} bytes)"
            truncated = len(raw) > 256 * 1024
            text = raw[:256 * 1024].decode("utf-8", "replace")
            suffix = "\n\n[preview truncated at 256 KiB]" if truncated else ""
            return f"Untracked file preview: {rel}\n\n{text}{suffix}"
        return out

    def commit(self, message: str, *, amend: bool = False) -> str:
        if not isinstance(message, str) or not message.strip():
            raise ValueError("commit message is required")
        body = message.strip()
        args = ["commit"]
        if amend: args.append("--amend")
        # A long message goes through stdin rather than `-m`. Windows caps a
        # single argv element at 32767 characters, so a pasted changelog died
        # with a bare "WinError 206: The filename or extension is too long".
        if len(body) > 4000:
            self._git(*args, "--file=-", stdin=body)
        else:
            self._git(*args, "-m", body)
        return self._git("rev-parse", "HEAD").stdout.strip()

    def branches(self) -> list[dict[str, Any]]:
        fmt = "%(refname:short)%00%(HEAD)%00%(upstream:short)%00%(objectname:short)"
        out = self._git("for-each-ref", "--format", fmt, "refs/heads/").stdout
        rows=[]
        for line in out.splitlines():
            parts=line.split("\0")
            if len(parts)>=4:
                rows.append({"name":parts[0],"current":parts[1]=="*","upstream":parts[2] or None,"sha":parts[3]})
        return rows

    def branch_create(self, name: str, start: str | None = None) -> None:
        validate_ref(name)
        args=["branch", name]
        if start: args.append(validate_ref(start))
        self._git(*args)

    def switch(self, name: str, *, mode: str = "fail") -> dict[str, Any]:
        """Switch branches, with an explicit choice for uncommitted local changes.

        mode="fail" (default): plain `git switch`; raises GitError if local changes
        would be overwritten — unchanged behavior for existing callers.
        mode="merge": `git switch --merge` carries non-conflicting local changes and
        leaves conflict markers for real conflicts (surfaced by conflicts()/operation()).
        mode="stash": stash (incl. untracked) before switching, then pop after. If the
        pop conflicts the stash is kept rather than losing work; caller sees stash_pop_conflict.
        """
        if mode not in {"fail", "stash", "merge"}:
            raise ValueError("switch mode must be fail, stash, or merge")
        validate_ref(name)
        if mode == "merge":
            self._git("switch", "--merge", "--", name)
            return {"switched": True, "mode": mode}
        if mode == "stash":
            _, _, _, files = self._status_snapshot()
            stashed = bool(files)
            if stashed:
                self._git("stash", "push", "-u", "-m", f"grw: before switch to {name}")
            try:
                self._git("switch", "--", name)
            except GitError:
                if stashed:
                    self._git("stash", "pop", check=False)
                raise
            pop_conflict = False
            if stashed:
                pop = self._git("stash", "pop", check=False)
                pop_conflict = pop.returncode != 0
            return {"switched": True, "mode": mode, "stashed": stashed, "stash_pop_conflict": pop_conflict}
        self._git("switch", "--", name)
        return {"switched": True, "mode": mode}

    def branch_rename(self, old: str, new: str) -> None:
        self._git("branch", "-m", validate_ref(old), validate_ref(new))

    def branch_delete(self, name: str, *, force: bool = False) -> None:
        self._git("branch", "-D" if force else "-d", "--", validate_ref(name))

    def branch_delete_remote(self, name: str, remote: str = "origin") -> None:
        """Delete a branch on the remote (`git push <remote> --delete <name>`).

        No --force variants; plain delete only — a protected branch still
        refuses on the server side, which is the correct behavior.
        """
        self._git("push", validate_ref(remote), "--delete", "--", validate_ref(name), timeout=NETWORK_TIMEOUT)

    def reset(self, ref: str = "HEAD", *, mode: str = "mixed", confirmation: str | None = None) -> None:
        """Move HEAD (and optionally the working tree) to `ref`.

        mode="soft": keep index and working tree. mode="mixed" (git default):
        reset index, keep working tree. mode="hard": reset both — destructive,
        so requires confirmation == f"reset-hard:{ref}".
        """
        if mode not in {"soft", "mixed", "hard"}:
            raise ValueError("reset mode must be soft, mixed, or hard")
        target = _validate_revision(ref)
        if mode == "hard":
            if confirmation != f"reset-hard:{target}":
                raise ValueError(f"confirmation must equal reset-hard:{target}")
            # No "--" here: target is a validated revision, not a pathspec.
            self._git("reset", "--hard", target)
            return
        self._git("reset", "--soft" if mode == "soft" else "--mixed", target)

    def clean_preview(self, *, directories: bool = True) -> list[str]:
        """List untracked paths that `clean` would remove (dry run)."""
        args = ["clean", "-d" if directories else "", "-n", "--", "."]
        out = self._git(*[a for a in args if a]).stdout
        return [line.strip().removeprefix("Would remove ") for line in out.splitlines() if line.strip()]

    def clean_untracked(self, *, directories: bool = True, confirmation: str | None = None) -> list[str]:
        """Delete untracked files/dirs. Destructive - exact confirmation text.


        Returns the paths that were removed. That has to be the list from
        *before* the clean: taking it afterwards returned an always-empty
        preview, so the UI reported "Removed 0 untracked item(s)" immediately
        after deleting three files. `git clean -n` is exactly the set `-f` then
        removes, so the dry run is the honest answer, not an estimate.
        """
        expected = "clean-untracked"
        if confirmation != expected:
            raise ValueError(f"confirmation must equal {expected!r}")
        removed = self.clean_preview(directories=directories)
        args = [a for a in (["clean", "-d" if directories else "", "-f", "--", "."]) if a]
        self._git(*args)
        return removed

    def discard_changes(self, paths: list[str], *, confirmation: str | None = None) -> list[str]:
        """Discard working-tree changes for specific paths.

        Destructive per-path; tracked paths go through `git checkout --
        <paths>` on the stdin pathspec protocol. Requires confirmation ==
        "discard-changes".

        Untracked paths are a separate case: `git checkout --` cannot touch a
        file git has never seen, so it fails with "pathspec did not match any
        file(s) known to git" — a dead end for the user, since the changes list
        shows untracked files with the same Discard control. Those are moved to
        the recoverable trash instead of being deleted outright, and the
        returned list names them so the UI can say what happened.
        """
        if not paths:
            raise ValueError("at least one path is required")
        if confirmation != "discard-changes":
            raise ValueError('confirmation must equal "discard-changes"')
        tracked, untracked = self._split_tracked(paths)
        if tracked:
            payload = self._pathspec_stdin(tracked)
            self._git("checkout", "--pathspec-from-file=-", "--pathspec-file-nul", "--", stdin=payload)
        trashed: list[str] = []
        for rel in untracked:
            # Trash rather than delete: the file was never in git, so nothing
            # else can bring it back.
            if (self.repo / rel).exists():
                self._trash(rel)
                trashed.append(rel)
        return trashed

    def gitignore_get(self) -> str:
        path = self.repo / ".gitignore"
        try:
            return path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return ""

    def gitignore_append(self, patterns: list[str]) -> str:
        """Append patterns to .gitignore, returns the new content."""
        if not patterns or not all(isinstance(p, str) and p.strip() for p in patterns):
            raise ValueError("patterns must be a non-empty array of strings")
        clean = [p.strip() for p in patterns]
        path = self.repo / ".gitignore"
        existing = self.gitignore_get()
        addition = "".join(f"\n{p}" for p in clean if p not in existing.splitlines())
        if addition:
            prefix = "" if (not existing or existing.endswith("\n")) else "\n"
            path.write_text(existing + prefix + addition + "\n", encoding="utf-8")
        return self.gitignore_get()

    def compare(self, left: str, right: str) -> str:
        """Diff two revisions. Revisions like HEAD~2 are accepted, not just
        branch names, so this is usable for "what did I just change"."""
        return self._git("diff", f"{_validate_range_part(left)}..{_validate_range_part(right)}").stdout

    def merge(self, ref: str, *, no_ff: bool = False) -> None:
        args=["merge"] + (["--no-ff"] if no_ff else []) + ["--", validate_ref(ref)]
        self._git(*args)

    def rebase(self, ref: str) -> None:
        self._git("rebase", validate_ref(ref))

    def merge_abort(self) -> None:
        self._git("merge", "--abort")

    def merge_continue(self, message: str | None = None) -> str:
        """Finish a merge that stopped on conflicts.

        `git merge --continue` only works once the index is clean of unmerged
        entries, and it would otherwise open an editor. The explicit
        `git commit` path is used instead so the user is never dropped into a
        message prompt they cannot see, and so the default merge message is
        still used when no message is supplied.
        """
        if self._operation_state() != "merge":
            raise ValueError("no merge is in progress")
        _, _, _, files = self._status_snapshot()
        remaining = [f["path"] for f in files if f["kind"] == "conflict"]
        if remaining:
            raise ValueError(
                "still unresolved: " + ", ".join(remaining[:5])
                + (" ..." if len(remaining) > 5 else "")
            )
        if message and message.strip():
            self.commit(message.strip())
        else:
            # Reuse git's own generated merge message rather than inventing one.
            self._git("-c", "core.editor=true", "merge", "--continue")
        head = self._git("rev-parse", "HEAD").stdout.strip()
        return head

    def rebase_abort(self) -> None:
        self._git("rebase", "--abort")

    def rebase_continue(self) -> None:
        self._git("-c", "core.editor=true", "rebase", "--continue")

    def fetch(self, remote: str = "origin", *, prune: bool = False) -> str:
        validate_ref(remote)
        args=["fetch", "--progress"] + (["--prune"] if prune else []) + ["--", remote]
        return _transcript(self._git(*args, timeout=NETWORK_TIMEOUT)) or f"Fetched from {remote} — already up to date."

    def pull(self, remote: str = "origin", branch: str | None = None, *, strategy: str = "merge") -> str:
        validate_ref(remote)
        if strategy not in {"merge", "rebase", "ff-only"}: raise ValueError("unsupported pull strategy")
        flag = {"merge":"--no-rebase", "rebase":"--rebase", "ff-only":"--ff-only"}[strategy]
        args=["pull", "--progress", flag, "--", remote]
        if branch: args.append(validate_ref(branch))
        return _transcript(self._git(*args, timeout=NETWORK_TIMEOUT)) or f"Pulled from {remote} — already up to date."

    def push(self, remote: str = "origin", branch: str | None = None, *, set_upstream: bool = False, force_with_lease: bool = False) -> str:
        validate_ref(remote)
        args=["push", "--progress"]
        if set_upstream: args.append("--set-upstream")
        if force_with_lease: args.append("--force-with-lease")
        args.extend(["--", remote])
        if branch: args.append(validate_ref(branch))
        return _transcript(self._git(*args, timeout=NETWORK_TIMEOUT)) or f"Pushed to {remote} — nothing new to send."

    def remotes(self) -> list[dict[str,str]]:
        out=self._git("remote","-v").stdout
        seen={}
        for line in out.splitlines():
            parts=line.split()
            if len(parts)>=3:
                name,url,kind=parts[0],parts[1],parts[2].strip("()")
                seen.setdefault(name,{"name":name})[kind]=url
        return list(seen.values())

    def remote_add(self, name: str, url: str) -> None:
        validate_ref(name)
        if credentialed_remote(url): raise ValueError("remote URL must not contain embedded credentials")
        self._git("remote","add","--",name,url)

    def remote_set_url(self, name: str, url: str) -> None:
        validate_ref(name)
        if credentialed_remote(url): raise ValueError("remote URL must not contain embedded credentials")
        self._git("remote","set-url","--",name,url)

    def remote_remove(self, name: str) -> None:
        self._git("remote","remove","--",validate_ref(name))

    def remote_prune(self, name: str) -> None:
        self._git("remote","prune","--",validate_ref(name))

    def remote_set_push_url(self, name: str, url: str) -> None:
        validate_ref(name)
        if credentialed_remote(url): raise ValueError("remote URL must not contain embedded credentials")
        self._git("remote","set-url","--push","--",name,url)

    def remote_test(self, name: str = "origin") -> dict[str, Any]:
        validate_ref(name)
        probe = self._git("ls-remote", "--heads", "--", name, check=False, timeout=REMOTE_PROBE_TIMEOUT)
        ok = probe.returncode == 0
        return {"ok": ok, "detail": "" if ok else (probe.stderr or probe.stdout or "connectivity check failed").strip()}

    def set_default_remote(self, name: str) -> None:
        validate_ref(name)
        self._git("config", "remote.pushDefault", name)

    @staticmethod
    def _is_github_com_remote(url: str) -> bool:
        value = url.strip().lower()
        return (
            value.startswith("https://github.com/")
            or value.startswith("http://github.com/")
            or value.startswith("git@github.com:")
            or value.startswith("ssh://git@github.com/")
        )

    def _push_preflight(self, remote_url: str) -> list[str]:
        """Check working-tree and committed large-file hazards before mutation."""
        warnings: list[str] = []
        blocked: list[str] = []
        warning_paths: set[str] = set()
        blocked_paths: set[str] = set()
        github_com = self._is_github_com_remote(remote_url)
        _, _, _, changed_files = self._status_snapshot()
        for item in changed_files:
            raw = item.get("path")
            if not isinstance(raw, str):
                continue
            candidate = self.repo / raw
            try:
                if not candidate.is_file():
                    continue
                size = candidate.stat().st_size
            except OSError:
                continue
            if size < 50 * 1024 * 1024:
                continue
            size_mib = size / (1024 * 1024)
            attr = self._git("check-attr", "filter", "--", raw, check=False).stdout.lower()
            lfs_tracked = "filter: lfs" in attr
            suffix = " (Git LFS tracked)" if lfs_tracked else ""
            warnings.append(f"large file: {raw} ({size_mib:.1f} MiB){suffix}")
            warning_paths.add(raw)
            if github_com and size > 100 * 1024 * 1024 and not lfs_tracked:
                blocked.append(f"{raw} ({size_mib:.1f} MiB)")
                blocked_paths.add(raw)

        # A clean working tree can still contain a >100 MiB blob in local history
        # that GitHub will reject on first push. `ls-tree -l` reports the committed
        # blob's logical size; a properly committed LFS object is only a small pointer.
        if github_com and self._git("rev-parse", "--verify", "HEAD", check=False).returncode == 0:
            tree = self._git("ls-tree", "-r", "-l", "HEAD", check=False).stdout
            for line in tree.splitlines():
                if "	" not in line:
                    continue
                meta, raw = line.split("	", 1)
                parts = meta.split()
                if len(parts) < 4 or not parts[3].isdigit():
                    continue
                size = int(parts[3])
                if size >= 50 * 1024 * 1024 and raw not in warning_paths:
                    warnings.append(f"committed large Git object: {raw} ({size / (1024 * 1024):.1f} MiB)")
                    warning_paths.add(raw)
                if size > 100 * 1024 * 1024 and raw not in blocked_paths:
                    blocked.append(f"{raw} ({size / (1024 * 1024):.1f} MiB committed blob)")
                    blocked_paths.add(raw)

        if blocked:
            sample = ", ".join(blocked[:3])
            more = f" and {len(blocked) - 3} more" if len(blocked) > 3 else ""
            raise ValueError(
                "GitHub regular Git rejects files larger than 100 MiB. "
                f"Configure Git LFS or remove/rewrite the oversized file(s) before Quick Push: {sample}{more}"
            )
        return warnings

    def quick_push(
        self,
        *,
        remote_url: str,
        name: str,
        email: str,
        branch_mode: str = "current",
        new_branch: str | None = None,
        commit_message: str = "",
        remote: str = "origin",
        replace_remote: bool = False,
    ) -> dict[str, Any]:
        """Run the safe daily push flow without force or history rewriting.

        Existing remotes are never silently repointed. Existing remote branches are
        fetched first and a behind/diverged branch is refused instead of force-pushed.
        """
        validate_ref(remote)
        if credentialed_remote(remote_url):
            raise ValueError("remote URL must not contain embedded credentials")
        if not isinstance(remote_url, str) or not remote_url.strip():
            raise ValueError("remote URL is required")
        if branch_mode not in {"current", "main", "new"}:
            raise ValueError("branch_mode must be current, main, or new")

        # Validate an existing remote before changing identity or branch state. A typo
        # in the requested URL must fail transactionally rather than leaving the
        # workspace half-mutated. Explicit replacement remains an authorized change.
        existing = next((row for row in self.remotes() if row.get("name") == remote), None)
        existing_url = "" if existing is None else (existing.get("fetch") or existing.get("push") or "")
        if existing is not None and existing_url != remote_url.strip() and not replace_remote:
            raise ValueError(f"remote {remote!r} already points to {existing_url!r}; explicit replacement is required")

        warnings = self._push_preflight(remote_url.strip())

        current = self.status()["branch"]
        names = {row["name"] for row in self.branches()}
        has_head = self._git("rev-parse", "--verify", "HEAD", check=False).returncode == 0
        if branch_mode == "current":
            if current == "(detached)":
                raise ValueError("detached HEAD cannot be quick-pushed; create or switch to a branch")
            branch = current
        elif branch_mode == "main":
            branch = "main"
        else:
            if not new_branch:
                raise ValueError("new_branch is required when branch_mode is new")
            branch = validate_ref(new_branch)

        # Probe the requested URL itself before changing identity, branch, or remote
        # configuration. This catches typos/auth/connectivity failures transactionally.
        listed = self._git(
            "ls-remote", "--heads", "--", remote_url.strip(), f"refs/heads/{branch}",
            check=False, timeout=REMOTE_PROBE_TIMEOUT,
        )
        if listed.returncode != 0:
            raise GitError((listed.stderr or listed.stdout or "remote connectivity check failed").strip())
        remote_exists = bool(listed.stdout.strip())

        # Compare against the remote branch while the workspace is still untouched.
        # Fetching by URL (not by remote name) keeps this ahead of remote configuration,
        # so a diverged branch aborts without leaving changed identity/branch/remote.
        remote_ref = f"refs/remotes/{remote}/{branch}"
        if remote_exists:
            self._git("fetch", "--", remote_url.strip(), f"{branch}:{remote_ref}", timeout=NETWORK_TIMEOUT)
            if not has_head:
                raise ValueError("remote branch already has commits but this repository has none; clone or pull instead of quick-pushing")
            counts = self._git("rev-list", "--left-right", "--count", f"HEAD...{remote_ref}").stdout.split()
            if len(counts) >= 2 and int(counts[1]) > 0:
                raise ValueError("remote branch has commits not present locally; pull/merge before pushing")

        self.set_identity(name, email)
        if branch_mode in {"main", "new"} and current != branch:
            if not has_head:
                self._git("branch", "-m", branch)
            else:
                if branch not in names:
                    self.branch_create(branch)
                self.switch(branch)

        if existing is None:
            self.remote_add(remote, remote_url.strip())
        elif existing_url != remote_url.strip():
            self.remote_set_url(remote, remote_url.strip())

        status_before = self.status()
        commit_sha: str | None = None
        if status_before["files"]:
            if not isinstance(commit_message, str) or not commit_message.strip():
                raise ValueError("commit message is required when the working tree has changes")
            self.stage_all()
            staged = self._git("diff", "--cached", "--quiet", check=False)
            if staged.returncode != 0:
                commit_sha = self.commit(commit_message.strip())
        transcript = self.push(remote, branch, set_upstream=True)
        return {
            "pushed": True,
            "transcript": transcript,
            "remote": remote,
            "remote_url": remote_url.strip(),
            "branch": branch,
            "commit": commit_sha or self._git("rev-parse", "HEAD").stdout.strip(),
            "warnings": warnings,
            "remote_branch_preexisted": remote_exists,
        }

    def stash_save(self, message: str = "GitRepoWorkbench", *, include_untracked: bool = True) -> None:
        args=["stash","push"]
        if include_untracked: args.append("-u")
        args.extend(["-m",message[:200]])
        self._git(*args)

    @staticmethod
    def _stash_ref(ref: str) -> str:
        """Validate a stash reference before it reaches git.

        These were the only ref-taking methods that skipped validation, so a ref
        like `--help` was passed straight through as an option.
        """
        if not isinstance(ref, str) or not ref.strip():
            raise ValueError("a stash reference is required")
        value = ref.strip()
        if not _re.fullmatch(r"stash@\{\d+\}", value):
            raise ValueError("stash reference must look like stash@{0}")
        return value

    def _stash_restore(self, args: list[str], ref: str, *, verb: str) -> None:
        """Run a stash restore command and explain the one failure users hit.

        `git stash pop/apply/branch` refuses outright when a file the stash
        carries as untracked already exists in the work tree ("X already
        exists, no checkout"). The stash is left intact, so the safe recovery is
        to move or remove the blocking file — which the raw git text never says.
        """
        try:
            self._git(*args)
        except GitError as exc:
            text = str(exc)
            match = _re.search(r"^(?P<name>.+?) already exists, no checkout$", text, _re.MULTILINE)
            if match:
                raise GitError(
                    f"Could not {verb} the stash: '{match.group('name')}' already exists in this "
                    "folder, and the stash wants to restore its own copy of that file. Nothing was "
                    "changed and the stash is still safe. Rename or move that file (or discard it), "
                    f"then {verb} the stash again."
                ) from exc
            raise

    def stash_diff(self, ref: str = "stash@{0}") -> str:
        return self._git("stash", "show", "-p", self._stash_ref(ref)).stdout

    def stash_branch(self, name: str, ref: str = "stash@{0}") -> None:
        validate_ref(name)
        self._stash_restore(["stash", "branch", name, self._stash_ref(ref)], ref, verb="restore from")

    def stash_list(self) -> list[dict[str,str]]:
        out=self._git("stash","list","--format=%gd%x00%H%x00%s").stdout
        rows=[]
        for line in out.splitlines():
            p=line.split("\0")
            if len(p)>=3: rows.append({"ref":p[0],"sha":p[1],"message":p[2]})
        return rows

    def stash_apply(self, ref: str = "stash@{0}") -> None:
        self._stash_restore(["stash", "apply", self._stash_ref(ref)], ref, verb="apply")

    def stash_pop(self, ref: str = "stash@{0}") -> None:
        self._stash_restore(["stash", "pop", self._stash_ref(ref)], ref, verb="pop")

    def stash_drop(self, ref: str = "stash@{0}") -> None:
        self._git("stash", "drop", self._stash_ref(ref))

    def tags(self) -> list[str]:
        return [x for x in self._git("tag","--list").stdout.splitlines() if x]

    def tag_create(self, name: str, ref: str | None = None, *, message: str | None = None) -> None:
        validate_ref(name)
        args=["tag"]
        if message: args.extend(["-a",name,"-m",message])
        else: args.append(name)
        if ref: args.append(validate_ref(ref))
        self._git(*args)

    def tag_delete(self, name: str) -> None:
        self._git("tag","-d","--",validate_ref(name))

    def tag_delete_remote(self, name: str, remote: str = "origin") -> None:
        validate_ref(remote); validate_ref(name)
        self._git("push", "--", remote, f":refs/tags/{name}", timeout=NETWORK_TIMEOUT)

    def lfs_available(self) -> bool:
        return self._git("lfs", "version", check=False).returncode == 0

    def lfs_status(self) -> str:
        return self._git("lfs", "status").stdout

    def lfs_tracked_patterns(self) -> list[str]:
        path = self.repo / ".gitattributes"
        if not path.is_file():
            return []
        patterns = []
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            parts = line.split()
            if len(parts) >= 2 and any(p == "filter=lfs" for p in parts[1:]):
                patterns.append(parts[0])
        return patterns

    @staticmethod
    def _validate_lfs_pattern(pattern: str) -> str:
        if not isinstance(pattern, str) or not pattern.strip() or pattern.strip().startswith("-"):
            raise ValueError("invalid LFS pattern")
        return pattern.strip()

    def lfs_track(self, pattern: str) -> None:
        self._git("lfs", "track", self._validate_lfs_pattern(pattern))

    def lfs_untrack(self, pattern: str) -> None:
        self._git("lfs", "untrack", self._validate_lfs_pattern(pattern))

    # -- LFS objects -------------------------------------------------------
    # `lfs ls-files` / `pull` / `push` are what you actually need once a repo
    # uses LFS; tracking a pattern alone does not move any object.

    def lfs_ls_files(self) -> list[dict[str, str]]:
        """Tracked LFS files with their real size on disk (the pointer in git
        is only a few lines, so `status` never shows the true weight)."""
        if self._git("lfs", "version", check=False).returncode != 0:
            raise ValueError("Git LFS is not installed. Run `winget install GitHub.GitLFS`.")
        out = self._git("lfs", "ls-files", "--long").stdout
        rows: list[dict[str, str]] = []
        for line in out.splitlines():
            # "<oid> * <path> (<size>)" or "<oid> - <path> (<size>)"
            match = re.match(r"^(?P<oid>[0-9a-f]{64}) (?P<marker>[*\-]) (?P<path>.+?)(?: \((?P<size>[^)]+)\))?$", line.strip())
            if not match:
                continue
            rows.append({
                "oid": match.group("oid"),
                "downloaded": match.group("marker") == "*",
                "path": match.group("path"),
                "size": match.group("size") or "",
            })
        return rows

    def lfs_pull(self) -> str:
        return self._git("lfs", "pull", timeout=NETWORK_TIMEOUT).stdout.strip()

    def lfs_push(self) -> str:
        return self._git("lfs", "push", timeout=NETWORK_TIMEOUT).stdout.strip()

    def lfs_prune(self, *, confirm: bool = False) -> str:
        """Drop local LFS objects that are already on the remote.

        Destructive to the local cache, so it is opt-in twice: the caller must
        pass confirm=True, and the UI asks first.
        """
        if not confirm:
            raise ValueError("lfs prune deletes local LFS objects; pass confirm=True")
        return self._git("lfs", "prune", timeout=NETWORK_TIMEOUT).stdout.strip()

    # -- blame -------------------------------------------------------------
    # "Who changed this line, and in which commit" is the single most common
    # reason to open a terminal against a working tree.

    def blame(self, path: str) -> list[dict[str, str]]:
        rel = self._relative(path, must_exist=True)
        out = self._git("blame", "--line-porcelain", "--", rel).stdout
        commits: dict[str, dict[str, str]] = {}
        rows: list[dict[str, str]] = []
        current_sha: str | None = None
        for line in out.splitlines():
            if re.match(r"^[0-9a-f]{40} \d+ \d+", line):
                parts = line.split(" ")
                current_sha = parts[0]
                lineno = parts[2]
                continue
            if line.startswith("author ") and current_sha:
                commits.setdefault(current_sha, {})["author"] = line[7:]
            elif line.startswith("author-time ") and current_sha:
                commits[current_sha]["time"] = line[12:]
            elif line.startswith("summary ") and current_sha:
                commits[current_sha]["summary"] = line[8:]
            elif line.startswith("\t"):
                if current_sha is None:
                    continue
                info = commits.get(current_sha, {})
                rows.append({
                    "sha": current_sha,
                    "short": current_sha[:8],
                    "line": lineno or "",
                    "author": info.get("author", "?"),
                    "time": info.get("time", ""),
                    "summary": info.get("summary", ""),
                    "text": line[1:],
                })
        return rows

    # -- notes -------------------------------------------------------------

    def notes_list(self, ref: str | None = None) -> list[dict[str, str]]:
        """Every annotated commit, with the note text.

        Two shapes have to be handled: `git notes list` with no argument prints
        "<note-object-sha> <annotated-sha>", but with an object argument it
        prints only the note SHA and no text anywhere. Listing everything and
        reading each note back is the only way to get real content, and it is
        also what a GUI wants to display.
        """
        out = self._git("notes", "--ref", "commits", "list").stdout
        wanted: set[str] | None = None
        if ref:
            target = _validate_range_part(ref)
            resolved = self._git("rev-parse", target, check=False).stdout.strip()
            if resolved:
                wanted = {resolved}
        rows: list[dict[str, str]] = []
        for line in out.splitlines():
            parts = line.split()
            if len(parts) < 2:
                continue
            note_sha, annotated = parts[0], parts[1]
            if wanted is not None and annotated not in wanted:
                continue
            text = self._git("notes", "--ref", "commits", "show", annotated,
                             check=False).stdout.strip()
            rows.append({"note_sha": note_sha, "sha": annotated, "short": annotated[:8], "note": text})
        return rows

    def notes_show(self, ref: str = "HEAD") -> str:
        target = _validate_range_part(ref)
        return self._git("notes", "--ref", "commits", "show", target).stdout.strip()

    def notes_add(self, ref: str, text: str) -> None:
        if not isinstance(text, str) or not text.strip():
            raise ValueError("note text is required")
        target = _validate_range_part(ref)
        # stdin keeps a multi-line note off the command line entirely.
        self._git("notes", "--ref", "commits", "add", "-f", "-F", "-", target, stdin=text)

    def notes_remove(self, ref: str) -> None:
        self._git("notes", "--ref", "commits", "remove", _validate_range_part(ref))

    # -- bisect ------------------------------------------------------------
    # Finding the commit that broke something is a loop, not one command, so
    # it is modelled as explicit steps the UI can drive.

    # git's own verdict when a bisect converges, e.g.
    # "# first 'bad' commit: [abc1234] commit 2".
    _BISECT_CULPRIT = re.compile(r"^# first 'bad' commit: \[(?P<sha>[0-9a-f]{7,40})\]")

    def bisect_start(self, ref: str = "HEAD") -> dict[str, str]:
        bad = _validate_range_part(ref)
        # `--no-checkout` keeps the working tree untouched, which matters in a
        # GUI. It also means HEAD does NOT move: git records the commit it
        # wants tested in BISECT_EXPECTED_REV, which `_bisect_pending` reads.
        self._git("bisect", "start", "--no-checkout", bad)
        return self.bisect_state()

    def _bisect_log_marks(self) -> tuple[set[str], set[str]]:
        good: set[str] = set()
        bad: set[str] = set()
        for line in self._git("bisect", "log", check=False).stdout.splitlines():
            match = re.match(r"^# (good|bad): \[([0-9a-f]{7,40})\]", line.strip())
            if match:
                (good if match.group(1) == "good" else bad).add(match.group(2))
        return good, bad

    def _bisect_pending(self) -> str:
        """The commit git currently wants tested, read from git itself.

        `BISECT_EXPECTED_REV` is the file git's own `bisect run` reads to learn
        which commit to build, and it exists only while a pick remains. Reading
        it rather than remembering the last command's output is what makes the
        state survive: dispatch builds a fresh GitService for every request, so
        anything held on the instance is empty again by the time the next
        request asks.
        """
        result = self._git("rev-parse", "--verify", "--quiet", "BISECT_EXPECTED_REV",
                           check=False)
        sha = (result.stdout or "").strip()
        return sha if re.fullmatch(r"[0-9a-f]{7,40}", sha) else ""

    def _culprit_from_log(self, log: str) -> str:
        """The first bad commit, as recorded by git when the bisect converged.

        git writes `# first 'bad' commit: [<sha>] subject` as the final line of
        the bisect log. That is git's own verdict rather than this app's guess,
        and it is on disk for the next request to read.
        """
        for line in reversed((log or "").splitlines()):
            match = self._BISECT_CULPRIT.match(line.strip())
            if match:
                return match.group("sha")
        return ""

    def bisect_state(self) -> dict[str, str]:
        log = self._git("bisect", "log", check=False).stdout
        active = bool(self._bisect_log_marks()[0] or self._bisect_log_marks()[1]) or "bisect start" in log
        good, bad = self._bisect_log_marks()
        head = self._git("rev-parse", "HEAD", check=False).stdout.strip()
        # In --no-checkout mode HEAD never moves, so the commit git selected has
        # to be read from git's own state rather than from HEAD.
        # git's verdict line wins: once it has written "# first 'bad' commit"
        # the search is over, and it leaves BISECT_EXPECTED_REV still pointing
        # at that same commit -- so testing for the pending commit first would
        # report a converged culprit as work still to do, forever.
        culprit = self._culprit_from_log(log)
        test = "" if culprit else self._bisect_pending()
        shown = culprit or test or head
        subject = ""
        if shown:
            subject = self._git("log", "-1", "--pretty=%s", shown, check=False).stdout.strip()
        return {
            "active": "true" if active else "false",
            "head": head,
            "test": test,
            "culprit": culprit,
            "sha": shown,
            "short": shown[:8] if shown else "",
            "subject": subject,
            "good": sorted(good),
            "bad": sorted(bad),
            "log": log.strip(),
        }

    def bisect_mark(self, verdict: str, ref: str | None = None) -> dict[str, str]:
        """Record good/bad/skip. `ref` marks a commit other than the current
        one, which is what the first step of a bisect always is."""
        if verdict not in {"good", "bad", "skip"}:
            raise ValueError("verdict must be good, bad or skip")
        args = ["bisect", verdict]
        if ref:
            args.append(_validate_range_part(ref))
        result = self._git(*args, check=False)
        if result.returncode != 0:
            raise GitError((result.stderr or result.stdout or "git bisect failed").strip())
        # No bookkeeping here on purpose. The commit git wants tested lives in
        # BISECT_EXPECTED_REV and the converged culprit in the bisect log, both
        # on disk, so the next request reads the same values this one would.
        return self.bisect_state()

    def bisect_reset(self) -> dict[str, str]:
        self._git("bisect", "reset")
        return self.bisect_state()

    # -- repository health -------------------------------------------------

    def fsck(self) -> str:
        """`git fsck` reports unreachable/dangling objects. It exits non-zero
        when it finds problems, which is normal output rather than a failure,
        so the exit code is deliberately ignored."""
        return self._git("fsck", "--no-progress", check=False).stdout.strip()

    def count_objects(self, *, verbose: bool = True) -> str:
        return self._git("count-objects", *(["-v"] if verbose else []), check=False).stdout.strip()

    def gc(self, *, aggressive: bool = False, prune: str | None = None) -> str:
        """Repack and prune. Safe by design (git keeps a reflog window), but it
        is slow on a large history, hence the long timeout.

        `--prune` takes its expiry as `--prune=<date>`, not as a following
        argument. Passing them separately made git exit 129 with a usage error
        for *every* value, and `check=False` then swallowed that and returned an
        empty string, so a gc that never ran looked exactly like one that had.
        Failures are therefore raised now rather than hidden.
        """
        args = ["gc"]
        if aggressive:
            args.append("--aggressive")
        if prune:
            args.append(f"--prune={prune}")
        return self._git(*args, timeout=NETWORK_TIMEOUT).stdout.strip()

    def prune(self, *, dry_run: bool = True) -> str:
        args = ["prune", "-n"] if dry_run else ["prune"]
        return self._git(*args, check=False).stdout.strip()

    # -- worktree housekeeping --------------------------------------------

    def worktree_prune(self) -> str:
        return self._git("worktree", "prune", "-v", check=False).stdout.strip()

    def worktree_lock(self, path: Path | str, *, lock: bool = True) -> None:
        target = Path(path).expanduser().resolve()
        self._git("worktree", "unlock" if not lock else "lock", str(target))

    # -- remote housekeeping ----------------------------------------------

    def remote_rename(self, old: str, new: str) -> None:
        self._git("remote", "rename", validate_ref(old), validate_ref(new))

    def remote_show(self, name: str = "origin") -> str:
        return self._git("remote", "show", validate_ref(name), check=False).stdout.strip()

    def remote_set_head(self, name: str = "origin", *, mode: str = "auto", branch: str | None = None) -> str:
        if mode not in {"auto", "hard"}:
            raise ValueError("mode must be auto or hard")
        # git wants the flag form: `--auto` / `--hard`, not the bare words,
        # which it reads as a remote branch named "auto".
        args = ["remote", "set-head", validate_ref(name), f"--{mode}"]
        if mode == "hard":
            if not branch:
                raise ValueError("branch is required when mode is hard")
            args.append(validate_ref(branch))
        return self._git(*args, timeout=REMOTE_PROBE_TIMEOUT).stdout.strip()

    # -- branch plumbing that a GUI needs ---------------------------------

    def switch_detach(self, ref: str) -> str:
        self._git("switch", "--detach", _validate_revision(ref))
        return self.status()["branch"]

    def switch_orphan(self, name: str) -> str:
        """`git switch --orphan` starts a branch with no history. The index is
        emptied by git itself; anything already there is left untouched."""
        self._git("switch", "--orphan", validate_ref(name))
        return self.status()["branch"]

    def cherry(self, upstream: str, head: str = "HEAD") -> list[dict[str, str]]:
        """Commits in `head` that are not in `upstream`, with a + / - marker.

        `git cherry` answers "which of my commits still need to go upstream",
        which `git log` alone cannot.
        """
        up = _validate_range_part(upstream)
        hd = _validate_range_part(head)
        # `git cherry` takes upstream and head as two separate arguments. The
        # `A...B` range form is not valid here: git resolves the whole string as
        # one commit-ish and fails with "unknown commit".
        out = self._git("cherry", "-v", up, hd).stdout
        rows: list[dict[str, str]] = []
        for line in out.splitlines():
            sign, _, rest = line.partition(" ")
            if sign not in {"+", "-"}:
                continue
            sha, _, subject = rest.partition(" ")
            if sha:
                rows.append({"sign": sign, "sha": sha, "short": sha[:8], "subject": subject,
                             "upstream": sign == "-"})
        return rows

    def describe(self) -> str:
        """`git describe` names the current commit by its nearest tag, which is
        the version string a build wants and `log` does not provide."""
        return self._git("describe", "--tags", "--always", "--dirty").stdout.strip()

    def fetch_all(self, *, prune: bool = False) -> str:
        args = ["fetch", "--all", "--progress"]
        if prune:
            args.append("--prune")
        return self._git(*args, timeout=NETWORK_TIMEOUT).stdout.strip()

    def push_all(self, remote: str = "origin") -> str:
        return self._git("push", "--progress", validate_ref(remote), "--all", timeout=NETWORK_TIMEOUT).stdout.strip()

    def push_tags(self, remote: str = "origin") -> str:
        return self._git("push", "--progress", validate_ref(remote), "--tags", timeout=NETWORK_TIMEOUT).stdout.strip()

    # -- history reshaping, without an editor ------------------------------
    #
    # `git rebase -i` is a text editor, which a GUI cannot offer, and faking
    # one means driving GIT_SEQUENCE_EDITOR and GIT_EDITOR -- fragile, and it
    # breaks silently when git changes the todo format. The everyday goals are
    # only three, and each has a deterministic plumbing equivalent:
    #
    #   squash/fixup a run  ->  reset --soft <upstream> + one commit
    #   drop / reorder      ->  cherry-pick the wanted commits onto <upstream>
    #   reword              ->  commit --amend -m

    def rebase_todo(self, upstream: str) -> list[dict[str, str]]:
        """The commits an interactive rebase would list, oldest first."""
        up = _validate_range_part(upstream)
        out = self._git("log", "--reverse", "--pretty=%H%x00%h%x00%s", f"{up}..HEAD").stdout
        rows: list[dict[str, str]] = []
        for line in out.splitlines():
            parts = line.split("\0")
            if len(parts) >= 3:
                rows.append({"sha": parts[0], "short": parts[1], "subject": parts[2], "action": "pick"})
        return rows

    _REBASE_ACTIONS = {"pick", "reword", "squash", "fixup", "drop"}

    def rebase_todo_apply(self, upstream: str, plan: list[dict[str, str]]) -> dict[str, Any]:
        """Apply a rebase plan. `plan` is a list of {sha, action, message?}.

        The original branch is left recoverable as grw/recovery/... and the
        plan is applied onto a detached HEAD first: if any cherry-pick fails,
        nothing has moved the branch yet, so there is no half-applied history
        to unpick.
        """
        if not plan:
            raise ValueError("a rebase plan needs at least one entry")
        up = _validate_range_part(upstream)
        seen: set[str] = set()
        kept: list[tuple[str, str, str]] = []  # (sha, action, message)
        for entry in plan:
            if not isinstance(entry, dict):
                raise ValueError("each plan entry must be an object")
            sha = str(entry.get("sha", "")).strip()
            action = str(entry.get("action", "pick")).strip()
            if action not in self._REBASE_ACTIONS:
                raise ValueError(f"rebase action must be one of {sorted(self._REBASE_ACTIONS)}")
            if not re.fullmatch(r"[0-9a-fA-F]{7,40}", sha):
                raise ValueError("each plan entry needs a commit SHA")
            if sha in seen:
                raise ValueError("the same commit appears twice in the plan")
            seen.add(sha)
            if action == "drop":
                continue
            message = entry.get("message")
            if action == "reword" and (not isinstance(message, str) or not message.strip()):
                raise ValueError("a reword entry needs a replacement message")
            kept.append((sha, action, str(message or "").strip()))

        if not kept:
            raise ValueError("every entry is dropped; there is nothing to rebase onto")

        # Split the plan into groups the way `git rebase -i` does: a squash or a
        # fixup folds into the commit immediately before it, so only a *run* of
        # them collapses into one commit. Treating any squash in the plan as a
        # reason to fold the whole plan destroyed every unrelated pick in it --
        # [pick A, pick B, squash C] lost B's commit entirely.
        groups: list[list[tuple[str, str, str]]] = []
        for entry in kept:
            if entry[1] in {"squash", "fixup"}:
                if not groups:
                    raise ValueError(
                        "a squash or fixup needs a commit before it to fold into")
                groups[-1].append(entry)
            else:
                groups.append([entry])

        checkpoint = self.create_recovery_branch(label="before-rebase")
        branch = self.status()["branch"]
        if branch == "(detached)":
            raise ValueError("a rebase plan needs a checked-out branch")
        if self._git("status", "--porcelain").stdout.strip():
            raise ValueError("commit or stash your working-tree changes before reshaping history")

        # Replay every group onto the upstream, detached, so the branch only
        # moves once the whole plan has applied.
        self._git("switch", "--detach", up)
        try:
            for group in groups:
                head_sha, head_action, head_message = group[0]
                self._git("cherry-pick", "--allow-empty", "--keep-redundant-commits", head_sha)
                if head_action == "reword":
                    # The cherry-pick already recorded the commit, so the new
                    # subject is an amend. A plain `commit` here would find
                    # nothing staged and fail.
                    self.commit(head_message, amend=True)
                folded = group[1:]
                if not folded:
                    continue
                # The group collapses: the folded commits are applied to the
                # index without committing, then amended into the one commit.
                # The folded commit inherits the head's message, each squash
                # appends its own, and a fixup keeps what is already there.
                message = self._git("log", "-1", "--pretty=%B", head_sha).stdout.strip()
                if head_action == "reword":
                    message = head_message
                for sha, action, _ in folded:
                    self._git("cherry-pick", "--no-commit", "--allow-empty", sha)
                    if action == "squash":
                        body = self._git("log", "-1", "--pretty=%B", sha).stdout.strip()
                        message = f"{message}\n\n{body}".strip()
                self.commit(message or "squashed commits", amend=True)
        except Exception:
            # `--no-commit` cherry-picks leave conflicts in the index without a
            # sequencer to abort, so the tree is cleaned explicitly. Nothing of
            # the user's is at risk: the tree was verified clean before this
            # started and the branch has not been moved yet.
            self._git("cherry-pick", "--abort", check=False)
            self._git("reset", "--hard", check=False)
            self._git("switch", "--", branch, check=False)
            raise ValueError(
                "The rewritten history did not apply cleanly, so nothing was changed. "
                f"Your branch '{branch}' is untouched and a copy is kept at {checkpoint}."
            )
        new_head = self._git("rev-parse", "HEAD").stdout.strip()
        self._git("branch", "--force", branch, new_head)
        self._git("switch", "--", branch)
        collapsed = sum(len(group) - 1 for group in groups)
        note = (f"Folded {collapsed} commit(s) into "
                f"{len(groups)} and replayed {len(groups)} onto {up}."
                if collapsed else f"Replayed {len(kept)} commit(s) onto {up}.")
        return {"ok": True, "branch": branch, "checkpoint": checkpoint, "note": note}

    def create_file(self, path: str) -> str:
        rel = self._relative(path)
        target = self.repo / rel
        if target.exists(): raise ValueError("path already exists")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.touch()
        return rel

    def create_folder(self, path: str) -> str:
        rel = self._relative(path)
        target = self.repo / rel
        if target.exists(): raise ValueError("path already exists")
        target.mkdir(parents=True)
        return rel

    def move_path(self, src: str, dest: str) -> str:
        src_rel = self._relative(src, must_exist=True)
        dest_rel = self._relative(dest)
        src_path = self.repo / src_rel
        dest_path = self.repo / dest_rel
        if dest_path.exists(): raise ValueError("destination already exists")
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(src_path), str(dest_path))
        return dest_rel

    def reflog(self, limit: int = 50) -> list[dict[str, str]]:
        limit = max(1, min(int(limit), 200))
        out = self._git("reflog", f"-{limit}", "--date=iso-strict", "--pretty=format:%H%x00%h%x00%gd%x00%gs%x00%ad").stdout
        rows = []
        for line in out.splitlines():
            p = line.split("\0")
            if len(p) >= 5:
                rows.append(dict(zip(("sha", "short", "selector", "action", "date"), p[:5])))
        return rows

    def log(
        self,
        limit: int = 50,
        *,
        offset: int = 0,
        search: str | None = None,
        author: str | None = None,
        since: str | None = None,
        until: str | None = None,
        path: str | None = None,
        all_refs: bool = False,
    ) -> list[dict[str, str]]:
        """Commit history, with the filters people actually reach for.

        Previously the format string was fixed and nothing could be narrowed, so
        "what did I change last Tuesday" and "what touched this file" both
        required dropping into a terminal.
        """
        limit = max(1, min(int(limit), 200))
        if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0:
            raise ValueError("offset must be a non-negative integer")
        args = ["log", f"--skip={offset}", f"-{limit}", "--date=iso-strict",
                "--pretty=format:%H%x00%h%x00%an%x00%ae%x00%ad%x00%s"]
        if all_refs:
            args.append("--all")
        if search and search.strip():
            # --fixed-strings: a user pasting "fix: don't" must not hand git a
            # regex, and must not have its punctuation silently change meaning.
            args.extend(["--fixed-strings", "--grep", search.strip(), "--regexp-ignore-case"])
        if author and author.strip():
            args.extend(["--author", author.strip()])
        if since and str(since).strip():
            args.append(f"--since={str(since).strip()}")
        if until and str(until).strip():
            args.append(f"--until={str(until).strip()}")
        if path and str(path).strip():
            # Path scoping needs its own `--` so a leading dash in a filename
            # cannot become an option.
            args.extend(["--", self._relative(str(path).strip())])
        if self._git("rev-parse", "--verify", "HEAD", check=False).returncode != 0:
            # A branch created with `switch --orphan` has no commits yet, and
            # `git log` exits 128 there. That is an empty history, not an error.
            return []
        out = self._git(*args).stdout
        rows = []
        for line in out.splitlines():
            p = line.split("\0")
            if len(p) >= 6:
                rows.append(dict(zip(("sha", "short", "author", "email", "date", "subject"), p[:6])))
        return rows

    def show_commit(self, ref: str, *, stat: bool = True) -> dict[str, str]:
        """Full detail for one commit: the whole message, the files it touched,
        and the patch. The history list used to show only a one-line subject,
        so "what did this commit actually change" needed a terminal."""
        target = _validate_range_part(ref)
        args = ["show", "--date=iso-strict", "--no-color",
                "--pretty=format:%H%x00%h%x00%an%x00%ae%x00%ad%x00%B%x00%P"]
        args.append(target)
        raw = self._git(*args).stdout
        header, _, patch = raw.partition("\x00" * 6)
        # The pretty format ends with a newline, then the patch follows.
        patch = patch.lstrip("\n")
        if stat:
            try:
                files = self._git("show", "--stat=200", "--no-color", "--pretty=format:", target).stdout.strip()
            except GitError:
                files = ""
        else:
            files = ""
        parts = header.split("\0")
        if len(parts) < 7:
            raise ValueError(f"could not read commit {target}")
        return {
            "sha": parts[0], "short": parts[1], "author": parts[2], "email": parts[3],
            "date": parts[4], "message": parts[5].strip(), "parents": parts[6].strip(),
            "stat": files, "patch": patch,
        }

    def create_recovery_branch(self, label: str = "checkpoint") -> str:
        safe="".join(ch if ch.isalnum() or ch in "-_" else "-" for ch in label).strip("-") or "checkpoint"
        stamp=datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        name=f"grw/recovery/{stamp}-{safe}-{uuid.uuid4().hex[:6]}"
        self._git("branch", name, "HEAD")
        return name

    def revert(self, sha: str) -> str:
        sha = validate_ref(sha)
        checkpoint = self.create_recovery_branch("before-revert")
        self._git("revert", "--no-edit", sha)
        return checkpoint

    def cherry_pick(self, sha: str) -> str:
        sha = validate_ref(sha)
        checkpoint = self.create_recovery_branch("before-cherry-pick")
        self._git("cherry-pick", sha)
        return checkpoint

    def cherry_pick_abort(self) -> None:
        self._git("cherry-pick", "--abort")

    def cherry_pick_continue(self) -> None:
        self._git("-c", "core.editor=true", "cherry-pick", "--continue")

    def revert_abort(self) -> None:
        self._git("revert", "--abort")

    def revert_continue(self) -> None:
        self._git("-c", "core.editor=true", "revert", "--continue")

    def worktrees(self) -> list[dict[str,Any]]:
        out=self._git("worktree","list","--porcelain").stdout
        rows=[]; current={}
        for line in out.splitlines()+[""]:
            if not line:
                if current: rows.append(current); current={}
                continue
            key,*rest=line.split(" ",1); val=rest[0] if rest else True
            if key=="worktree": current["path"]=val
            elif key=="branch": current["branch"]=str(val).removeprefix("refs/heads/")
            else: current[key]=val
        return rows

    def worktree_add(self, path: Path | str, branch: str, *, create_branch: bool = False, start: str | None = None) -> None:
        target=Path(path).expanduser().resolve()
        branch=validate_ref(branch)
        if target.exists() and any(target.iterdir()): raise ValueError("worktree destination must be empty or absent")
        args=["worktree","add"]
        if create_branch:
            args.extend(["-b",branch,str(target)])
            if start: args.append(validate_ref(start))
        else:
            args.extend([str(target),branch])
        self._git(*args)

    def worktree_remove(self, path: Path | str, *, force: bool = False) -> None:
        target=Path(path).expanduser().resolve()
        args=["worktree","remove"] + (["--force"] if force else []) + [str(target)]
        self._git(*args)

    @property
    def _trash_root(self) -> Path:
        git_dir=self._git("rev-parse","--git-dir").stdout.strip()
        g=(self.repo / git_dir).resolve() if not Path(git_dir).is_absolute() else Path(git_dir).resolve()
        return g / "grw-trash"

    def _trash(self, rel: str) -> str:
        """Move a repo-relative path into the recoverable trash.

        Shared by `trash_file` and `discard_changes` so both routes produce
        the same restorable entry in `.git/grw-trash`.
        """
        src = self.repo / rel
        ident = f"{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S')}-{uuid.uuid4().hex[:10]}"
        root = self._trash_root / ident
        root.mkdir(parents=True, exist_ok=False)
        shutil.move(str(src), str(root / "payload"))
        (root / "meta.json").write_text(
            json.dumps({"id": ident, "original": rel}, indent=2) + "\n", encoding="utf-8")
        return ident

    def trash_file(self, path: str) -> str:
        rel = self._relative(path, must_exist=True)
        return self._trash(rel)

    def _split_tracked(self, paths: list[str]) -> tuple[list[str], list[str]]:
        """Partition repo-relative paths into tracked and untracked.

        `git checkout --` only works on tracked paths, and `git clean` only on
        untracked ones, so any per-path destructive action has to know which
        bucket a path is in before it picks a git command.

        The status snapshot is the source of truth here rather than
        `git ls-files`: ls-files has no `--pathspec-from-file`, so selecting
        many files would hit the Windows command-line limit.
        """
        if not paths:
            return [], []
        rels = [self._relative(p) for p in paths]
        _, _, _, files = self._status_snapshot()
        untracked = {f["path"] for f in files if f["kind"] == "untracked"}
        return [p for p in rels if p not in untracked], [p for p in rels if p in untracked]

    def list_trash(self) -> list[dict[str,str]]:
        root=self._trash_root
        if not root.is_dir(): return []
        out=[]
        for d in sorted(root.iterdir(),reverse=True):
            try:
                data=json.loads((d/"meta.json").read_text(encoding="utf-8"))
                if isinstance(data,dict) and (d/"payload").exists(): out.append({"id":str(data.get("id")),"original":str(data.get("original"))})
            except (OSError,json.JSONDecodeError):
                continue
        return out

    def restore_trash(self, ident: str) -> str:
        if not ident or "/" in ident or "\\" in ident or ".." in ident: raise ValueError("invalid trash id")
        root=self._trash_root / ident
        data=json.loads((root/"meta.json").read_text(encoding="utf-8"))
        rel=self._relative(str(data["original"]))
        dest=self.repo / rel
        if dest.exists(): raise ValueError("restore destination already exists")
        dest.parent.mkdir(parents=True,exist_ok=True)
        shutil.move(str(root/"payload"),str(dest))
        shutil.rmtree(root)
        return rel

    # -- submodules ----------------------------------------------------
    # A submodule is a nested repository pinned at one commit. The terminal
    # equivalents are `git submodule status/add/update/sync`; the failure mode
    # this panel exists for is a clone that never initialized them, which
    # otherwise shows up as mysteriously empty folders.

    _SUBMODULE_PATH_OK = re.compile(r"^[A-Za-z0-9._/-]{1,200}$")

    def submodule_status(self) -> list[dict[str, str]]:
        """One row per submodule: sha, path, and whether it is in sync.

        `git submodule status` prefixes each line: ` ` in sync, `-` never
        initialized, `+` checked out at a different commit than recorded, `U`
        a merge conflict. An empty list means no submodules, not an error.
        """
        out = self._git("submodule", "status", check=False).stdout
        rows: list[dict[str, str]] = []
        for line in out.splitlines():
            if not line.strip():
                continue
            flag, _, rest = line[0], line[0], line[1:].strip()
            sha, _, tail = rest.partition(" ")
            path, _, describe = tail.partition(" ")
            rows.append({"state": {" ": "in-sync", "-": "not-initialized",
                                   "+": "different-commit", "U": "conflict"}.get(flag, "unknown"),
                         "sha": sha, "path": path, "describe": describe.strip("()")})
        return rows

    def _validate_submodule_path(self, path: str) -> str:
        if not isinstance(path, str) or not path.strip():
            raise ValueError("submodule path is required")
        # No silent rewriting: a leading slash almost certainly means the user
        # pasted an absolute path, and quietly turning it relative would put
        # the submodule somewhere they did not ask for.
        value = path.strip().replace("\\", "/")
        if (not self._SUBMODULE_PATH_OK.match(value) or ".." in value
                or value.startswith(("-", ".git", "/")) or value.endswith("/")
                or "/.git/" in value or "//" in value):
            raise ValueError("invalid submodule path")
        return value

    def submodule_add(self, url: str, path: str) -> str:
        """Record a new submodule. Network-bound, so cancellable like a clone."""
        if not isinstance(url, str) or not url.strip():
            raise ValueError("submodule URL is required")
        clean = url.strip()
        if credentialed_remote(clean):
            raise ValueError("remote URL must not contain embedded credentials")
        rel = self._validate_submodule_path(path)
        if (self.repo / rel).exists():
            raise ValueError(f"something already exists at {rel}")
        return self._git("submodule", "add", "--", clean, rel,
                         timeout=NETWORK_TIMEOUT).stdout.strip()

    def submodule_update(self, path: str | None = None) -> str:
        """Clone missing submodules and check out the recorded commits.

        With no path this is the standard first command after cloning a repo
        whose folders came back empty: `git submodule update --init`.
        """
        args = ["submodule", "update", "--init"]
        if path:
            args += ["--", self._validate_submodule_path(path)]
        return self._git(*args, timeout=NETWORK_TIMEOUT).stdout.strip()

    def submodule_sync(self) -> str:
        """Rewrite submodule URLs from a changed .gitmodules. Read-only work."""
        return self._git("submodule", "sync").stdout.strip()

    # -- hooks ----------------------------------------------------------
    # Hooks are executable files git runs on events (pre-commit, pre-push...).
    # Listing and viewing them is inspection; enabling one arms code, so enable
    # and disable are separate explicit steps and editing never arms anything
    # by itself. Nothing here executes a hook.

    _HOOK_NAME_OK = re.compile(r"^[A-Za-z0-9._-]{1,80}$")

    def _hooks_dir(self) -> Path:
        git_dir_raw = self._git("rev-parse", "--git-dir").stdout.strip()
        git_dir = (self.repo / git_dir_raw).resolve() if not Path(git_dir_raw).is_absolute() else Path(git_dir_raw).resolve()
        hooks = git_dir / "hooks"
        hooks.mkdir(parents=True, exist_ok=True)
        return hooks

    def _validate_hook(self, name: str) -> str:
        if not isinstance(name, str) or not name.strip():
            raise ValueError("hook name is required")
        value = name.strip()
        if not self._HOOK_NAME_OK.match(value) or value.startswith(("-", ".")) or value.endswith(".sample"):
            raise ValueError("invalid hook name")
        return value

    def hooks_list(self) -> list[dict[str, Any]]:
        """Every hook slot: active script, disabled file, or stock sample."""
        hooks = self._hooks_dir()
        names = {p.name[:-7] for p in hooks.iterdir() if p.is_file() and p.name.endswith(".sample")}
        names |= {p.name[:-9] for p in hooks.iterdir() if p.is_file() and p.name.endswith(".disabled")}
        names |= {p.name for p in hooks.iterdir() if p.is_file() and not p.name.endswith((".sample", ".disabled"))}
        rows = []
        for name in sorted(names):
            if not self._HOOK_NAME_OK.match(name) or name.startswith("."):
                continue
            active, disabled = hooks / name, hooks / f"{name}.disabled"
            rows.append({"name": name,
                         "state": "active" if active.is_file() else ("disabled" if disabled.is_file() else "sample-only"),
                         "has_sample": (hooks / f"{name}.sample").is_file()})
        return rows

    def hook_show(self, name: str) -> dict[str, Any]:
        """Return a hook's content for reading. Never executes it."""
        value = self._validate_hook(name)
        hooks = self._hooks_dir()
        for candidate in (hooks / value, hooks / f"{value}.disabled", hooks / f"{value}.sample"):
            if candidate.is_file():
                text = candidate.read_text(encoding="utf-8", errors="replace")
                if len(text) > 200_000:
                    raise ValueError("hook file is too large to display")
                return {"name": value, "source": candidate.name, "content": text}
        raise ValueError(f"no such hook: {value}")

    def hook_save(self, name: str, content: str) -> None:
        """Replace a hook's text. Editing never arms it: a saved hook lands
        disabled and must be enabled as a separate deliberate step."""
        value = self._validate_hook(name)
        if not isinstance(content, str):
            raise ValueError("content must be a string")
        if len(content) > 200_000:
            raise ValueError("hook content is too large")
        hooks = self._hooks_dir()
        target = hooks / f"{value}.disabled"
        target.write_text(content.replace("\r\n", "\n"), encoding="utf-8")
        (hooks / value).unlink(missing_ok=True)

    def hook_enable(self, name: str) -> str:
        """Arm a hook: make the executable file git will run.

        Prefers the disabled file (your edits), then the stock sample. There
        is deliberately no silent path that arms something you have not seen:
        with neither present there is nothing to enable.
        """
        value = self._validate_hook(name)
        hooks = self._hooks_dir()
        active = hooks / value
        if active.is_file():
            return "already active"
        for source in (hooks / f"{value}.disabled", hooks / f"{value}.sample"):
            if source.is_file():
                active.write_bytes(source.read_bytes())
                source.unlink()
                return f"enabled from {source.name}"
        raise ValueError(f"nothing to enable for {value}: no disabled file and no sample")

    def hook_disable(self, name: str) -> str:
        """Disarm a hook by renaming it aside. Content is preserved, so
        re-enabling restores exactly what was there."""
        value = self._validate_hook(name)
        hooks = self._hooks_dir()
        active = hooks / value
        if not active.is_file():
            return "already inactive"
        active.rename(hooks / f"{value}.disabled")
        return "disabled (content preserved)"

    # -- replace objects ------------------------------------------------
    # `git replace` swaps what git *shows* for a commit without rewriting any
    # history: cheap, local, reversible with one delete. Grafts
    # (.git/info/grafts) are its obsolete predecessor and are read-only here
    # apart from a validated rewrite.

    def _resolve_object(self, value: str, *, what: str) -> str:
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{what} is required")
        ref = value.strip()
        if ref.startswith("-") or not _REV_OK.match(ref):
            raise ValueError(f"invalid {what}")
        out = self._git("rev-parse", "--verify", ref, check=False)
        if out.returncode != 0:
            raise ValueError(f"unknown {what}: {ref}")
        return out.stdout.strip()

    def replace_list(self) -> list[dict[str, str]]:
        """Every replacement: which object git shows instead of which commit."""
        out = self._git("show-ref", check=False).stdout
        rows = []
        for line in out.splitlines():
            sha, _, ref = line.partition(" ")
            if ref.startswith("refs/replace/") and sha.strip():
                rows.append({"original": ref[len("refs/replace/"):], "replacement": sha.strip()})
        return rows

    def replace_create(self, original: str, replacement: str, *, confirmation: str | None = None) -> None:
        """Show `replacement` wherever `original` appears. Changes what every
        git command displays, so it needs the explicit confirmation text."""
        orig = self._resolve_object(original, what="original commit")
        repl = self._resolve_object(replacement, what="replacement object")
        if confirmation != f"replace:{orig[:8]}":
            raise ValueError(f"confirmation must equal replace:{orig[:8]}")
        self._git("replace", orig, repl)

    def replace_delete(self, original: str, *, confirmation: str | None = None) -> None:
        orig = self._resolve_object(original, what="original commit")
        if confirmation != f"unreplace:{orig[:8]}":
            raise ValueError(f"confirmation must equal unreplace:{orig[:8]}")
        self._git("replace", "-d", orig)

    def grafts_show(self) -> dict[str, Any]:
        """Read the legacy grafts file. Missing means none, not an error."""
        git_dir_raw = self._git("rev-parse", "--git-dir").stdout.strip()
        git_dir = (self.repo / git_dir_raw).resolve() if not Path(git_dir_raw).is_absolute() else Path(git_dir_raw).resolve()
        grafts = git_dir / "info" / "grafts"
        if not grafts.is_file():
            return {"exists": False, "lines": []}
        lines = [l for l in grafts.read_text(encoding="utf-8", errors="replace").splitlines() if l.strip()]
        return {"exists": True, "lines": lines}

    def grafts_save(self, lines: list[str], *, confirmation: str | None = None) -> None:
        """Rewrite the grafts file. Each line is a commit plus its replacement
        parents (hex SHAs). Grafts are obsolete — `replace` supersedes them —
        but old repositories still carry the file, and editing it by hand in a
        terminal is exactly the fiddly job this panel exists to absorb."""
        if not isinstance(lines, list) or not all(isinstance(x, str) for x in lines):
            raise ValueError("lines must be an array of strings")
        if confirmation != "rewrite-grafts":
            raise ValueError('confirmation must equal "rewrite-grafts"')
        cleaned: list[str] = []
        for raw in lines:
            parts = raw.strip().split()
            if not parts:
                continue
            if len(parts) > 9 or any(not re.fullmatch(r"[0-9a-fA-F]{4,64}", p) for p in parts):
                raise ValueError(f"invalid graft line: {raw.strip()[:60]}")
            cleaned.append(" ".join(parts))
        git_dir_raw = self._git("rev-parse", "--git-dir").stdout.strip()
        git_dir = (self.repo / git_dir_raw).resolve() if not Path(git_dir_raw).is_absolute() else Path(git_dir_raw).resolve()
        (git_dir / "info").mkdir(parents=True, exist_ok=True)
        (git_dir / "info" / "grafts").write_text("\n".join(cleaned) + "\n" if cleaned else "", encoding="utf-8")

    # -- history rewriting ----------------------------------------------
    # Deliberately narrow. `git filter-branch` is excluded on purpose: git
    # itself prints a warning telling you not to use it, and a GUI for people
    # avoiding the terminal is the wrong place to offer the tool its own
    # authors disavow. `git-filter-repo` is the supported replacement; if it
    # is not installed the operations report that with the install command
    # instead of failing obscurely.

    def filter_repo_available(self) -> dict[str, Any]:
        """Whether history rewriting is possible on this machine."""
        exe = shutil.which("git-filter-repo")
        if not exe:
            return {"available": False,
                    "detail": "git-filter-repo is not installed. Install it with "
                              "`pip install git-filter-repo`, then reopen this panel."}
        out = self.runner.run(self.repo, [exe, "--version"], check=False, timeout=30.0)
        return {"available": out.returncode == 0,
                "detail": (out.stdout or out.stderr or "").strip()[:120] or exe}

    def _require_filter_repo(self) -> str:
        exe = shutil.which("git-filter-repo")
        if not exe:
            raise ValueError("git-filter-repo is not installed (`pip install git-filter-repo`)")
        return exe

    def filter_repo_strip_paths(self, paths: list[str], *, confirmation: str | None = None) -> str:
        """Delete files from every commit. This rewrites all history after the
        first affected commit: every sha changes, and the result must be
        force-pushed. The confirmation names the file count so it cannot be
        clicked through blindly."""
        if not isinstance(paths, list) or not paths or not all(isinstance(x, str) for x in paths):
            raise ValueError("paths must be a non-empty array of strings")
        rels = [self._relative(p) for p in paths]
        if confirmation != f"strip-{len(rels)}-paths-from-history":
            raise ValueError(f"confirmation must equal strip-{len(rels)}-paths-from-history")
        exe = self._require_filter_repo()
        args = [exe]
        for rel in rels:
            args += ["--path", rel]
        args += ["--invert-paths", "--force"]
        # A history rewrite must own the repo lock like any other mutation;
        # runner.run is called directly only because the executable is not git.
        with self._lock:
            return self.runner.run(self.repo, args, timeout=NETWORK_TIMEOUT).stdout.strip()

    def filter_repo_strip_blobs(self, size: str, *, confirmation: str | None = None) -> str:
        """Drop every blob bigger than `size` (e.g. 10M) from all history."""
        if not isinstance(size, str) or not re.fullmatch(r"[1-9][0-9]*[KMG]?", size.strip()):
            raise ValueError('size must look like 10M, 512K or 1073741824 (a number with optional K/M/G)')
        clean = size.strip()
        if confirmation != f"strip-blobs-bigger-than-{clean}":
            raise ValueError(f"confirmation must equal strip-blobs-bigger-than-{clean}")
        exe = self._require_filter_repo()
        with self._lock:
            return self.runner.run(
                self.repo, [exe, "--strip-blobs-bigger-than", clean, "--force"],
                timeout=NETWORK_TIMEOUT).stdout.strip()
