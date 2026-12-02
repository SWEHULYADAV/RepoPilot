"""Model Context Protocol server over stdio.

Lets another AI client -- Claude Desktop, Cursor, a script -- call this app's
tools directly, the same way it would call any other MCP server. The app already
has the whole surface behind `Application.dispatch`; this module is a thin
JSON-RPC 2.0 front for it, so an MCP client gets search, git, GitHub and the
AI providers without a browser.

Hand-rolled against the JSON-RPC subset MCP uses (initialize, tools/list,
tools/call) with the standard library only. The app ships as a single EXE and
must not gain a dependency on the `mcp` package to offer this.

Run it from source:

    python -m backend.mcp_server

Or from the packaged EXE, which is what a client config points at:

    GitRepoWorkbench_v1.0.0.exe --mcp

Register it in a client like Claude Desktop:

    {
      "mcpServers": {
        "gitrepoworkbench": {
          "command": "C:\\\\path\\\\to\\\\GitRepoWorkbench_v1.0.0.exe",
          "args": ["--mcp"]
        }
      }
    }
"""

from __future__ import annotations

import json
import sys
from typing import Any, Callable

from backend.web import Application

PROTOCOL_VERSION = "2024-11-05"
SERVER_NAME = "gitrepoworkbench"
SERVER_VERSION = "1.0.0"

# Operations MCP refuses.
#
# The app's own UI gates these behind a typed confirmation that a human reads
# and types. MCP has no human in the loop: an AI client asked to delete a
# repository would simply supply the `confirmation` string itself, which makes
# the confirmation worthless. So these are refused here rather than trusted.
# Reading and searching stay fully open; the blocklist is about destruction.
MCP_BLOCKED_GITHUB = frozenset({
    "repo_delete", "repo_archive", "repo_transfer",
    "branch_delete", "branch_delete_remote",
    "secret_delete", "variable_delete",
    "ruleset_delete", "gist_delete",
    "codespace_delete", "pages_delete", "environment_delete",
    "collaborator_remove", "team_remove_member",
    "org_invitation_cancel", "collaborator_invitation_cancel",
    "release_delete", "remote_remove",
    "tag_delete", "tag_delete_remote",
    "stash_drop", "worktree_remove",
    "trash_file", "restore_trash",
    "reset", "clean_untracked", "discard_changes",
    "merge_abort", "rebase_abort", "cherry_pick_abort", "revert_abort",
    "auth_logout",
    # Branch protection deletes the review and restriction rules on a branch.
    # Every sibling delete above is listed; these two were missed, which left
    # the one operation that can silently strip a repository's safety rules
    # reachable from an AI client that can simply type its own confirmation.
    "branch_protection_delete", "branch_protection_set",
    # These overwrite or discard existing configuration rather than adding to
    # it, which is the same class of loss the list above exists to prevent.
    "ruleset_create", "ruleset_update",
    "pages_create", "pages_update", "pages_build_request",
    "environment_update",
    "repo_rename",
})

# Operations that are safe on their own but destructive in one combination of
# arguments. These cannot live in the blocklist above, because the operation
# itself is legitimate and an AI client is allowed to use it.
#
# `pr_merge` without `--delete-branch` is an ordinary merge and stays open.
# With it, gh removes the pull request's head branch on the remote -- a branch
# delete under another name, which is exactly what the blocklist exists to
# prevent. Keyed by operation name; the value lists the args whose presence
# flips it from safe to destructive.
MCP_DESTRUCTIVE_ARGS: dict[str, frozenset[str]] = {
    "pr_merge": frozenset({"delete_branch"}),
}

MCP_BLOCKED_GIT = frozenset({
    "branch_delete", "branch_delete_remote",
    "remote_remove", "tag_delete", "tag_delete_remote",
    "stash_drop", "worktree_remove",
    "trash_file", "restore_trash",
    "reset", "clean_untracked", "discard_changes",
    "merge_abort", "rebase_abort", "cherry_pick_abort", "revert_abort",
    # These destroy history or objects rather than moving a ref, and none of
    # them carries a confirmation the UI would have shown a human.
    "filter_repo_strip_paths", "filter_repo_strip_blobs",
    "replace_delete", "replace_create",
    "prune", "worktree_prune", "lfs_prune",
    "notes_remove", "remote_prune", "hook_disable",
})


def _refuse(operation: str, *, detail: str = "") -> tuple[int, dict[str, Any]]:
    """Turn an operation away, and say why in a way that is true.

    Two different reasons, so two different sentences. A blocklisted operation
    is refused because the UI would have asked a human to type a confirmation
    and an AI client cannot stand in for that human. A refused argument
    combination is refused because it is destructive on its own -- saying "the
    UI would have asked you to confirm" there would be a claim about the UI
    that is not true, and the HIGH-severity gap it belongs to is fixed
    separately rather than papered over here.
    """
    if detail:
        return 400, {"error": (
            f"{operation} {detail} is not available over MCP: it is destructive "
            "and there is no human in the loop to confirm it. Do the operation "
            "in the app's own UI instead."
        )}
    return 400, {"error": (
        f"{operation} is not available over MCP. The app's own UI asks you to "
        "confirm it first, and that confirmation cannot come from an AI client."
    )}


def _default_project(app: Application) -> str:
    """The project an MCP git call should act on.

    The web UI tracks the open project in the browser, which an MCP client
    cannot see. Falling back to the favourite (else the most recent) keeps a
    call working without making the client guess, and an explicit `path`
    argument always wins.
    """
    try:
        rows = app.projects.list()
    except Exception:
        return ""
    for row in rows:
        if row.get("favorite"):
            return str(row.get("path") or "")
    return str(rows[0].get("path") or "") if rows else ""


def _text(value: Any) -> str:
    """Render a tool result as text a model can read."""
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, indent=2, default=str)


def _make_tools(app: Application) -> list[dict[str, Any]]:
    """The tool list. Each handler calls the same dispatch the web UI uses, so
    MCP inherits every validation rule and confirmation the app already has."""

    def _post(path: str, body: dict[str, Any]) -> tuple[int, Any]:
        """Call the app the way the web UI does, and keep the status code.

        The status matters: dispatch returns (status, payload) and only raises
        for a routing failure, so a 400 is data the caller has to act on.
        """
        return app.dispatch("POST", path, body=body,
                            host="127.0.0.1:mcp", token=app.api_token)

    def search_repos(task: str, *, language: str = "", stack: str = "",
                     limit: int = 10, depth: str = "shallow") -> tuple[int, Any]:
        body: dict[str, Any] = {"task": task, "limit": int(limit), "depth": depth}
        if language:
            body["language"] = language
        if stack:
            body["stack"] = stack
        return _post("/api/search", body)

    def git_action(operation: str, args: dict[str, Any] | None = None,
                   path: str = "") -> tuple[int, Any]:
        if operation in MCP_BLOCKED_GIT:
            return _refuse(operation)
        target = str(path or "").strip() or _default_project(app)
        if not target:
            return 400, {"error": "no project open. Pass a path, or open a project in the app first."}
        return _post("/api/git/action",
                     {"path": target, "operation": operation, "args": args or {}})

    def github_action(operation: str, args: dict[str, Any] | None = None) -> tuple[int, Any]:
        if operation in MCP_BLOCKED_GITHUB:
            return _refuse(operation)
        flags = MCP_DESTRUCTIVE_ARGS.get(operation)
        if flags:
            # Truthiness, not presence: `delete_branch: false` is a safe merge
            # and must stay available. Only a value that actually turns the
            # destructive behaviour on is refused.
            supplied = args or {}
            used = sorted(flag for flag in flags
                          if str(supplied.get(flag)).strip().lower()
                          not in {"", "false", "0", "none"})
            if used:
                return _refuse(operation, detail=f"with {', '.join(used)}")
        if operation == "api_request":
            # The REST console can reach any endpoint, including DELETE. Over MCP
            # it is read-only; writes go through the app's own confirmation flow.
            verb = str((args or {}).get("method") or "GET").upper()
            if verb != "GET":
                return 400, {"error": "api_request over MCP is read-only. Use the app's UI for writes."}
        return _post("/api/github/action", {"operation": operation, "args": args or {}})

    def enhance_prompt(task: str) -> tuple[int, Any]:
        return _post("/api/search/enhance", {"task": task})

    def provider_status() -> tuple[int, Any]:
        out: dict[str, Any] = {}
        for name, path in (("browsercode", "/api/browsercode/status"),
                           ("agent_reach", "/api/agent-reach/doctor")):
            try:
                _, payload = _post(path, {})
                out[name] = payload
            except Exception as exc:  # a provider being down is data, not a crash
                out[name] = {"error": str(exc)}
        return 200, out

    string_prop = {"type": "string"}
    return [
        {
            "name": "search_repos",
            "description": (
                "Search GitHub for repositories that fit a described job. Returns "
                "evidence-backed matches with language/stack proof, not a keyword "
                "dump. Use this when the user asks to find a repo, library or tool."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "task": {**string_prop, "description": "What the repository must do, in plain language."},
                    "language": {**string_prop, "description": "Required language, e.g. Python. Empty = any."},
                    "stack": {**string_prop, "description": "Required library/framework, e.g. playwright. Empty = any."},
                    "limit": {"type": "integer", "description": "Max results (default 10)."},
                    "depth": {"type": "string", "enum": ["shallow", "deep"], "description": "deep runs one extra broadened retrieval pass."},
                },
                "required": ["task"],
            },
            "handler": search_repos,
        },
        {
            "name": "git_action",
            "description": (
                "Run a Git operation on the current project: status, log, commit, "
                "stage, branch, merge, rebase, stash, tag, reset, clean and more. "
                "Pass the operation name and its args. This is the same dispatcher "
                "the app's own Git tools use."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "operation": {**string_prop, "description": "e.g. status, log, commit, branch_create, push."},
                    "args": {"type": "object", "description": "Operation arguments, e.g. {\"message\": \"fix\"} for commit."},
                    "path": {**string_prop, "description": "Repository path. Defaults to the app's favourite project."},
                },
                "required": ["operation"],
            },
            "handler": git_action,
        },
        {
            "name": "github_action",
            "description": (
                "Run a GitHub operation through the signed-in gh CLI: repos, pull "
                "requests, issues, releases, Actions runs, collaborators, secrets, "
                "gists, branch protection, Codespaces, the REST console and more. "
                "Pass the operation name and its args."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "operation": {**string_prop, "description": "e.g. repo_list, pr_list, issue_create, api_request."},
                    "args": {"type": "object", "description": "Operation arguments."},
                },
                "required": ["operation"],
            },
            "handler": github_action,
        },
        {
            "name": "enhance_prompt",
            "description": (
                "Rewrite a vague repository-search task into clearer wording so the "
                "GitHub query terms widen. Best-effort: the upstream free tier is "
                "shared and can be unavailable, and a failure never changes the "
                "original text."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {"task": {**string_prop, "description": "The task to clarify."}},
                "required": ["task"],
            },
            "handler": enhance_prompt,
        },
        {
            "name": "provider_status",
            "description": (
                "Report whether the optional AI providers are usable right now: "
                "BrowserCode (prompt enhancement and best-repo pick) and Agent "
                "Reach (diagnostics). Use this before blaming the app for an AI "
                "failure."
            ),
            "inputSchema": {"type": "object", "properties": {}},
            "handler": provider_status,
        },
    ]


class McpServer:
    """A minimal JSON-RPC 2.0 server over stdio.

    Deliberately small: MCP's client-facing surface is initialize, tools/list,
    tools/call and ping, and anything beyond that is a notification to ignore.
    """

    def __init__(self, app: Application | None = None) -> None:
        self.app = app or Application()
        self.tools = _make_tools(self.app)

    # -- protocol -----------------------------------------------------

    def handle(self, message: dict[str, Any]) -> dict[str, Any] | None:
        """Handle one decoded message. Returns a response, or None for notifications."""
        method = message.get("method")
        msg_id = message.get("id")
        params = message.get("params") or {}

        if method == "initialize":
            return self._ok(msg_id, {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
            })
        if method == "notifications/initialized" or method.startswith("notifications/"):
            return None
        if method == "ping":
            return self._ok(msg_id, {})
        if method == "tools/list":
            return self._ok(msg_id, {"tools": [
                {"name": t["name"], "description": t["description"], "inputSchema": t["inputSchema"]}
                for t in self.tools
            ]})
        if method == "tools/call":
            return self._call(msg_id, params)
        if method in ("resources/list", "prompts/list", "resources/templates/list"):
            return self._ok(msg_id, {})
        return self._error(msg_id, -32601, f"method not found: {method}")

    def _call(self, msg_id: Any, params: dict[str, Any]) -> dict[str, Any]:
        name = params.get("name") or ""
        arguments = params.get("arguments") or {}
        tool = next((t for t in self.tools if t["name"] == name), None)
        if tool is None:
            return self._error(msg_id, -32602, f"unknown tool: {name}")
        try:
            status, result = tool["handler"](**arguments)
        except TypeError as exc:
            # A wrong argument is a client mistake, not a server fault.
            return self._error(msg_id, -32602, f"invalid arguments for {name}: {exc}")
        except Exception as exc:
            return self._error(msg_id, -32000, f"{name} failed: {exc}")
        # dispatch returns (status, payload) and only raises for a routing
        # failure. A 400 from the app is a real failure the client must see as
        # one, not as a successful result with an error payload inside it.
        if status >= 400:
            message = result.get("error") if isinstance(result, dict) else str(result)
            return self._error(msg_id, -32000, f"{name} failed: {message}")
        return self._ok(msg_id, {"content": [{"type": "text", "text": _text(result)}]})

    # -- response shapes ----------------------------------------------

    @staticmethod
    def _ok(msg_id: Any, result: dict[str, Any]) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": msg_id, "result": result}

    @staticmethod
    def _error(msg_id: Any, code: int, message: str) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}}

    # -- transport -----------------------------------------------------

    def serve(self) -> int:
        """Read one JSON-RPC message per line from stdin until it closes."""
        # JSON-RPC over stdio is UTF-8 on the wire. Windows otherwise hands us
        # the ANSI codepage (cp1252), and a single CJK or emoji character in a
        # reply then raises UnicodeEncodeError inside _write -- which used to
        # escape the handler's except and take the whole server process down,
        # ending the client's session. Reconfigure before the first read, and
        # treat a stream that cannot be reconfigured as fatal rather than
        # silently corrupting every non-ASCII reply.
        for stream, mode in ((sys.stdin, "r"), (sys.stdout, "w")):
            try:
                if stream is not None and hasattr(stream, "reconfigure"):
                    stream.reconfigure(encoding="utf-8", errors="strict")
            except Exception:
                pass
        for line in sys.stdin:
            line = line.strip()
            if not line:
                continue
            try:
                message = json.loads(line)
            except json.JSONDecodeError as exc:
                self._write(self._error(None, -32700, f"parse error: {exc}"))
                continue
            if not isinstance(message, dict):
                self._write(self._error(None, -32700, "message must be a JSON object"))
                continue
            try:
                response = self.handle(message)
                if response is not None:
                    self._write(response)
            except Exception as exc:  # never let one bad message kill the server
                # The reply itself can fail to encode, so this second write is
                # the last thing standing between us and a dead process. It is
                # ASCII-only by construction (the class name is), and a failure
                # here is genuinely unrecoverable, so it is allowed to escape.
                self._write(self._error(message.get("id"), -32603, f"internal error: {exc}"))
        return 0

    @staticmethod
    def _write(message: dict[str, Any]) -> None:
        # ensure_ascii=False keeps replies readable, which only works because
        # serve() put stdout into UTF-8. The fallback covers a stream that has
        # no reconfigure at all (a plain file, a test double): escaping the
        # non-ASCII characters is far better than dying on them.
        text = json.dumps(message, ensure_ascii=False)
        try:
            sys.stdout.write(text + "\n")
        except UnicodeEncodeError:
            sys.stdout.write(json.dumps(message, ensure_ascii=True) + "\n")
        sys.stdout.flush()


def main() -> int:
    return McpServer().serve()


if __name__ == "__main__":
    raise SystemExit(main())
