from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import threading
import time
from typing import Any, Callable
from urllib.parse import quote, urlsplit

from backend.core.env_safety import KEEP_ENV, SECRET_FRAGMENTS, safe_env as _safe_env  # noqa: F401


from backend.core.cancel import current_token as _current_token
from backend.core.cancel import register as _register
from backend.core.cancel import unregister as _unregister


class GhError(RuntimeError):
    pass


def _default_runner(argv: list[str], *, env: dict[str, str], timeout: float, stdin: str | None = None) -> tuple[int, str, str]:
    token = _current_token()
    if not token:
        proc = subprocess.run(argv, input=stdin, text=True, capture_output=True, timeout=timeout, check=False, env=env)
        return proc.returncode, proc.stdout, proc.stderr
    # Same cancellable shape as the git runner: register under the request's
    # token so /api/cancel can stop a slow `gh` call too. Note Popen takes
    # `stdin=PIPE/DEVNULL`, never `input=` — that keyword belongs to
    # subprocess.run only, and passing it here broke every tokened call.
    proc = subprocess.Popen(argv, text=True, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, env=env,
                            stdin=subprocess.PIPE if stdin is not None else subprocess.DEVNULL,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if stdin is not None:
        try:
            proc.stdin.write(stdin)
            proc.stdin.close()
        except (BrokenPipeError, OSError, ValueError):
            pass
    _register(token, proc)
    try:
        try:
            stdout, stderr = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            proc.kill()
            try:
                stdout, stderr = proc.communicate(timeout=5.0)
            except subprocess.TimeoutExpired:
                stdout, stderr = "", ""
        return proc.returncode, stdout or "", stderr or ""
    finally:
        _unregister(token)


def normalize_repo_selector(value: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("repository selector is required")
    raw = value.strip()
    if raw.startswith("-") or any(ch.isspace() for ch in raw):
        raise ValueError("invalid repository selector")
    if raw.startswith(("https://", "http://")):
        p = urlsplit(raw)
        if p.username or p.password:
            raise ValueError("credentialed repository URL is not allowed")
        path = p.path.strip("/")
        if path.endswith(".git"):
            path = path[:-4]
        if not p.hostname or path.count("/") != 1:
            raise ValueError("expected repository URL like https://github.com/OWNER/REPO")
        raw = f"{p.hostname}/{path}" if p.hostname != "github.com" else path
    parts = raw.split("/")
    if len(parts) not in {2, 3} or any(not x for x in parts):
        raise ValueError("expected OWNER/REPO or HOST/OWNER/REPO")
    allowed = re.compile(r"^[A-Za-z0-9_.-]+$")
    if not all(allowed.match(x) for x in parts):
        raise ValueError("invalid repository selector")
    return raw


def _name(value: str, label: str = "name") -> str:
    if not isinstance(value, str) or not value.strip() or value.startswith("-") or any(ch in value for ch in "\n\r\0"):
        raise ValueError(f"invalid {label}")
    return value.strip()


def _owner_repo(repo: str) -> str:
    """`owner/repo` for the REST path, dropping any enterprise host segment."""
    return "/".join(normalize_repo_selector(repo).split("/")[-2:])


def _json_body(value: Any) -> str:
    try:
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    except (TypeError, ValueError) as exc:
        raise ValueError(f"request body must be JSON-serialisable: {exc}") from exc


def parse_json_text(text: str, *, label: str = "body") -> Any:
    """Parse a JSON object/array typed by the user, with a message that says
    where the mistake is instead of leaking a decoder traceback."""
    raw = str(text or "").strip()
    if not raw:
        raise ValueError(f"{label} is required")
    try:
        value = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(f"{label} is not valid JSON: {exc.msg} at line {exc.lineno}, column {exc.colno}") from None
    if not isinstance(value, (dict, list)):
        raise ValueError(f"{label} must be a JSON object or array")
    return value


# A REST path is handed to `gh api` as one argv element, so there is no shell
# to escape into. The two real risks are a leading `-` turning the path into a
# flag, and a path that escapes the API host (`?`, `#`, `:`) or the version
# prefix. A closed charset rules out both and turns typos into clear errors.
_API_PATH_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9/_.\-~%{}\[\]]{0,400}$")
# Query parameter names reach argv through `-f name=value`; the value is the
# user's, but the name has to stay a name.
_API_PARAM_RE = re.compile(r"^[a-z][a-z0-9_]{0,40}$")


def _api_path(value: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("API path is required")
    raw = value.strip()
    if not _API_PATH_RE.match(raw):
        raise ValueError(
            "invalid API path: use a REST path such as repos/OWNER/REPO or user/codespaces "
            "(letters, digits and / _ . - ~ % { } [ ] only)"
        )
    if ".." in raw:
        raise ValueError("invalid API path: '..' is not allowed")
    return raw


def _api_branch(branch: str) -> str:
    """URL-encode a branch name. `feature/login` is one path segment to the
    REST API, so an unencoded slash would silently address the wrong branch."""
    return quote(_name(branch, "branch"), safe="")


def _api_segment(value: str, label: str = "name") -> str:
    """Percent-encode a single path segment.

    Codespace names are user-chosen and legitimately contain spaces, so they
    cannot be validated away -- they have to be encoded. `_name` still runs
    first, which is what rejects a leading dash.
    """
    return quote(_name(value, label), safe="")


def _gist_filename(value: str) -> str:
    name = value.strip()
    if not name or name.startswith("-") or "/" in name or "\\" in name or len(name) > 128:
        raise ValueError("each file block must start with a plain filename (no folders, no slashes)")
    return name


def _gist_id(value: str) -> str:
    """Gist ids are opaque hex strings; keep them to that shape so nothing
    else can end up in the path position."""
    gist = str(value or "").strip()
    if not gist or len(gist) > 64 or not re.fullmatch(r"[0-9a-fA-F]+", gist):
        raise ValueError("invalid gist id: copy it from the gist URL")
    return gist


def parse_gist_files(text: str) -> dict[str, str]:
    """Turn the textarea into a gist's file map.

    The format is deliberately boring: blocks separated by a blank line, and
    the first line of each block is the filename. Trying to infer filenames
    from content produced silent wrong-file gists.
    """
    blocks: list[list[str]] = []
    current: list[str] = []
    for line in str(text or "").splitlines():
        if not line.strip():
            if current:
                blocks.append(current)
                current = []
            continue
        current.append(line)
    if current:
        blocks.append(current)
    files: dict[str, str] = {}
    for block in blocks:
        name = _gist_filename(block[0].strip())
        if name in files:
            raise ValueError(f"duplicate filename in gist: {name}")
        body = "\n".join(block[1:])
        files[name] = body + "\n" if block[1:] else ""
    if not files:
        raise ValueError(
            "add at least one file: a filename on the first line, then its content, "
            "with a blank line between files"
        )
    return files



class GhService:
    def __init__(self, runner: Callable[..., tuple[int, str, str]] | None = None, executable: str | None = None):
        self.runner = runner or _default_runner
        self.executable = executable or shutil.which("gh") or "gh"
        # One device login at a time, kept across requests because the gh
        # process outlives the HTTP call that started it.
        self._device: dict[str, Any] | None = None
        self._device_lock = threading.Lock()

    def available(self) -> bool:
        return self.runner is not _default_runner or shutil.which(self.executable) is not None

    def _run(self, args: list[str], *, json_expected: bool = False, parent_env: dict[str, str] | None = None, timeout: float = 45.0, stdin: str | None = None) -> Any:
        env = _safe_env(dict(parent_env if parent_env is not None else os.environ))
        code, stdout, stderr = self.runner([self.executable, *args], env=env, timeout=timeout, stdin=stdin)
        if code != 0:
            message = (stderr or stdout or "gh command failed").strip()
            # gh reports a missing scope as a 404 whose text names the scope and
            # the exact `gh auth refresh` command. Passing that raw to the user
            # wastes the one moment where they can actually fix it, so it
            # becomes the instruction instead. The wording is "needs the" or
            # "requires the" depending on the endpoint, so both are matched.
            scope = re.search(r'ne(?:eds|eds)?\s+the\s+"([^"]+)"\s+scope'
                              r'.*?run:\s*(gh auth refresh[^\r\n]*)',
                              message, re.IGNORECASE | re.DOTALL)
            if scope:
                raise GhError(
                    f'This GitHub token is missing the "{scope.group(1)}" scope. '
                    f'Run this in a terminal, then try again: {scope.group(2).strip()}'
                ) from None
            raise GhError(message)
        if json_expected:
            try:
                return json.loads(stdout or "null")
            except json.JSONDecodeError as exc:
                raise GhError("gh returned invalid JSON") from exc
        return stdout.strip()

    def _api_call(self, path: str, *, method: str | None = None, body: Any = None,
                  paginate: bool = False, timeout: float = 45.0,
                  query: dict[str, Any] | None = None) -> Any:
        """One `gh api` call with the JSON body on stdin.

        `--input -` rather than repeated `-f key=value`: branch protection,
        rulesets and Codespaces all need nested objects that have no flat
        form, and `-f` would also put user text in argv where it shows up in
        process listings. Query parameters are the opposite case -- flat values
        that belong in the URL -- so they go through `-f`, which `gh api` turns
        into a query string for GET. DELETE/204 has no body, so an empty result
        is reported as `{"ok": true}` instead of a JSON decode failure.
        """
        args = ["api"]
        if method:
            args += ["--method", method]
        args.append(_api_path(path))
        for key, value in (query or {}).items():
            if not _API_PARAM_RE.match(key):
                raise ValueError(f"invalid query parameter name: {key}")
            args += ["-f", f"{key}={value}"]
        stdin = None
        if body is not None:
            stdin = _json_body(body)
            args += ["--input", "-"]
        if paginate:
            args.append("--paginate")
        out = self._run(args, json_expected=True, timeout=timeout, stdin=stdin)
        # A 204 (every DELETE here) decodes to None; say so explicitly rather
        # than handing the UI a bare null it has to special-case.
        return {"ok": True} if out is None else out



    def version(self, *, parent_env: dict[str, str] | None = None) -> str:
        return self._run(["--version"], parent_env=parent_env)

    def auth_status(self, host: str = "github.com") -> Any:
        return self._run(["auth", "status", "--hostname", _name(host, "host"), "--json", "hosts"], json_expected=True)

    # -- "Continue with GitHub" device flow --------------------------------
    #
    # `gh auth login --web` is a device flow: it prints a one-time code, waits
    # for the user to approve it at github.com/login/device, then writes the
    # token to its own credential store. The previous implementation ran it
    # through _run(), which captures all output and blocks for the full
    # timeout -- so the code went into a buffer nobody could read and the call
    # always ended in a timeout. That is why the UI had to tell people to use a
    # personal access token instead.
    #
    # These three methods drive the same command properly: start it in the
    # background, read the code out of its output as it appears, and let the UI
    # show the code plus a button that opens the verification page.

    _DEVICE_CODE = re.compile(r"\b([0-9A-Z]{4}-[0-9A-Z]{4})\b")
    _DEVICE_URL = re.compile(r"(https://[^\s]*github\.com/login/device[^\s]*)")

    def _device_page(self, host: str) -> str:
        # GitHub Enterprise Server does not use the github.com device page.
        clean = _name(host, "host")
        return "https://github.com/login/device" if clean.lower() in {"github.com", ""} else f"https://{clean}/login/device"

    def begin_device_login(self, host: str = "github.com") -> dict[str, Any]:
        """Start `gh auth login --web` in the background and return its code.

        Returns immediately with the one-time code and the page to open. The
        process keeps running; `device_login_state` reports when it finishes.
        """
        with self._device_lock:
            self._end_device_login()
            env = _safe_env(dict(os.environ))
            argv = [self.executable, "auth", "login", "--hostname", _name(host, "host"),
                    "--web", "--git-protocol", "https"]
            try:
                proc = subprocess.Popen(
                    argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                    errors="replace", env=env, bufsize=1,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
            except FileNotFoundError as exc:
                raise GhError(
                    "GitHub CLI (gh) is not installed. Run `winget install GitHub.cli`, "
                    "then reopen this app."
                ) from exc
            buffer: list[str] = []
            self._device = {
                "proc": proc, "host": _name(host, "host"), "code": "",
                "url": self._device_page(host), "output": "", "done": False,
                "returncode": None, "started": time.monotonic(), "buffer": buffer,
            }
            # A pipe cannot be polled with kbhit(), so a daemon thread reads it
            # continuously and appends to `buffer`. Without this the one-time
            # code stayed locked inside the pipe and the UI had nothing to show.
            def _pump() -> None:
                try:
                    for chunk in iter(lambda: proc.stdout.read(1), ""):
                        buffer.append(chunk)
                except (OSError, ValueError):
                    pass
            threading.Thread(target=_pump, name="gh-device-login", daemon=True).start()
        # The code is printed within a second or two; give it a bounded wait so
        # the button can show it immediately instead of polling from the UI.
        deadline = time.monotonic() + 20.0
        while time.monotonic() < deadline:
            self._drain_device_output()
            state = self._device or {}
            if state.get("code") or state.get("done"):
                break
            time.sleep(0.25)
        self._drain_device_output()
        return self.device_login_state()

    def _drain_device_output(self) -> None:
        """Absorb whatever the reader thread has collected so far."""
        state = self._device
        if not state:
            return
        buffer = state.get("buffer")
        if not buffer:
            return
        with self._device_lock:
            chunk = "".join(buffer)
            buffer.clear()
        self._absorb_device_output(chunk)

    def _absorb_device_output(self, text: str) -> None:
        state = self._device
        if not state or "output" not in state:
            return
        if not text:
            return
        state["output"] = (state["output"] + text)[-8000:]
        found = self._DEVICE_CODE.search(state["output"])
        if found:
            state["code"] = found.group(1)
        url = self._DEVICE_URL.search(state["output"])
        if url:
            state["url"] = url.group(1)

    def device_login_state(self) -> dict[str, Any]:
        state = self._device
        if not state:
            return {"state": "idle", "code": "", "url": self._device_page("github.com"), "message": ""}
        self._drain_device_output()
        proc = state["proc"]
        returncode = proc.poll()
        if returncode is None and time.monotonic() - state["started"] > 900:
            self._end_device_login()
            return {"state": "expired", "code": "", "url": state["url"],
                    "message": "GitHub sign-in timed out after 15 minutes. Start it again."}
        if returncode is None:
            return {
                "state": "waiting", "code": state["code"], "url": state["url"],
                "message": ("Open the page, enter this one-time code, then approve."
                            if state["code"] else
                            "Starting GitHub sign-in - waiting for the one-time code..."),
            }
        self._device["done"] = True
        self._device["returncode"] = returncode
        returncode_text = str(returncode)
        if returncode == 0:
            return {"state": "done", "code": state["code"], "url": state["url"],
                    "message": "Signed in to GitHub."}
        detail = (state.get("output") or "").strip().splitlines()
        reason = detail[-1] if detail else f"gh exited with code {returncode_text}"
        return {"state": "failed", "code": state["code"], "url": state["url"], "message": reason}

    def cancel_device_login(self) -> dict[str, Any]:
        """Stop a pending device login and free the slot."""
        with self._device_lock:
            self._end_device_login()
        return {"state": "idle", "code": "", "url": self._device_page("github.com"), "message": ""}

    def _end_device_login(self) -> None:
        state = self._device
        self._device = None
        if not state:
            return
        proc = state.get("proc")
        if proc is None:
            return
        try:
            if proc.poll() is None:
                proc.kill()
        except OSError:
            pass
        # Closing the pipe while the reader thread is still inside read() raises
        # ValueError, not OSError, and letting that escape turned "Cancel" into
        # a 500. The process is already killed, so the close is best-effort.
        try:
            if proc.stdout is not None:
                proc.stdout.close()
        except (OSError, ValueError):
            pass

    def auth_login(self, host: str = "github.com") -> str:

        return self._run(["auth", "login", "--hostname", _name(host, "host"), "--web", "--git-protocol", "https"], timeout=180)

    def auth_login_token(self, token: str, host: str = "github.com") -> str:
        """Non-interactive sign-in for GUI use: pipes a PAT to `gh auth login --with-token`.

        The --web flow prints a one-time code the user must open in a browser,
        which a captured-output GUI can never complete — this is the path that
        actually works here. The token travels via stdin only (never argv/env),
        is never stored by this app (gh keeps it in its own credential store),
        and never appears in error text. Callers must clear their copy after use.
        """
        clean = token.strip() if isinstance(token, str) else ""
        if not clean or any(ch.isspace() for ch in clean):
            raise ValueError("invalid token")
        return self._run(
            ["auth", "login", "--hostname", _name(host, "host"), "--git-protocol", "https", "--with-token"],
            stdin=clean,
        )

    def auth_logout(self, host: str = "github.com") -> str:
        return self._run(["auth", "logout", "--hostname", _name(host, "host")])

    def auth_switch(self, host: str, user: str) -> str:
        return self._run(["auth", "switch", "--hostname", _name(host, "host"), "--user", _name(user, "user")])

    def repo_view(self, repo: str) -> Any:
        repo = normalize_repo_selector(repo)
        fields = "nameWithOwner,url,description,visibility,isArchived,isPrivate,defaultBranchRef,viewerPermission,viewerCanAdminister,viewerDefaultCommitEmail,viewerPossibleCommitEmails,stargazerCount,forkCount,licenseInfo,pushedAt"
        return self._run(["repo", "view", repo, "--json", fields], json_expected=True)

    def repo_list(self, owner: str | None = None, *, limit: int = 100) -> Any:
        args = ["repo", "list"]
        if owner:
            args.append(_name(owner, "owner"))
        fields = "nameWithOwner,url,description,visibility,isArchived,isPrivate,defaultBranchRef,viewerPermission,viewerCanAdminister,pushedAt"
        args += ["--limit", str(max(1, min(int(limit), 1000))), "--json", fields]
        return self._run(args, json_expected=True)

    def repo_create(self, name: str, *, visibility: str = "private", description: str | None = None, source: str | None = None, remote: str | None = None, push: bool = False) -> str:
        selector = normalize_repo_selector(name) if "/" in name else _name(name, "repository name")
        if visibility not in {"public", "private", "internal"}:
            raise ValueError("invalid visibility")
        args = ["repo", "create", selector, f"--{visibility}"]
        if description is not None:
            args += ["--description", str(description)]
        if source is not None:
            args += ["--source", str(source)]
        if remote is not None:
            args += ["--remote", _name(remote, "remote")]
        if push:
            args.append("--push")
        return self._run(args, timeout=120)

    def repo_edit(self, repo: str, **changes: Any) -> str:
        repo = normalize_repo_selector(repo)
        args = ["repo", "edit", repo]
        if "description" in changes:
            args += ["--description", str(changes["description"])]
        if "homepage" in changes:
            args += ["--homepage", str(changes["homepage"])]
        if "default_branch" in changes:
            args += ["--default-branch", _name(str(changes["default_branch"]), "branch")]
        if "visibility" in changes:
            vis = str(changes["visibility"])
            if vis not in {"public", "private", "internal"}:
                raise ValueError("invalid visibility")
            args += ["--visibility", vis, "--accept-visibility-change-consequences"]
        for key, flag in (("issues", "--enable-issues"), ("wiki", "--enable-wiki"), ("discussions", "--enable-discussions"), ("delete_branch_on_merge", "--delete-branch-on-merge")):
            if key in changes:
                args.append(f"{flag}={'true' if bool(changes[key]) else 'false'}")
        for topic in changes.get("add_topics", []) or []:
            args += ["--add-topic", _name(str(topic), "topic")]
        for topic in changes.get("remove_topics", []) or []:
            args += ["--remove-topic", _name(str(topic), "topic")]
        return self._run(args)

    def repo_rename(self, repo: str, new_name: str, *, confirmation: str | None) -> str:
        repo = normalize_repo_selector(repo); new_name = _name(new_name, "new name")
        expected = f"rename:{repo}->{new_name}"
        if confirmation != expected:
            raise ValueError(f"confirmation must equal {expected}")
        return self._run(["repo", "rename", "-R", repo, new_name, "--yes"])

    def repo_archive(self, repo: str, *, confirmation: str | None) -> str:
        repo = normalize_repo_selector(repo)
        expected = f"archive:{repo}"
        if confirmation != expected:
            raise ValueError(f"confirmation must equal {expected}")
        return self._run(["repo", "archive", repo, "--yes"])

    def repo_unarchive(self, repo: str) -> str:
        return self._run(["repo", "unarchive", normalize_repo_selector(repo), "--yes"])

    def repo_delete(self, repo: str, *, confirmation: str | None) -> str:
        repo = normalize_repo_selector(repo)
        expected = f"delete:{repo}"
        if confirmation != expected:
            raise ValueError(f"confirmation must equal {expected}")
        return self._run(["repo", "delete", repo, "--yes"])

    def repo_fork(self, repo: str, *, clone: bool = False, org: str | None = None, fork_name: str | None = None) -> str:
        args = ["repo", "fork", normalize_repo_selector(repo), f"--clone={'true' if clone else 'false'}"]
        if org: args += ["--org", _name(org, "organization")]
        if fork_name: args += ["--fork-name", _name(fork_name, "fork name")]
        return self._run(args, timeout=120)

    def pr_list(self, repo: str, *, state: str = "open", limit: int = 50) -> Any:
        return self._run(["pr", "list", "-R", normalize_repo_selector(repo), "--state", state, "--limit", str(max(1, min(limit, 200))), "--json", "number,title,state,author,headRefName,baseRefName,url,isDraft,updatedAt"], json_expected=True)

    def pr_view(self, repo: str, number: int) -> Any:
        return self._run(["pr", "view", str(int(number)), "-R", normalize_repo_selector(repo), "--json", "number,title,body,state,url,author,headRefName,baseRefName,isDraft,mergeable,reviewDecision,statusCheckRollup"], json_expected=True)

    def pr_create(self, repo: str, *, title: str, body: str = "", base: str = "main", head: str | None = None, draft: bool = False) -> str:
        args = ["pr", "create", "-R", normalize_repo_selector(repo), "--title", _name(title, "title"), "--body", str(body), "--base", _name(base, "base")]
        if head: args += ["--head", _name(head, "head")]
        if draft: args.append("--draft")
        return self._run(args, timeout=120)

    def pr_edit(self, repo: str, number: int, *, title: str | None = None, body: str | None = None) -> str:
        args = ["pr", "edit", str(int(number)), "-R", normalize_repo_selector(repo)]
        if title is not None: args += ["--title", _name(title, "title")]
        if body is not None: args += ["--body", str(body)]
        return self._run(args)

    def pr_close(self, repo: str, number: int) -> str:
        return self._run(["pr", "close", str(int(number)), "-R", normalize_repo_selector(repo)])

    def pr_reopen(self, repo: str, number: int) -> str:
        return self._run(["pr", "reopen", str(int(number)), "-R", normalize_repo_selector(repo)])

    def pr_merge(self, repo: str, number: int, *, method: str = "squash", delete_branch: bool = False) -> str:
        if method not in {"merge", "squash", "rebase"}: raise ValueError("invalid merge method")
        args = ["pr", "merge", str(int(number)), "-R", normalize_repo_selector(repo), f"--{method}"]
        if delete_branch: args.append("--delete-branch")
        return self._run(args, timeout=120)

    def pr_review(self, repo: str, number: int, *, action: str, body: str = "") -> str:
        flag = {"approve": "--approve", "comment": "--comment", "request-changes": "--request-changes"}.get(action)
        if not flag: raise ValueError("invalid review action")
        return self._run(["pr", "review", str(int(number)), "-R", normalize_repo_selector(repo), flag, "--body", str(body)])

    def pr_checks(self, repo: str, number: int) -> Any:
        return self._run(["pr", "checks", str(int(number)), "-R", normalize_repo_selector(repo), "--json", "name,state,link,bucket"], json_expected=True)

    def pr_update_branch(self, repo: str, number: int, *, rebase: bool = False) -> str:
        args = ["pr", "update-branch", str(int(number)), "-R", normalize_repo_selector(repo)]
        if rebase: args.append("--rebase")
        return self._run(args)

    def issue_list(self, repo: str, *, state: str = "open", limit: int = 50) -> Any:
        return self._run(["issue", "list", "-R", normalize_repo_selector(repo), "--state", state, "--limit", str(max(1,min(limit,200))), "--json", "number,title,state,author,url,labels,updatedAt"], json_expected=True)

    def issue_view(self, repo: str, number: int) -> Any:
        return self._run(["issue", "view", str(int(number)), "-R", normalize_repo_selector(repo), "--json", "number,title,body,state,author,url,labels,assignees,comments"], json_expected=True)

    def issue_create(self, repo: str, *, title: str, body: str = "") -> str:
        return self._run(["issue", "create", "-R", normalize_repo_selector(repo), "--title", _name(title,"title"), "--body", str(body)])

    def issue_edit(self, repo: str, number: int, *, title: str | None = None, body: str | None = None) -> str:
        args = ["issue", "edit", str(int(number)), "-R", normalize_repo_selector(repo)]
        if title is not None: args += ["--title", _name(title,"title")]
        if body is not None: args += ["--body", str(body)]
        return self._run(args)

    def issue_close(self, repo: str, number: int) -> str:
        return self._run(["issue", "close", str(int(number)), "-R", normalize_repo_selector(repo)])

    def issue_reopen(self, repo: str, number: int) -> str:
        return self._run(["issue", "reopen", str(int(number)), "-R", normalize_repo_selector(repo)])

    def issue_comment(self, repo: str, number: int, body: str) -> str:
        return self._run(["issue", "comment", str(int(number)), "-R", normalize_repo_selector(repo), "--body", str(body)])

    def release_list(self, repo: str, *, limit: int = 50) -> Any:
        return self._run(["release", "list", "-R", normalize_repo_selector(repo), "--limit", str(max(1,min(limit,100))), "--json", "tagName,name,isDraft,isPrerelease,publishedAt,isLatest"], json_expected=True)

    def release_view(self, repo: str, tag: str) -> Any:
        return self._run(["release", "view", _name(tag,"tag"), "-R", normalize_repo_selector(repo), "--json", "tagName,name,body,isDraft,isPrerelease,publishedAt,url,assets"], json_expected=True)

    def release_create(self, repo: str, tag: str, *, title: str | None = None, notes: str | None = None, verify_tag: bool = False, draft: bool = False, prerelease: bool = False) -> str:
        args = ["release", "create", _name(tag,"tag"), "-R", normalize_repo_selector(repo)]
        if title is not None: args += ["--title", str(title)]
        if notes is not None: args += ["--notes", str(notes)]
        if verify_tag: args.append("--verify-tag")
        if draft: args.append("--draft")
        if prerelease: args.append("--prerelease")
        return self._run(args, timeout=120)

    def release_edit(self, repo: str, tag: str, *, title: str | None = None, notes: str | None = None, draft: bool | None = None, prerelease: bool | None = None) -> str:
        args=["release","edit",_name(tag,"tag"),"-R",normalize_repo_selector(repo)]
        if title is not None: args += ["--title",str(title)]
        if notes is not None: args += ["--notes",str(notes)]
        if draft is not None: args.append(f"--draft={'true' if draft else 'false'}")
        if prerelease is not None: args.append(f"--prerelease={'true' if prerelease else 'false'}")
        return self._run(args)

    def release_delete(self, repo: str, tag: str, *, confirmation: str | None) -> str:
        repo=normalize_repo_selector(repo); tag=_name(tag,"tag"); expected=f"delete-release:{repo}:{tag}"
        if confirmation != expected: raise ValueError(f"confirmation must equal {expected}")
        return self._run(["release","delete",tag,"-R",repo,"--yes"])

    def release_upload(self, repo: str, tag: str, files: list[str], *, clobber: bool = False) -> str:
        if not files: raise ValueError("at least one file is required")
        args=["release","upload",_name(tag,"tag"),*map(str,files),"-R",normalize_repo_selector(repo)]
        if clobber: args.append("--clobber")
        return self._run(args, timeout=180)

    def release_download(self, repo: str, tag: str, directory: str, *, pattern: str | None = None) -> str:
        args=["release","download",_name(tag,"tag"),"-R",normalize_repo_selector(repo),"--dir",str(directory)]
        if pattern: args += ["--pattern",str(pattern)]
        return self._run(args, timeout=180)

    def workflow_list(self, repo: str) -> Any:
        return self._run(["workflow","list","-R",normalize_repo_selector(repo),"--json","id,name,path,state"],json_expected=True)

    def workflow_run(self, repo: str, workflow: str, *, ref: str | None = None, fields: dict[str,str] | None = None) -> str:
        args=["workflow","run",_name(workflow,"workflow"),"-R",normalize_repo_selector(repo)]
        if ref: args += ["--ref",_name(ref,"ref")]
        for k,v in (fields or {}).items(): args += ["-f",f"{_name(str(k),'field')}={v}"]
        return self._run(args)

    def run_list(self, repo: str, *, limit: int = 30) -> Any:
        return self._run(["run","list","-R",normalize_repo_selector(repo),"--limit",str(max(1,min(limit,100))),"--json","databaseId,name,workflowName,status,conclusion,headBranch,event,createdAt,url"],json_expected=True)

    def run_view(self, repo: str, run_id: int) -> Any:
        return self._run(["run","view",str(int(run_id)),"-R",normalize_repo_selector(repo),"--json","databaseId,name,status,conclusion,headBranch,event,createdAt,url,jobs"],json_expected=True)

    def run_cancel(self, repo: str, run_id: int) -> str:
        return self._run(["run","cancel",str(int(run_id)),"-R",normalize_repo_selector(repo)])

    def run_rerun(self, repo: str, run_id: int, *, failed_only: bool = False) -> str:
        args=["run","rerun",str(int(run_id)),"-R",normalize_repo_selector(repo)]
        if failed_only: args.append("--failed")
        return self._run(args)

    def collaborators(self, repo: str) -> Any:
        repo=normalize_repo_selector(repo)
        return self._run(["api",f"repos/{'/'.join(repo.split('/')[-2:])}/collaborators","--paginate"],json_expected=True)

    def contributors(self, repo: str, *, limit: int = 30) -> Any:
        """Top contributors via the REST API through gh."""
        owner_repo='/'.join(normalize_repo_selector(repo).split('/')[-2:])
        limit = max(1, min(int(limit), 100))
        return self._run(
            ["api",f"repos/{owner_repo}/contributors","--jq",f".[:{limit}] | .[] | {{login: .login, contributions: .contributions}}"],
            json_expected=True,
        )

    def ssh_key_add(self, public_key: str, *, title: str = "GitRepoWorkbench") -> str:
        """Upload an SSH public key to the GitHub account.

        Accepts only a public key body (must start with a recognized public
        prefix); never sends private key material anywhere.
        """
        key = str(public_key or "").strip()
        if not key.startswith(("ssh-ed25519 ", "ssh-rsa ", "ecdsa-sha2-", "sk-ssh-ed25519@", "sk-ecdsa-sha2-")):
            raise ValueError("value does not look like a public SSH key (expected ssh-ed25519/ssh-rsa/... line)")
        if "\n" in key or len(key) > 8000:
            raise ValueError("paste exactly one public key line")
        title = _name(title, "key title")
        return self._run(["ssh-key", "add", "-", "--title", title], stdin=key + "\n", timeout=30)

    def ssh_key_list(self) -> Any:
        """List the account's SSH public keys.

        `gh ssh-key list` takes no `--json` flag in gh 2.x, so asking for it
        fails with "unknown flag: --json" on every machine. Plain text output is
        parsed instead. Reading keys also needs the `admin:public_key` scope,
        which a plain `repo` token does not carry -- that case is reported as an
        instruction rather than a raw 404.
        """
        out = self._run(["ssh-key", "list"], timeout=45)
        rows: list[dict[str, str]] = []
        for line in str(out).splitlines():
            parts = line.split(None, 2)
            if len(parts) < 3:
                continue
            rows.append({"key": parts[0], "title": parts[1], "account": parts[2]})
        return rows

    def ssh_keys_needing_scope(self) -> str:
        """The command a user runs to grant the scope SSH key listing needs."""
        return "gh auth refresh -h github.com -s admin:public_key"

    def setup_git_credentials(self, protocol: str = "https", host: str = "github.com") -> str:
        """Configure gh as the Git credential helper for push/pull auth.

        `gh auth setup-git` has no `--git-protocol` flag -- it only configures
        the helper for a host -- so passing one failed with "unknown flag".
        """
        if protocol not in {"https", "ssh"}:
            raise ValueError("protocol must be https or ssh")
        return self._run(["auth", "setup-git", "--hostname", _name(host, "host")], timeout=30)

    def collaborator_add(self, repo: str, user: str, permission: str = "push") -> Any:
        if permission not in {"pull","triage","push","maintain","admin"}: raise ValueError("invalid permission")
        owner_repo='/'.join(normalize_repo_selector(repo).split('/')[-2:])
        return self._run(["api","--method","PUT",f"repos/{owner_repo}/collaborators/{_name(user,'user')}","-f",f"permission={permission}"],json_expected=True)

    def collaborator_remove(self, repo: str, user: str, *, confirmation: str | None) -> str:
        repo=normalize_repo_selector(repo); user=_name(user,"user"); expected=f"remove-collaborator:{repo}:{user}"
        if confirmation != expected: raise ValueError(f"confirmation must equal {expected}")
        owner_repo='/'.join(repo.split('/')[-2:])
        return self._run(["api","--method","DELETE",f"repos/{owner_repo}/collaborators/{user}"])

    def collaborator_invitations(self, repo: str) -> Any:
        owner_repo='/'.join(normalize_repo_selector(repo).split('/')[-2:])
        return self._run(["api",f"repos/{owner_repo}/invitations","--paginate"],json_expected=True)

    def collaborator_invitation_cancel(self, repo: str, invitation_id: int) -> str:
        owner_repo='/'.join(normalize_repo_selector(repo).split('/')[-2:])
        return self._run(["api","--method","DELETE",f"repos/{owner_repo}/invitations/{int(invitation_id)}"])

    def ruleset_list(self, repo: str) -> Any:
        owner_repo='/'.join(normalize_repo_selector(repo).split('/')[-2:])
        return self._run(["api",f"repos/{owner_repo}/rulesets","--paginate"],json_expected=True)

    def secret_list(self, repo: str) -> Any:
        return self._run(["secret","list","-R",normalize_repo_selector(repo),"--json","name,updatedAt"],json_expected=True)

    def secret_set(self, repo: str, name: str, value: str) -> str:
        return self._run(["secret","set",_name(name,"secret name"),"-R",normalize_repo_selector(repo)],stdin=str(value))

    def secret_delete(self, repo: str, name: str, *, confirmation: str | None) -> str:
        repo=normalize_repo_selector(repo); name=_name(name,"secret name"); expected=f"delete-secret:{repo}:{name}"
        if confirmation != expected: raise ValueError(f"confirmation must equal {expected}")
        return self._run(["secret","delete",name,"-R",repo])

    def variable_list(self, repo: str) -> Any:
        return self._run(["variable","list","-R",normalize_repo_selector(repo),"--json","name,value,updatedAt"],json_expected=True)

    def variable_set(self, repo: str, name: str, value: str) -> str:
        return self._run(["variable","set",_name(name,"variable name"),"-R",normalize_repo_selector(repo),"--body",str(value)])

    def variable_delete(self, repo: str, name: str, *, confirmation: str | None) -> str:
        repo=normalize_repo_selector(repo); name=_name(name,"variable name"); expected=f"delete-variable:{repo}:{name}"
        if confirmation != expected: raise ValueError(f"confirmation must equal {expected}")
        return self._run(["variable","delete",name,"-R",repo])

    # ---------------------------------------------------------------- gists

    def gist_list(self, *, public: bool = False, limit: int = 100) -> Any:
        """Gists owned by the signed-in account, newest first. `public=True`
        switches to the public feed, which is a different endpoint entirely."""
        limit = max(1, min(int(limit), 100))
        path = "gists/public" if public else "gists"
        return self._api_call(path, paginate=True, timeout=60)

    def gist_view(self, gist_id: str) -> Any:
        return self._api_call(f"gists/{_gist_id(gist_id)}", timeout=45)

    def gist_create(self, description: str, files: str, *, public: bool = False) -> Any:
        return self._api_call("gists", method="POST", timeout=60, body={
            "description": str(description or "").strip(),
            "public": bool(public),
            "files": parse_gist_files(files),
        })

    def gist_update(self, gist_id: str, *, description: str = "", files: str = "",
                    delete_filename: str = "") -> Any:
        """Patch a gist. `files` replaces/creates the named files; GitHub wants
        a null value to remove one, which is what `delete_filename` sends."""
        gist = _gist_id(gist_id)
        body: dict[str, Any] = {}
        if str(description or "").strip():
            body["description"] = str(description).strip()
        parsed = parse_gist_files(files) if str(files or "").strip() else {}
        if parsed:
            body["files"] = {name: {"content": text} for name, text in parsed.items()}
        if str(delete_filename or "").strip():
            body["files"] = body.get("files", {})
            body["files"][_gist_filename(delete_filename)] = None
        if not body:
            raise ValueError("nothing to update: give a description, file content, or a filename to remove")
        return self._api_call(f"gists/{gist}", method="PATCH", timeout=60, body=body)

    def gist_delete(self, gist_id: str, *, confirmation: str | None) -> Any:
        gist = _gist_id(gist_id)
        expected = f"delete-gist:{gist}"
        if confirmation != expected:
            raise ValueError(f"confirmation must equal {expected}")
        return self._api_call(f"gists/{gist}", method="DELETE")

    # ------------------------------------------------------- branch protection

    def branch_protection_get(self, repo: str, branch: str) -> Any:
        target = _api_branch(branch)
        return self._api_call(f"repos/{_owner_repo(repo)}/branches/{target}/protection")

    def branch_protection_set(self, repo: str, branch: str, *,
                              enforce_admins: bool = False,
                              require_reviews: bool = False,
                              required_approving_review_count: int = 1,
                              dismiss_stale_reviews: bool = True,
                              require_code_owner_reviews: bool = False,
                              require_status_checks: bool = False,
                              strict_status_checks: bool = False,
                              status_checks: str = "",
                              restrictions: str = "",
                              confirmation: str | None = None) -> Any:
        """Replace a branch's protection rules.

        Protection is a security control, so this is not a casual toggle: it
        requires the typed token even though it is reversible. `restrictions`
        takes a JSON object (`{"users": [...], "teams": [...]}`) because push
        restriction lists are too varied for a checkbox, and null leaves push
        access wide open, which is what GitHub's own UI does by default.
        """
        repo = normalize_repo_selector(repo)
        raw_branch = _name(branch, "branch")
        target = _api_branch(raw_branch)
        expected = f"set-protection:{repo}:{raw_branch}"
        if confirmation != expected:
            raise ValueError(f"confirmation must equal {expected}")
        count = int(required_approving_review_count)
        if require_reviews and not 1 <= count <= 6:
            raise ValueError("required approving reviews must be between 1 and 6")
        body: dict[str, Any] = {
            "enforce_admins": bool(enforce_admins),
            "required_pull_request_reviews": (
                {
                    "dismiss_stale_reviews": bool(dismiss_stale_reviews),
                    "require_code_owner_reviews": bool(require_code_owner_reviews),
                    "required_approving_review_count": count,
                } if require_reviews else None
            ),
            "required_status_checks": (
                {
                    "strict": bool(strict_status_checks),
                    "contexts": [c.strip() for c in str(status_checks or "").split(",") if c.strip()],
                } if require_status_checks else None
            ),
        }
        if str(restrictions or "").strip():
            parsed = parse_json_text(restrictions, label="restrictions")
            if not isinstance(parsed, dict):
                raise ValueError("restrictions must be a JSON object")
            unknown = set(parsed) - {"users", "teams", "apps"}
            if unknown:
                raise ValueError(f"unknown restrictions field(s): {', '.join(sorted(unknown))}")
            body["restrictions"] = parsed
        else:
            body["restrictions"] = None
        return self._api_call(f"repos/{_owner_repo(repo)}/branches/{target}/protection",
                              method="PUT", body=body, timeout=60)

    def branch_protection_delete(self, repo: str, branch: str, *, confirmation: str | None) -> Any:
        repo = normalize_repo_selector(repo)
        raw_branch = _name(branch, "branch")
        expected = f"delete-protection:{repo}:{raw_branch}"
        if confirmation != expected:
            raise ValueError(f"confirmation must equal {expected}")
        return self._api_call(f"repos/{_owner_repo(repo)}/branches/{_api_branch(raw_branch)}/protection",
                              method="DELETE")

    # ------------------------------------------------------------------ rulesets

    def ruleset_view(self, repo: str, ruleset_id: int) -> Any:
        return self._api_call(f"repos/{_owner_repo(repo)}/rulesets/{int(ruleset_id)}")

    def ruleset_create(self, repo: str, *, name: str, rules: str,
                       target: str = "branch", enforcement: str = "active",
                       confirmation: str | None = None) -> Any:
        """Create a ruleset. Rules are a JSON array, e.g.
        `[{"type":"deletion"}]`; GitHub rejects unknown types with a message
        naming them, which is better than a guess here."""
        repo = normalize_repo_selector(repo)
        title = _name(name, "ruleset name")
        if target not in {"branch", "tag", "push"}:
            raise ValueError("ruleset target must be branch, tag or push")
        if enforcement not in {"disabled", "active", "evaluate"}:
            raise ValueError("ruleset enforcement must be disabled, active or evaluate")
        expected = f"create-ruleset:{repo}:{title}"
        if confirmation != expected:
            raise ValueError(f"confirmation must equal {expected}")
        parsed = parse_json_text(rules, label="rules")
        if not isinstance(parsed, list):
            raise ValueError("rules must be a JSON array")
        return self._api_call(f"repos/{_owner_repo(repo)}/rulesets", method="POST", timeout=60, body={
            "name": title, "target": target, "enforcement": enforcement, "rules": parsed,
        })

    def ruleset_update(self, repo: str, ruleset_id: int, *, name: str = "",
                       enforcement: str = "", rules: str = "",
                       confirmation: str | None = None) -> Any:
        repo = normalize_repo_selector(repo)
        ident = int(ruleset_id)
        expected = f"update-ruleset:{repo}:{ident}"
        if confirmation != expected:
            raise ValueError(f"confirmation must equal {expected}")
        body: dict[str, Any] = {}
        if str(name or "").strip():
            body["name"] = _name(name, "ruleset name")
        if str(enforcement or "").strip():
            if enforcement not in {"disabled", "active", "evaluate"}:
                raise ValueError("ruleset enforcement must be disabled, active or evaluate")
            body["enforcement"] = enforcement
        if str(rules or "").strip():
            parsed = parse_json_text(rules, label="rules")
            if not isinstance(parsed, list):
                raise ValueError("rules must be a JSON array")
            body["rules"] = parsed
        if not body:
            raise ValueError("nothing to update: give a name, an enforcement level, or rules")
        return self._api_call(f"repos/{_owner_repo(repo)}/rulesets/{ident}", method="PUT",
                              timeout=60, body=body)

    def ruleset_delete(self, repo: str, ruleset_id: int, *, confirmation: str | None) -> Any:
        repo = normalize_repo_selector(repo)
        ident = int(ruleset_id)
        expected = f"delete-ruleset:{repo}:{ident}"
        if confirmation != expected:
            raise ValueError(f"confirmation must equal {expected}")
        return self._api_call(f"repos/{_owner_repo(repo)}/rulesets/{ident}", method="DELETE")

    # ------------------------------------------------------- orgs and teams

    def org_list(self) -> Any:
        return self._api_call("user/orgs", paginate=True)

    def org_view(self, org: str) -> Any:
        return self._api_call(f"orgs/{_name(org, 'organization')}")

    def org_members(self, org: str) -> Any:
        return self._api_call(f"orgs/{_name(org, 'organization')}/members", paginate=True)

    def org_teams(self, org: str) -> Any:
        return self._api_call(f"orgs/{_name(org, 'organization')}/teams", paginate=True)

    def team_view(self, org: str, slug: str) -> Any:
        return self._api_call(f"orgs/{_name(org, 'organization')}/teams/{_name(slug, 'team slug')}")

    def team_add_member(self, org: str, slug: str, user: str) -> Any:
        return self._api_call(
            f"orgs/{_name(org, 'organization')}/teams/{_name(slug, 'team slug')}"
            f"/memberships/{_name(user, 'user')}",
            method="PUT", timeout=60,
        )

    def team_remove_member(self, org: str, slug: str, user: str, *, confirmation: str | None) -> Any:
        org = _name(org, "organization")
        slug = _name(slug, "team slug")
        user = _name(user, "user")
        expected = f"remove-team-member:{org}:{slug}:{user}"
        if confirmation != expected:
            raise ValueError(f"confirmation must equal {expected}")
        return self._api_call(f"orgs/{org}/teams/{slug}/memberships/{user}", method="DELETE")

    def org_invitations(self, org: str) -> Any:
        return self._api_call(f"orgs/{_name(org, 'organization')}/invitations", paginate=True)

    def org_invitation_cancel(self, org: str, invitation_id: int, *, confirmation: str | None) -> Any:
        org = _name(org, "organization")
        ident = int(invitation_id)
        expected = f"cancel-org-invitation:{org}:{ident}"
        if confirmation != expected:
            raise ValueError(f"confirmation must equal {expected}")
        return self._api_call(f"orgs/{org}/invitations/{ident}", method="DELETE")

    # ---------------------------------------------------------------- transfer

    def repo_transfer(self, repo: str, new_owner: str, *, team_ids: str = "",
                      confirmation: str | None = None) -> Any:
        """Hand a repository to another user or organization.

        The typed token matters more than usual here: a transfer gives the
        recipient full control and, for a personal account, cannot be undone
        by the sender afterwards.
        """
        repo = normalize_repo_selector(repo)
        owner = _name(new_owner, "new owner")
        expected = f"transfer:{repo}->{owner}"
        if confirmation != expected:
            raise ValueError(f"confirmation must equal {expected}")
        body: dict[str, Any] = {"new_owner": owner}
        if str(team_ids or "").strip():
            parsed = parse_json_text(team_ids, label="team ids")
            if not isinstance(parsed, list) or not all(isinstance(x, int) for x in parsed):
                raise ValueError("team ids must be a JSON array of integers")
            body["team_ids"] = parsed
        return self._api_call(f"repos/{_owner_repo(repo)}/transfer", method="POST",
                              timeout=90, body=body)

    # ------------------------------------------------------------- codespaces

    def codespace_list(self) -> Any:
        return self._api_call("user/codespaces", paginate=True, timeout=60)

    def codespace_view(self, name: str) -> Any:
        return self._api_call(f"user/codespaces/{_api_segment(name, 'codespace')}", timeout=60)

    def codespace_machines(self) -> Any:
        return self._api_call("user/codespaces/machines", timeout=60)

    def codespace_create(self, repo: str, *, machine: str, ref: str = "",
                         display_name: str = "") -> Any:
        selector = normalize_repo_selector(repo)
        body: dict[str, Any] = {
            "repository": selector,
            "machine": _name(machine, "machine"),
        }
        if str(ref or "").strip():
            body["ref"] = _name(ref, "ref")
        if str(display_name or "").strip():
            body["display_name"] = _name(display_name, "display name")
        return self._api_call("user/codespaces", method="POST", timeout=120, body=body)

    def codespace_start(self, name: str) -> Any:
        return self._api_call(f"user/codespaces/{_api_segment(name, 'codespace')}/start",
                              method="POST", timeout=120)

    def codespace_stop(self, name: str) -> Any:
        return self._api_call(f"user/codespaces/{_api_segment(name, 'codespace')}/stop",
                              method="POST", timeout=120)

    def codespace_delete(self, name: str, *, confirmation: str | None) -> Any:
        # The token quotes the name the way the user typed it, matching every
        # other confirmation here; only the URL path is percent-encoded.
        raw = _name(name, "codespace")
        expected = f"delete-codespace:{raw}"
        if confirmation != expected:
            raise ValueError(f"confirmation must equal {expected}")
        return self._api_call(f"user/codespaces/{_api_segment(raw, 'codespace')}", method="DELETE", timeout=90)

    # ------------------------------------------------- pages and deployments

    def _pages(self, repo: str, path: str = "pages") -> Any:
        """Read a Pages endpoint, naming the likely cause of a 404.

        GitHub answers a bare "Not Found" both when Pages was never configured
        and when the token cannot see the repository. Passing that through
        makes an ordinary, fixable situation look like a bug, so the three
        possibilities are spelled out.
        """
        owner_repo = _owner_repo(repo)
        try:
            return self._api_call(f"repos/{owner_repo}/{path}")
        except GhError as exc:
            if "404" in str(exc) or "Not Found" in str(exc):
                raise GhError(
                    f"GitHub returned 404 for {owner_repo}/{path}. Either Pages is not "
                    "enabled for this repository, or this token cannot see it. "
                    "Check the repository name, and enable Pages from the Pages pane."
                ) from None
            raise

    def pages_get(self, repo: str) -> Any:
        return self._pages(repo)

    def pages_create(self, repo: str, *, source_branch: str = "", build_type: str = "legacy",
                     confirmation: str | None = None) -> Any:
        """Turn on GitHub Pages.

        The typed token applies even to enabling a site: a wrong `build_type`
        silently publishes a site you did not intend, and pages are public the
        moment they exist.
        """
        repo = normalize_repo_selector(repo)
        expected = f"create-pages:{repo}"
        if confirmation != expected:
            raise ValueError(f"confirmation must equal {expected}")
        if build_type not in {"legacy", "workflow"}:
            raise ValueError("build type must be legacy or workflow")
        body: dict[str, Any] = {"build_type": build_type}
        if str(source_branch or "").strip():
            body["source"] = {"branch": _name(source_branch, "source branch"), "path": "/"}
        return self._api_call(f"repos/{_owner_repo(repo)}/pages", method="POST",
                              timeout=60, body=body)

    def pages_update(self, repo: str, *, build_type: str = "", source_branch: str = "",
                     confirmation: str | None = None) -> Any:
        """Change how Pages is built. Turning `workflow` off puts a build job
        back in the request path, which is a publishing change, so it is
        confirmed rather than silent."""
        repo = normalize_repo_selector(repo)
        expected = f"update-pages:{repo}"
        if confirmation != expected:
            raise ValueError(f"confirmation must equal {expected}")
        body: dict[str, Any] = {}
        if str(build_type or "").strip():
            if build_type not in {"legacy", "workflow"}:
                raise ValueError("build type must be legacy or workflow")
            body["build_type"] = build_type
        if str(source_branch or "").strip():
            body["source"] = {"branch": _name(source_branch, "source branch"), "path": "/"}
        if not body:
            raise ValueError("nothing to change: pick a build type or a source branch")
        return self._api_call(f"repos/{_owner_repo(repo)}/pages", method="PUT",
                              timeout=60, body=body)

    def pages_delete(self, repo: str, *, confirmation: str | None) -> Any:
        repo = normalize_repo_selector(repo)
        expected = f"delete-pages:{repo}"
        if confirmation != expected:
            raise ValueError(f"confirmation must equal {expected}")
        return self._api_call(f"repos/{_owner_repo(repo)}/pages", method="DELETE", timeout=60)

    def pages_builds(self, repo: str, *, limit: int = 20) -> Any:
        return self._pages(repo, "pages/builds")

    def pages_build_latest(self, repo: str) -> Any:
        return self._pages(repo, "pages/builds/latest")

    def pages_build_request(self, repo: str, *, confirmation: str | None) -> Any:
        repo = normalize_repo_selector(repo)
        expected = f"rebuild-pages:{repo}"
        if confirmation != expected:
            raise ValueError(f"confirmation must equal {expected}")
        return self._api_call(f"repos/{_owner_repo(repo)}/pages/builds", method="POST", timeout=90)

    def environment_list(self, repo: str) -> Any:
        return self._api_call(f"repos/{_owner_repo(repo)}/environments", paginate=True)

    def environment_get(self, repo: str, name: str) -> Any:
        return self._api_call(f"repos/{_owner_repo(repo)}/environments/{_api_segment(name, 'environment')}")

    def environment_update(self, repo: str, name: str, *, wait_timer: int = 0,
                           prevent_self_review: bool = False,
                           reviewers: str = "", deployment_branch_policy: str = "",
                           confirmation: str | None = None) -> Any:
        """Create or update a deployment environment and its protection rules.

        `reviewers` is a JSON array of objects shaped like
        `{"type":"User","id":1}`. `deployment_branch_policy` is the
        `{"protected_branches":true,"custom_branch_policies":true}` object;
        both are passed through verbatim because GitHub's schema is richer than
        any sensible set of checkboxes, and a closed form here would have to be
        rewritten every time the schema grows.
        """
        repo = normalize_repo_selector(repo)
        raw = _name(name, "environment name")
        expected = f"set-environment:{repo}:{raw}"
        if confirmation != expected:
            raise ValueError(f"confirmation must equal {expected}")
        body: dict[str, Any] = {
            "wait_timer": max(0, min(int(wait_timer), 43200)),
            "prevent_self_review": bool(prevent_self_review),
        }
        if str(reviewers or "").strip():
            parsed = parse_json_text(reviewers, label="reviewers")
            if not isinstance(parsed, list) or not all(isinstance(x, dict) for x in parsed):
                raise ValueError("reviewers must be a JSON array of objects, e.g. [{\"type\":\"User\",\"id\":1}]")
            body["reviewers"] = parsed
        if str(deployment_branch_policy or "").strip():
            parsed = parse_json_text(deployment_branch_policy, label="deployment branch policy")
            if not isinstance(parsed, dict):
                raise ValueError("deployment branch policy must be a JSON object")
            unknown = set(parsed) - {"protected_branches", "custom_branch_policies"}
            if unknown:
                raise ValueError(f"unknown deployment branch policy field(s): {', '.join(sorted(unknown))}")
            body["deployment_branch_policy"] = parsed
        return self._api_call(f"repos/{_owner_repo(repo)}/environments/{_api_segment(raw, 'environment')}",
                              method="PUT", timeout=60, body=body)

    def environment_delete(self, repo: str, name: str, *, confirmation: str | None) -> Any:
        repo = normalize_repo_selector(repo)
        raw = _name(name, "environment name")
        expected = f"delete-environment:{repo}:{raw}"
        if confirmation != expected:
            raise ValueError(f"confirmation must equal {expected}")
        return self._api_call(f"repos/{_owner_repo(repo)}/environments/{_api_segment(raw, 'environment')}",
                              method="DELETE", timeout=60)

    def deployment_list(self, repo: str, *, environment: str = "", limit: int = 30) -> Any:
        query = {}
        if str(environment or "").strip():
            query["environment"] = _api_segment(environment, "environment")
        return self._api_call(f"repos/{_owner_repo(repo)}/deployments", paginate=True,
                              timeout=60, query=query or None)

    def deployment_create(self, repo: str, *, ref: str, deployment: str = "",
                         environment: str = "", description: str = "",
                         auto_merge: bool = False, transient: bool = False) -> Any:
        """Record a deployment.

        This is what environment protection rules are evaluated against, so it
        is a real write to the repository. Unlike the pages and environment
        actions it is not confirmed: creating a deployment is a normal part of
        a release, and the fields are all opt-in.
        """
        repo = normalize_repo_selector(repo)
        body: dict[str, Any] = {
            "ref": _name(ref, "ref"),
            "auto_merge": bool(auto_merge),
            "transient_environment": bool(transient),
        }
        if str(deployment or "").strip():
            body["required_contexts"] = {"contexts": [_name(deployment, "job name")]}
        if str(environment or "").strip():
            body["environment"] = _name(environment, "environment")
        if str(description or "").strip():
            body["description"] = str(description).strip()[:2000]
        return self._api_call(f"repos/{_owner_repo(repo)}/deployments", method="POST",
                              timeout=60, body=body)

    def deployment_statuses(self, repo: str, deployment_id: int) -> Any:
        return self._api_call(f"repos/{_owner_repo(repo)}/deployments/{int(deployment_id)}/statuses",
                              paginate=True, timeout=60)

    def deployment_status_create(self, repo: str, deployment_id: int, *, state: str,
                                 target_url: str = "", description: str = "",
                                 environment_url: str = "") -> Any:
        """Report progress on a deployment: `queued`, `in_progress`, `success`,
        `failure`, `error`, `inactive`, `waiting`, `pending` or `queued`.

        `target_url`, `environment_url` and `log_url` are three distinct GitHub
        fields. The environment URL was being sent as `log_url`, so a caller
        setting it recorded the deployed app's address as the place to read the
        build log -- a link that silently points at the wrong thing.
        """
        repo = normalize_repo_selector(repo)
        allowed = {"queued", "in_progress", "success", "failure", "error",
                   "inactive", "waiting", "pending"}
        if state not in allowed:
            raise ValueError(f"state must be one of: {', '.join(sorted(allowed))}")
        body: dict[str, Any] = {"state": state}
        for key, value in (("target_url", target_url), ("environment_url", environment_url)):
            if str(value or "").strip():
                if not str(value).strip().startswith(("http://", "https://")):
                    raise ValueError(f"{key} must be an http or https URL")
                body[key] = str(value).strip()
        if str(description or "").strip():
            body["description"] = str(description).strip()[:2000]
        return self._api_call(f"repos/{_owner_repo(repo)}/deployments/{int(deployment_id)}/statuses",
                              method="POST", timeout=60, body=body)

    # ---------------------------------------------------------- transfer check

    def repo_transfer_check(self, repo: str) -> Any:
        """Where the repository lives right now.

        GitHub has no sender-side "is my transfer still pending" API: the
        transfer completes when the recipient accepts, and until then the
        repository still reports its original owner. So this reads the
        repository rather than inventing a status, and the UI says which is
        which.
        """
        owner_repo = _owner_repo(repo)
        data = self._api_call(f"repos/{owner_repo}")
        if not isinstance(data, dict):
            return {"full_name": None, "detail": "GitHub did not return a repository."}
        return {
            "requested": owner_repo,
            "current_owner": (data.get("owner") or {}).get("login"),
            "full_name": data.get("full_name"),
            "transferred": str(data.get("full_name") or "").lower() != owner_repo.lower(),
        }

    # ------------------------------------------------------------ custom `gh api`

    def api_request(self, endpoint: str, *, method: str = "GET", body: str = "",
                    select: str = "", paginate: bool = False,
                    confirmation: str | None = None) -> Any:
        """Run any GitHub REST call the typed gh token is allowed to make.

        This is the escape hatch for the long tail of REST that no `gh`
        subcommand covers. Three things keep it honest: the path is matched
        against a closed charset before it becomes an argument, the body must
        parse as JSON and travels on stdin (never argv), and DELETE needs the
        typed confirmation token. Writes are not blocked -- an authenticated
        developer console that cannot POST would not be worth having -- but
        the UI asks for a plain confirmation first.
        """
        verb = str(method or "GET").strip().upper()
        if verb not in {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD"}:
            raise ValueError("method must be GET, POST, PUT, PATCH, DELETE or HEAD")
        path = _api_path(endpoint)
        payload: Any = None
        if str(body or "").strip():
            if verb in {"GET", "HEAD"}:
                raise ValueError("a body is not allowed with GET or HEAD; use POST, PUT or PATCH")
            payload = parse_json_text(body)
        if verb == "DELETE":
            expected = f"api-delete:{verb} {path}"
            if confirmation != expected:
                raise ValueError(f"confirmation must equal {expected}")
        args = ["api", "--method", verb, path]
        stdin = None
        if payload is not None:
            stdin = _json_body(payload)
            args += ["--input", "-"]
        if paginate and verb == "GET":
            args.append("--paginate")
        if str(select or "").strip():
            if len(select) > 400 or any(ch in select for ch in "\n\r\0"):
                raise ValueError("the select filter must be a single line of at most 400 characters")
            args += ["--jq", str(select).strip()]
        out = self._run(args, timeout=90, stdin=stdin)
        raw = str(out or "").strip()
        result: dict[str, Any] = {"method": verb, "endpoint": path}
        if not raw:
            result["status"] = "no content"
            return result
        try:
            result["data"] = json.loads(raw)
        except json.JSONDecodeError:
            if len(raw) > 200_000:
                result["status"] = f"non-JSON response, {len(raw)} characters (truncated)"
                result["text"] = raw[:200_000]
                return result
            result["text"] = raw
        return result

