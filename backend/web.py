from __future__ import annotations

import inspect
import json
import mimetypes
import os
from pathlib import Path
import platform
import secrets
import shutil
import socket
import sys
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Lock
from typing import Any, Callable
from urllib.parse import parse_qs, urlsplit

from backend.core.projects import ProjectLibrary
from backend.core.cancel import cancel as _cancel_process
from backend.core.cancel import cancel_scope as _cancel_scope
from backend.core.runtime import bundle_dir, state_dir
from backend.dialogs import pick_folder
from backend.core.settings import SettingsStore
from backend.observability import setup_logging, redact
from backend.git.runner import GitError
from backend.git.service import GitService
from backend.github.gh import GhError, GhService
from backend.search.github import GitHubClient
from backend.search.pipeline import SearchEngine
from backend.search.providers.agent_reach import AgentReachBridge, install_agent_reach
from backend.search.providers.browsercode import BrowserCodeVerifier, _discover_executable, install_bcode
from backend.version import VERSION

MAX_BODY = 2 * 1024 * 1024

# One policy for every response this server sends. `script-src 'self'` means a
# file dropped into frontend/ cannot inject inline script that rides the
# origin, and `frame-ancestors 'none'` stops the window being framed.
#
# The one hash allows the anti-flash theme snippet in index.html, which has to
# run before first paint. A hash permits that exact file and nothing else, so
# it is strictly narrower than 'unsafe-inline'. Regenerate with:
#   python -c "import re,hashlib,base64,pathlib; h=pathlib.Path('frontend/index.html').read_text(encoding='utf-8'); b=re.search(r'<script>(.*?)</script>',h,re.S).group(1); print(base64.b64encode(hashlib.sha256(b.encode()).digest()).decode())"
_CSP = (
    "default-src 'self'; "
    "style-src 'self'; "
    "script-src 'self' 'sha256-fuEGMawDxBjF1lBtQh2vF8mGVcTPSkpu2t3eN1IL8Ho='; "
    "connect-src 'self'; img-src 'self' data:; object-src 'none'; "
    "base-uri 'none'; frame-ancestors 'none'"
)

GIT_ACTIONS = {
    "status", "stage", "stage_all", "unstage", "unstage_all", "diff", "commit", "set_identity",
    "branches", "branch_create", "switch", "branch_rename", "branch_delete", "compare", "merge", "merge_abort", "merge_continue", "rebase", "rebase_abort", "rebase_continue", "show_commit",
    "fetch", "pull", "push", "remotes", "remote_add", "remote_set_url", "remote_remove", "remote_prune",
    "remote_set_push_url", "remote_test", "set_default_remote",
    "stash_save", "stash_list", "stash_apply", "stash_pop", "stash_drop", "stash_diff", "stash_branch",
    "tags", "tag_create", "tag_delete", "tag_delete_remote", "log", "create_recovery_branch", "revert", "revert_abort", "revert_continue", "cherry_pick", "cherry_pick_abort", "cherry_pick_continue",
    "worktrees", "worktree_add", "worktree_remove", "trash_file", "list_trash", "restore_trash",
    "conflicts", "resolve_conflict", "conflict_detail", "resolve_conflict_content",
    "lfs_available", "lfs_status", "lfs_tracked_patterns", "lfs_track", "lfs_untrack",
    "create_file", "create_folder", "move_path", "reflog",
    "branch_delete_remote", "reset", "clean_preview", "clean_untracked", "discard_changes",
    "gitignore_get", "gitignore_append",
    # History shaping, blame, notes, bisect, repository health, worktree and
    # remote housekeeping, branch plumbing, and the LFS object commands. These
    # are the operations that otherwise force a terminal.
    "rebase_todo", "rebase_todo_apply", "blame",
    "notes_list", "notes_show", "notes_add", "notes_remove",
    "bisect_start", "bisect_state", "bisect_mark", "bisect_reset",
    # `restore_file`, `unstage_paths` and `switch_new` are deliberately absent:
    # each duplicates a control that already exists and is a superset --
    # discard_changes (which also trashes untracked files), `unstage` (which
    # handles the unborn-HEAD case), and the Create & switch button. Two ways
    # to do one job is how a GUI starts hiding the better option.
    "fsck", "count_objects", "gc", "prune",
    "cherry", "describe",
    "switch_detach", "switch_orphan",
    "fetch_all", "push_all", "push_tags",
    "worktree_prune", "worktree_lock",
    "remote_rename", "remote_show", "remote_set_head",
    "lfs_ls_files", "lfs_pull", "lfs_push", "lfs_prune",
    "submodule_status", "submodule_add", "submodule_update", "submodule_sync",
    "hooks_list", "hook_show", "hook_save", "hook_enable", "hook_disable",
    "replace_list", "replace_create", "replace_delete",
    "grafts_show", "grafts_save",
    "filter_repo_available", "filter_repo_strip_paths", "filter_repo_strip_blobs",
}

GITHUB_ACTIONS = {
    # `auth_login` is deliberately absent. It ran `gh auth login --web` through
    # the blocking capture-output runner, so the one-time code was swallowed and
    # the call could only ever end in a timeout -- there was no correct way to
    # finish it from a GUI. `begin_device_login` + `device_login_state` drive
    # the same command properly and are what the "Continue with GitHub" button
    # uses. The method stays on GhService for direct API callers.
    "version", "auth_status", "auth_login_token", "auth_logout", "auth_switch",
    "begin_device_login", "device_login_state", "cancel_device_login",
    "repo_view", "repo_list", "repo_create", "repo_edit", "repo_rename", "repo_archive", "repo_unarchive", "repo_delete", "repo_fork",
    "pr_list", "pr_view", "pr_create", "pr_edit", "pr_close", "pr_reopen", "pr_merge", "pr_review", "pr_checks", "pr_update_branch",
    "issue_list", "issue_view", "issue_create", "issue_edit", "issue_close", "issue_reopen", "issue_comment",
    "release_list", "release_view", "release_create", "release_edit", "release_delete", "release_upload", "release_download",
    "workflow_list", "workflow_run", "run_list", "run_view", "run_cancel", "run_rerun",
    "collaborators", "collaborator_add", "collaborator_remove", "collaborator_invitations", "collaborator_invitation_cancel",
    "secret_list", "secret_set", "secret_delete", "variable_list", "variable_set", "variable_delete",
    "ruleset_list",
    "contributors", "ssh_key_add", "ssh_key_list", "setup_git_credentials",
    # Gists, branch protection, ruleset editing, org/team administration,
    # repository transfer, Codespaces and the raw REST console.
    "gist_list", "gist_view", "gist_create", "gist_update", "gist_delete",
    "branch_protection_get", "branch_protection_set", "branch_protection_delete",
    "ruleset_view", "ruleset_create", "ruleset_update", "ruleset_delete",
    "org_list", "org_view", "org_members", "org_teams", "team_view",
    "team_add_member", "team_remove_member", "org_invitations", "org_invitation_cancel",
    "repo_transfer", "repo_transfer_check",
    "codespace_list", "codespace_view", "codespace_machines", "codespace_create",
    "codespace_start", "codespace_stop", "codespace_delete",
    # GitHub Pages, deployment environments and the deployment record itself.
    "pages_get", "pages_create", "pages_update", "pages_delete",
    "pages_builds", "pages_build_latest", "pages_build_request",
    "environment_list", "environment_get", "environment_update", "environment_delete",
    "deployment_list", "deployment_create", "deployment_statuses", "deployment_status_create",
    "api_request",
}


def _settings_default_path() -> Path:
    """Persist inside the app folder so the install stays self-contained.

    Nothing is written to LOCALAPPDATA/XDG config; deleting this folder removes
    every trace, and copying it to another machine carries the project list along.
    This reverses spec section 47 by explicit owner request (portable install).

    `state_dir()` keeps that portable location whenever it is writable and only
    falls back to the per-user directory for read-only installs (Program Files,
    a read-only share), where the alternative is an app that cannot save at all.
    """
    return state_dir() / "settings.json"


def _allowed_host(host: str | None) -> bool:
    if not host:
        return False
    value = host.strip().lower()
    name = value
    if value.startswith("["):
        end = value.find("]")
        name = value[: end + 1] if end >= 0 else value
    elif ":" in value:
        name = value.rsplit(":", 1)[0]
    return name in {"127.0.0.1", "localhost", "[::1]"}


def _as_object(body: Any) -> dict[str, Any]:
    if body is None:
        return {}
    if not isinstance(body, dict):
        raise ValueError("request body must be a JSON object")
    return body


def _exact_keys(data: dict[str, Any], *, allowed: set[str], required: set[str] = frozenset()) -> None:
    unknown = set(data) - allowed
    missing = required - set(data)
    if unknown:
        raise ValueError("unknown field(s): " + ", ".join(sorted(unknown)))
    if missing:
        raise ValueError("missing field(s): " + ", ".join(sorted(missing)))


def _str(data: dict[str, Any], key: str, *, required: bool = False) -> str | None:
    value = data.get(key)
    if value is None and not required:
        return None
    if not isinstance(value, str) or (required and not value.strip()):
        raise ValueError(f"{key} must be a non-empty string")
    return value


def _dict(data: dict[str, Any], key: str, *, default: dict | None = None) -> dict[str, Any]:
    value = data.get(key, default if default is not None else {})
    if not isinstance(value, dict):
        raise ValueError(f"{key} must be an object")
    return value


def _check_call_signature(fn: Callable[..., Any], kwargs: dict[str, Any]) -> None:
    try:
        inspect.signature(fn).bind(**kwargs)
    except TypeError as exc:
        raise ValueError(str(exc)) from exc


def _stack_filters(data: dict[str, Any]) -> dict[str, Any]:
    """The language / stack the user picked next to the task box.

    Both are optional and both are plain text: `stack` accepts one name or a
    comma-separated list ("fastapi, docker"), because asking someone to type
    JSON for a form field would be absurd. Absent fields are left out entirely
    so search doubles with narrower signatures keep working.
    """
    out: dict[str, Any] = {}
    if "language" in data:
        language = data["language"]
        if language is not None and not isinstance(language, str):
            raise ValueError("language must be a string")
        if isinstance(language, str) and language.strip():
            out["language"] = language.strip()[:40]
    if "stack" in data:
        stack = data["stack"]
        if isinstance(stack, list):
            if len(stack) > 6 or any(not isinstance(x, str) for x in stack):
                raise ValueError("stack must be up to 6 framework names")
            cleaned = [x.strip()[:40] for x in stack if x.strip()]
            if cleaned:
                out["stack"] = cleaned
        elif isinstance(stack, str):
            if stack.strip():
                out["stack"] = stack.strip()[:160]
        elif stack is not None:
            raise ValueError("stack must be a string or an array of strings")
    return out


def _clean_models_list(data: dict[str, Any]) -> list[str] | None:
    if "models" not in data:
        return None
    raw_models = data["models"]
    if not isinstance(raw_models, list) or len(raw_models) > 8:
        raise ValueError("models must be an array of up to 8 model names")
    cleaned: list[str] = []
    for entry in raw_models:
        if not isinstance(entry, str) or not entry.strip():
            raise ValueError("models must be an array of up to 8 model names")
        if entry.strip() not in cleaned:
            cleaned.append(entry.strip())
    return cleaned


def _rejects_keyword(exc: TypeError) -> bool:
    """True when a TypeError only means "this callable does not take that kwarg".

    Several handlers call into an injected engine that a test double may stand
    in for, and a double can legitimately accept just `(task, limit)`. That
    compatibility retry has to be narrow. A blanket `except TypeError` also
    catches a TypeError raised *inside* the engine -- a genuine bug in the
    search path -- and then quietly re-runs the request without the depth,
    stack and models the user explicitly asked for, answering 200 with results
    for a different query than the one requested. A silent wrong answer is worse
    than a visible failure, so only the keyword mismatch earns a retry and
    everything else propagates.
    """
    return "unexpected keyword argument" in str(exc)


class Application:
    def __init__(
        self,
        *,
        settings_path: Path | None = None,
        search_engine: SearchEngine | None = None,
        gh_service: GhService | None = None,
        git_factory: Callable[[str], GitService] | None = None,
        agent_reach: AgentReachBridge | None = None,
        browsercode: BrowserCodeVerifier | None = None,
        frontend_dir: Path | None = None,
        asset_dir: Path | None = None,
    ):
        self.settings = SettingsStore(settings_path or _settings_default_path())
        self.projects = ProjectLibrary(self.settings)
        self.browsercode = browsercode or BrowserCodeVerifier()
        self.search_engine = search_engine or SearchEngine(
            client=GitHubClient(use_gh_cli=True), browsercode=self.browsercode
        )
        self.gh = gh_service or GhService()
        self.git_factory = git_factory or (lambda path: GitService(path))
        self.agent_reach = agent_reach or AgentReachBridge()
        self.frontend_dir = (frontend_dir or bundle_dir() / "frontend").resolve()
        self.asset_dir = (asset_dir or bundle_dir() / "assets").resolve()
        # BrowserCode's install downloads ~40 MB over two archives. The POST
        # that starts it stays open for the whole download, so the UI polls
        # this snapshot on a second connection (the server is threaded) to
        # draw a real progress bar instead of a spinner that means nothing.
        self._install_lock = Lock()
        self._install_state: dict[str, Any] = {"state": "idle", "phase": "", "percent": 0, "error": None}
        self._agent_install_lock = Lock()
        self._agent_install_state: dict[str, Any] = {"state": "idle", "phase": "", "percent": 0, "error": None}
        # Per-launch API token.
        #
        # The server binds to loopback and the CSRF gates stop a hostile
        # *webpage*, but they never stopped another *process* on the machine:
        # anything that can open a TCP connection to 127.0.0.1:<port> could
        # drive all ~76 Git operations and ~60 GitHub operations with the
        # user's credentials and no secret of its own. A random token minted
        # per launch and required in a header closes that, and it costs the
        # user nothing because the app's own page carries it.
        self.api_token = secrets.token_urlsafe(32)
        setup_logging()
        from logging import getLogger
        self.log = getLogger("grw.web")
        self.log.info("application started (version=%s)", VERSION)

    def _token_ok(self, presented: str | None) -> bool:
        """Constant-time comparison of the per-launch API token."""
        if not presented or not isinstance(presented, str):
            return False
        return secrets.compare_digest(presented, self.api_token)

    def install_progress(self) -> dict[str, Any]:
        """Snapshot of the BrowserCode install, safe to read from any thread."""
        with self._install_lock:
            return dict(self._install_state)

    def _set_install_progress(self, **fields: Any) -> None:
        with self._install_lock:
            self._install_state.update(fields)

    # Separate progress snapshot for the agent-reach install, which shares
    # nothing with the BrowserCode one except the shape the UI polls.
    def agent_install_progress(self) -> dict[str, Any]:
        """Snapshot of the agent-reach install, safe to read from any thread."""
        with self._agent_install_lock:
            return dict(self._agent_install_state)

    def _set_agent_install_progress(self, **fields: Any) -> None:
        with self._agent_install_lock:
            self._agent_install_state.update(fields)

    def system_status(self) -> dict[str, Any]:
        try:
            pool_fn = getattr(self.browsercode, "configured_pool", None)
            configured_models = list(pool_fn()) if callable(pool_fn) else []
        except Exception:
            configured_models = []
        if not configured_models:
            single = (os.environ.get("BCODE_MODELS") or os.environ.get("BCODE_MODEL") or "").strip()
            configured_models = [single] if single else []
        return {
            "version": VERSION,
            "python": platform.python_version(),
            "python_ok": tuple(map(int, platform.python_version_tuple()[:2])) >= (3, 11),
            "git": {"available": bool(shutil.which("git")), "path": shutil.which("git")},
            "gh": {"available": bool(getattr(self.gh, "available", lambda: True)())},
            "browsercode": {
                "binary_available": bool(shutil.which(self.browsercode.executable) or Path(self.browsercode.executable).is_file()),
                "configured_model": configured_models[0] if configured_models else "",
                "configured_models": configured_models,
                "free_model_verified": False,
                "note": "Refresh verifier status before use; configured names are not proof of zero price.",
            },
            "agent_reach": {
                "available": bool(shutil.which("agent-reach")),
                "policy": "doctor-only probe; no install/configure/cookie/session actions",
            },
        }

    def dispatch(self, method: str, path: str, *, body: Any = None, query: dict[str, list[str]] | None = None, host: str | None = None, token: str | None = None, fetch_site: str | None = None) -> tuple[int, Any]:
        if not _allowed_host(host):
            self.log.warning("403 rejected non-loopback Host header on %s %s", method, path)
            return 403, {"error": "Host is not allowed; GitRepoWorkbench serves loopback only."}
        # /api/health stays open so a launcher can probe the port without
        # holding the secret; it exposes nothing but the version.
        if not (method.upper() == "GET" and path == "/api/health"):
            if not self._token_ok(token):
                self.log.warning("401 rejected API call without the launch token on %s %s", method, path)
                return 401, {"error": "Missing or wrong API token. This server only answers its own app window."}
            # Sec-Fetch-Site is set by the browser on every request and cannot
            # be forged by page JavaScript. A cross-site value here is a
            # definitive "this did not come from our own window", which is
            # stronger evidence than the Origin comparison alone.
            site = (fetch_site or "").strip().lower()
            if site in {"cross-site", "same-site"}:
                self.log.warning("403 rejected cross-site fetch on %s %s", method, path)
                return 403, {"error": "Cross-site requests are refused."}
        method = method.upper()
        query = query or {}
        try:
            if method == "GET" and path == "/api/health":
                return 200, {"ok": True, "version": VERSION}
            if method == "GET" and path == "/api/system/status":
                return 200, self.system_status()
            if method == "GET" and path == "/api/projects":
                return 200, {"projects": self.projects.list()}
            if method == "POST" and path == "/api/dialog/pick-folder":
                # The app window is Chromium, which cannot open a native folder
                # picker from the page. The local backend can, so the UI asks it.
                data = _as_object(body); _exact_keys(data, allowed={"initial"}, required=set())
                chosen = pick_folder(_str(data, "initial") or "")
                return 200, {"path": chosen, "cancelled": not chosen}
            if method == "POST" and path == "/api/projects/add":
                data = _as_object(body); _exact_keys(data, allowed={"path", "favorite"}, required={"path"})
                raw = _str(data, "path", required=True)
                if "favorite" in data and not isinstance(data["favorite"], bool): raise ValueError("favorite must be boolean")
                return 200, {"projects": self.projects.add(raw or "", favorite=bool(data.get("favorite", False)))}
            if method == "POST" and path == "/api/projects/favorite":
                data = _as_object(body); _exact_keys(data, allowed={"path", "favorite"}, required={"path", "favorite"})
                raw = _str(data, "path", required=True)
                if not isinstance(data["favorite"], bool): raise ValueError("favorite must be boolean")
                return 200, {"projects": self.projects.set_favorite(raw or "", data["favorite"])}
            if method == "POST" and path == "/api/projects/forget":
                data = _as_object(body); _exact_keys(data, allowed={"path"}, required={"path"})
                raw = _str(data, "path", required=True)
                return 200, {"projects": self.projects.forget(raw or "")}
            if method == "POST" and path == "/api/search":
                data = _as_object(body); _exact_keys(data, allowed={"task", "limit", "depth", "models", "language", "stack", "client_token"}, required={"task"})
                task = _str(data, "task", required=True)
                limit = data.get("limit", 10)
                if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 50: raise ValueError("limit must be an integer from 1 to 50")
                kwargs: dict[str, Any] = {"limit": limit}
                kwargs.update(_stack_filters(data))
                if "depth" in data:
                    depth = data["depth"]
                    if not isinstance(depth, str) or depth.strip().lower() not in {"shallow", "deep"}:
                        raise ValueError("depth must be 'shallow' or 'deep'")
                    kwargs["depth"] = depth.strip().lower()
                if "models" in data:
                    kwargs["models"] = _clean_models_list(data)
                try:
                    # The cancel token links this request to any model process
                    # it starts, so the UI's Cancel stops the work instead of
                    # only abandoning the result. Absent or blank means no
                    # token, which is how a search behaves outside the UI.
                    token = data.get("client_token")
                    if token is not None and (not isinstance(token, str) or not token.strip()):
                        raise ValueError("client_token must be a non-empty string")
                    with _cancel_scope(token.strip() if isinstance(token, str) else None):
                        result = self.search_engine.search(task or "", **kwargs)
                except TypeError as exc:
                    if not _rejects_keyword(exc):
                        raise
                    # An injected search double that only accepts (task, limit).
                    result = self.search_engine.search(task or "", limit=limit)
                return 200, result
            if method == "POST" and path == "/api/search/enhance":
                data = _as_object(body); _exact_keys(data, allowed={"task", "models", "language", "stack"}, required={"task"})
                task = _str(data, "task", required=True)
                enhance = getattr(self.search_engine, "enhance", None)
                if not callable(enhance):
                    return 500, {"error": "internal error: EnhanceNotSupported"}
                try:
                    return 200, enhance(task or "", models=_clean_models_list(data), **_stack_filters(data))
                except TypeError as exc:
                    if not _rejects_keyword(exc):
                        raise
                    return 200, enhance(task or "")
            if method == "POST" and path == "/api/search/enhance/stream":
                data = _as_object(body); _exact_keys(data, allowed={"task", "models", "language", "stack"}, required={"task"})
                task = _str(data, "task", required=True)
                stream_fn = getattr(self.search_engine, "enhance_streaming", None)
                if not callable(stream_fn):
                    return 400, {"error": "internal error: StreamingNotSupported"}
                # Newline-delimited JSON rather than SSE: a plain fetch() with a
                # ReadableStream can consume it, so no EventSource and no second
                # request cycle. Each line is one event, flushed immediately.
                try:
                    events = stream_fn(task or "", models=_clean_models_list(data), **_stack_filters(data))
                except ValueError as exc:
                    return 400, {"error": str(exc)}
                except Exception as exc:  # pragma: no cover - defensive
                    return 500, {"error": f"internal error: {exc.__class__.__name__}"}

                def _ndjson():
                    try:
                        for event in events:
                            yield (json.dumps(event, ensure_ascii=False) + "\n").encode("utf-8")
                    except ValueError as exc:
                        # Raised lazily by the generator on first advance.
                        line = json.dumps({"type": "failed", "error": str(exc)}, ensure_ascii=False)
                        yield (line + "\n").encode("utf-8")
                    except Exception as exc:  # pragma: no cover - defensive
                        line = json.dumps({"type": "failed",
                                           "error": f"internal error: {exc.__class__.__name__}"},
                                          ensure_ascii=False)
                        yield (line + "\n").encode("utf-8")

                return 200, _Streaming(200, _ndjson(), "application/x-ndjson; charset=utf-8")
            if method == "POST" and path == "/api/search/quota":
                data = _as_object(body); _exact_keys(data, allowed=set())
                quota = getattr(self.search_engine, "quota", None)
                if not callable(quota):
                    return 200, {"ok": False, "reason": "quota-unavailable"}
                try:
                    return 200, quota()
                except Exception as exc:
                    return 200, {"ok": False, "reason": f"{exc.__class__.__name__}"}
            if method == "POST" and path == "/api/git/init":
                data = _as_object(body); _exact_keys(data, allowed={"path", "initial_branch"}, required={"path"})
                target = _str(data, "path", required=True); branch = data.get("initial_branch", "main")
                if not isinstance(branch, str): raise ValueError("initial_branch must be a string")
                service = GitService.init(target or "", initial_branch=branch)
                self.projects.add(str(service.repo))
                return 200, {"ok": True, "path": str(service.repo), "status": service.status()}
            if method == "POST" and path == "/api/git/clone":
                data = _as_object(body); _exact_keys(data, allowed={"remote", "destination", "branch"}, required={"remote", "destination"})
                remote = _str(data, "remote", required=True); dest = _str(data, "destination", required=True)
                branch = data.get("branch")
                if branch is not None and (not isinstance(branch, str) or not branch.strip()):
                    raise ValueError("branch must be a non-empty string when provided")
                service = GitService.clone(remote or "", dest or "", branch=(branch or None))
                self.projects.add(str(service.repo))
                return 200, {"ok": True, "path": str(service.repo), "status": service.status()}
            if method == "POST" and path == "/api/git/quick-push":
                data = _as_object(body)
                _exact_keys(data, allowed={"path", "remote_url", "name", "email", "branch_mode", "new_branch", "commit_message", "remote", "replace_remote"}, required={"path", "remote_url", "name", "email", "branch_mode", "commit_message"})
                project = _str(data, "path", required=True)
                remote_url = _str(data, "remote_url", required=True)
                name = _str(data, "name", required=True)
                email = _str(data, "email", required=True)
                branch_mode = _str(data, "branch_mode", required=True)
                commit_message = _str(data, "commit_message", required=False) or ""
                new_branch = _str(data, "new_branch", required=False)
                remote = data.get("remote", "origin")
                if not isinstance(remote, str): raise ValueError("remote must be a string")
                replace_remote = data.get("replace_remote", False)
                if not isinstance(replace_remote, bool): raise ValueError("replace_remote must be boolean")
                service = self.git_factory(project or "")
                result = service.quick_push(remote_url=remote_url or "", name=name or "", email=email or "", branch_mode=branch_mode or "", new_branch=new_branch, commit_message=commit_message, remote=remote, replace_remote=replace_remote)
                self.projects.add(str(service.repo))
                return 200, result
            if method == "POST" and path == "/api/git/action":
                data = _as_object(body); _exact_keys(data, allowed={"path", "operation", "args", "client_token"}, required={"path", "operation"})
                project = _str(data, "path", required=True); operation = _str(data, "operation", required=True)
                kwargs = _dict(data, "args", default={})
                if operation not in GIT_ACTIONS: raise ValueError("unsupported Git operation")
                if operation in {"stage", "unstage"}:
                    paths = kwargs.get("paths")
                    if not isinstance(paths, list) or not paths or not all(isinstance(x, str) for x in paths):
                        raise ValueError("paths must be a non-empty array of strings")
                service = self.git_factory(project or "")
                fn = getattr(service, operation)
                _check_call_signature(fn, kwargs)
                # The cancel token links this request to its child process so a
                # later /api/cancel call can stop it. Absent or blank means the
                # old blocking behaviour: nothing registered, nothing killable.
                token = data.get("client_token")
                if token is not None and (not isinstance(token, str) or not token.strip()):
                    raise ValueError("client_token must be a non-empty string")
                with _cancel_scope(token.strip() if isinstance(token, str) else None):
                    result = fn(**kwargs)
                if operation not in {"status", "branches", "remotes", "stash_list", "tags", "log", "show_commit", "worktrees", "list_trash", "diff", "compare", "conflicts", "conflict_detail", "stash_diff", "lfs_available", "lfs_status", "lfs_tracked_patterns", "remote_test", "reflog", "submodule_status", "hooks_list", "hook_show", "replace_list", "grafts_show", "filter_repo_available"}:
                    self.projects.add(str(service.repo))
                return 200, result if isinstance(result, (dict, list)) else {"ok": True, "result": result}
            if method == "POST" and path == "/api/cancel":
                data = _as_object(body); _exact_keys(data, allowed={"token"}, required={"token"})
                token = _str(data, "token", required=True)
                return 200, _cancel_process(token or "")
            if method == "POST" and path == "/api/github/action":
                data = _as_object(body); _exact_keys(data, allowed={"operation", "args", "client_token"}, required={"operation"})
                operation = _str(data, "operation", required=True); kwargs = _dict(data, "args", default={})
                if operation not in GITHUB_ACTIONS: raise ValueError("unsupported GitHub operation")
                fn = getattr(self.gh, operation)
                _check_call_signature(fn, kwargs)
                token = data.get("client_token")
                if token is not None and (not isinstance(token, str) or not token.strip()):
                    raise ValueError("client_token must be a non-empty string")
                with _cancel_scope(token.strip() if isinstance(token, str) else None):
                    result = fn(**kwargs)
                return 200, result if isinstance(result, (dict, list)) else {"ok": True, "result": result}
            if method == "POST" and path == "/api/agent-reach/doctor":
                data = _as_object(body); _exact_keys(data, allowed=set())
                return 200, self.agent_reach.doctor()
            if method == "POST" and path == "/api/browsercode/status":
                data = _as_object(body); _exact_keys(data, allowed=set())
                pool_fn = getattr(self.browsercode, "pool_status", None)
                if callable(pool_fn):
                    return 200, pool_fn()
                return 200, self.browsercode.status(configured_model=os.environ.get("BCODE_MODEL"))
            if method == "POST" and path == "/api/browsercode/models":
                data = _as_object(body); _exact_keys(data, allowed=set())
                # Prefer the health-checked list, falling back to every
                # verified-zero-cost candidate until a check has run.
                live_fn = getattr(self.browsercode, "live_models", None)
                if callable(live_fn):
                    return 200, live_fn()
                list_fn = getattr(self.browsercode, "list_verified_models", None)
                if callable(list_fn):
                    return 200, list_fn()
                return 200, {"ok": False, "reason": "bcode-unavailable", "models": []}
            if method == "POST" and path == "/api/browsercode/verify-models":
                data = _as_object(body); _exact_keys(data, allowed=set())
                verify_fn = getattr(self.browsercode, "verify_models", None)
                if not callable(verify_fn):
                    return 200, {"ok": False, "reason": "unsupported",
                                 "live": [], "dead": [], "probed": 0}
                # Each candidate can take ~15s to fail, so this is slow by
                # nature. The UI shows a progress card and does not time out.
                return 200, verify_fn()
            if method == "POST" and path == "/api/browsercode/install/status":
                data = _as_object(body); _exact_keys(data, allowed=set())
                return 200, self.install_progress()
            if method == "POST" and path == "/api/browsercode/install":
                data = _as_object(body); _exact_keys(data, allowed=set())
                self._set_install_progress(state="running", phase="Starting install", percent=0, error=None)
                try:
                    result = install_bcode(on_progress=lambda phase, percent:
                                           self._set_install_progress(phase=phase, percent=percent))
                except ValueError as exc:
                    self._set_install_progress(state="error", error=str(exc))
                    raise
                except Exception as exc:
                    self._set_install_progress(state="error", error=str(exc))
                    raise ValueError(f"BrowserCode install failed: {exc}") from exc
                self.browsercode.executable = _discover_executable()
                self._set_install_progress(state="done", phase="Installed", percent=100, error=None)
                # Report what the install actually achieved. Returning only
                # "ok" made the UI fall back to a canned "no model selected"
                # line, which is wrong whenever auto-discovery is on and the
                # pool is live -- the user had just installed it successfully.
                pool_fn = getattr(self.browsercode, "pool_status", None)
                pool = pool_fn() if callable(pool_fn) else {}
                return 200, {"ok": True, **result,
                             "enabled": bool(pool.get("enabled")),
                             "model": pool.get("model"),
                             "models": pool.get("models") or [],
                             "reason": pool.get("reason")}
            if method == "POST" and path == "/api/agent-reach/install/status":
                data = _as_object(body); _exact_keys(data, allowed=set())
                return 200, self.agent_install_progress()
            if method == "POST" and path == "/api/agent-reach/install":
                data = _as_object(body); _exact_keys(data, allowed=set())
                self._set_agent_install_progress(state="running", phase="Starting install", percent=0, error=None)
                try:
                    result = install_agent_reach(on_progress=lambda phase, percent:
                                                 self._set_agent_install_progress(phase=phase, percent=percent))
                except Exception as exc:
                    self._set_agent_install_progress(state="error", error=str(exc))
                    raise ValueError(f"agent-reach install failed: {exc}") from exc
                self._set_agent_install_progress(state="done", phase="Installed", percent=100, error=None)
                return 200, {"ok": True, **result}
            return 404, {"error": "route not found"}
        except ValueError as exc:
            self.log.warning("400 %s %s: %s", method, path, redact(exc))
            return 400, {"error": str(exc)}
        except (GitError, GhError) as exc:
            self.log.warning("409 %s %s: %s", method, path, redact(exc))
            return 409, {"error": str(exc)}
        except FileNotFoundError as exc:
            # A missing external tool lands here. The raw OS text
            # ("[WinError 2] The system cannot find the file specified") names
            # neither the tool nor the fix, so say which tool is missing.
            self.log.warning("503 %s %s: %s", method, path, redact(exc))
            tool = "gh" if path.startswith("/api/github") else "Git"
            fix = ("Install GitHub CLI with `winget install GitHub.cli`, then reopen the app."
                   if tool == "gh" else
                   "Install Git for Windows from https://git-scm.com/download/win, then reopen the app.")
            return 503, {"error": f"{tool} is not installed or not on PATH. {fix}"}
        except Exception as exc:
            self.log.exception("500 %s %s: %s", method, path, redact(exc))
            return 500, {"error": f"internal error: {exc.__class__.__name__}"}

    def static_file(self, path: str) -> tuple[int, bytes, str]:
        rel = "index.html" if path in {"/", ""} else path.lstrip("/")
        if rel.startswith("assets/"):
            # Brand assets ship with the app bundle (PyInstaller data) and the
            # source tree; either location is fine, frontend first.
            name = rel[len("assets/"):]
            for base in (self.frontend_dir / "assets", self.asset_dir):
                candidate = (base / name).resolve()
                try:
                    candidate.relative_to(base)
                except ValueError:
                    continue
                if candidate.is_file():
                    mime = mimetypes.guess_type(candidate.name)[0] or "application/octet-stream"
                    if candidate.suffix == ".webmanifest":
                        mime = "application/manifest+json"
                    if mime.startswith("text/"):
                        mime += "; charset=utf-8"
                    return 200, candidate.read_bytes(), mime
            return 404, b"not found", "text/plain; charset=utf-8"
        target = (self.frontend_dir / rel).resolve()
        try:
            target.relative_to(self.frontend_dir)
        except ValueError:
            return 404, b"not found", "text/plain; charset=utf-8"
        if not target.is_file():
            return 404, b"not found", "text/plain; charset=utf-8"
        mime = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        if mime.startswith("text/") or mime in {"application/javascript", "application/json"}:
            mime += "; charset=utf-8"
        body = target.read_bytes()
        if target.name == "index.html":
            # Hand the launch token to the app's own page and to nothing else.
            # A static request for any other file gets no token, so a process
            # that only knows the URL still cannot mint API calls.
            body = body.replace(
                b"</head>",
                ('<meta name="grw-api-token" content="%s"></head>' % self.api_token).encode("utf-8"),
                1,
            )
        return 200, body, mime


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


class _Server6(_Server):
    """The same server on an IPv6 socket.

    `socketserver.TCPServer` hardcodes `address_family = AF_INET`, so binding
    `::1` -- a value `start_server` accepted and the CLI advertised -- failed
    with `gaierror` before the app printed a single line. Declaring AF_INET6
    here is all it takes to make the documented flag work.
    """

    address_family = socket.AF_INET6


class _Streaming:
    """A chunked response handed back from dispatch instead of a dict.

    `fetchJSON` cannot read a stream, so anything the UI needs to show while a
    request is still running has to bypass it. This is the marker that tells
    the handler to write chunks as they are produced rather than buffering a
    body and sending Content-Length.
    """

    __slots__ = ("status", "chunks", "content_type")

    def __init__(self, status: int, chunks, content_type: str = "application/x-ndjson; charset=utf-8"):
        self.status = status
        self.chunks = chunks
        self.content_type = content_type


class _Handler(BaseHTTPRequestHandler):
    app: Application
    server_version = "GitRepoWorkbench/0.1"

    def log_message(self, format: str, *args: Any) -> None:
        return

    def _send_stream(self, stream: _Streaming) -> None:
        """Write a streamed body, flushing each chunk as it is produced.

        No Content-Length is sent, so the browser sees the body grow. The
        loopback-only, token-gated and same-origin gates in dispatch() have all
        already run by the time this is reached, so nothing is exposed that a
        buffered response would have protected.
        """
        self.send_response(stream.status)
        self.send_header("Content-Type", stream.content_type)
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()
        try:
            for chunk in stream.chunks:
                if not chunk:
                    continue
                self.wfile.write(chunk)
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            # The user navigated away or pressed Cancel. Not an error worth a
            # stack trace, and the generator is abandoned on the next iteration.
            return
        except Exception as exc:
            self.app.log.warning("stream aborted: %s", exc.__class__.__name__)

    def _send_json(self, status: int, payload: Any) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", _CSP)
        self.end_headers()
        self.wfile.write(raw)

    def _json_body(self) -> Any:
        length_raw = self.headers.get("Content-Length", "0")
        try:
            length = int(length_raw)
        except ValueError as exc:
            raise ValueError("invalid Content-Length") from exc
        if length < 0 or length > MAX_BODY:
            raise ValueError("request body is too large")
        if length == 0:
            return {}
        raw = self.rfile.read(length)
        try:
            return json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError("invalid JSON request body") from exc

    def _dispatch(self, method: str) -> None:
        parsed = urlsplit(self.path)
        if parsed.path.startswith("/api/"):
            try:
                body = self._json_body() if method == "POST" else None
                status, payload = self.app.dispatch(method, parsed.path, body=body, query=parse_qs(parsed.query), host=self.headers.get("Host"), token=self.headers.get("X-GRW-Token"), fetch_site=self.headers.get("Sec-Fetch-Site"))
            except ValueError as exc:
                status, payload = 400, {"error": str(exc)}
            if isinstance(payload, _Streaming):
                self._send_stream(payload)
                return
            self._send_json(status, payload)
            return
        self._serve_static(parsed)

    def _reject_cross_site_post(self) -> tuple[int, dict[str, str]] | None:
        """Cross-site request forgery defense for the loopback API.

        The Host check in dispatch cannot stop a malicious webpage from posting
        to http://127.0.0.1:<port>/api/... with Host 127.0.0.1 — and a text/plain
        form/fetch POST needs no CORS preflight, so it would execute. Two cheap
        gates close that: request bodies must declare application/json, and an
        explicit Origin header (always present on browser cross-site POSTs) must
        match this loopback origin. Non-browser clients sending no Origin at all
        keep working. Returns (status, payload) to reject, or None to proceed.
        Only invoked for POST requests (see do_POST); GETs are never gated.
        """
        content_type = (self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
        if content_type != "application/json":
            self.app.log.warning("415 CSRF gate: non-JSON Content-Type on %s", self.path)
            return 415, {"error": "Content-Type must be application/json"}
        origin = (self.headers.get("Origin") or "").strip()
        if not origin:
            return None
        try:
            parts = urlsplit(origin)
        except ValueError:
            self.app.log.warning("403 CSRF gate: malformed Origin header on %s", self.path)
            return 403, {"error": "invalid Origin header"}
        port = self.server.server_address[1] if self.server is not None else ""
        # The IPv6 literal has to be bracketed in an Origin header. Without
        # this, a server bound to ::1 rejected every POST from its own window:
        # `_allowed_host` accepted the [::1] Host header, so the request got
        # all the way here and was then refused as cross-site.
        allowed = {
            f"http://127.0.0.1:{port}",
            f"http://localhost:{port}",
            f"http://[::1]:{port}",
        }
        if origin not in allowed:
            self.app.log.warning("403 CSRF gate: foreign Origin %s on %s", redact(origin), self.path)
            return 403, {"error": "cross-site requests are not allowed"}
        return None

    def _serve_static(self, parsed) -> None:
        if self.command != "GET":
            self._send_json(405, {"error": "method not allowed"})
            return
        status, raw, mime = self.app.static_file(parsed.path)
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        # The HTML and its assets need the same policy the JSON responses get.
        # Without it here, dropping a file into frontend/ produced a
        # same-origin page that could post to every endpoint with the token the
        # server hands it in index.html.
        self.send_header("Content-Security-Policy", _CSP)
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:
        self._dispatch("GET")

    def do_POST(self) -> None:
        rejection = self._reject_cross_site_post()
        if rejection is not None:
            self._send_json(rejection[0], rejection[1])
            return
        self._dispatch("POST")


def start_server(app: Application | None = None, *, host: str = "127.0.0.1", port: int = 0) -> ThreadingHTTPServer:
    if host not in {"127.0.0.1", "localhost", "::1"}:
        raise ValueError("server host must be loopback")
    application = app or Application()
    handler = type("GitRepoWorkbenchHandler", (_Handler,), {"app": application})
    server_class = _Server6 if host == "::1" else _Server
    return server_class((host, int(port)), handler)
