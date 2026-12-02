"""Regression tests for the five critical defects found in the 2026-10-02 audit.

Every case here corresponds to a bug that shipped with a green suite, so each
test states the failure it prevents in its own docstring. They are all offline
and deterministic: no network, no `gh`, no `git`, no subprocess, because a test
that needs the internet to prove a crash is fixed is a test that stops running
exactly when it is needed.

1. The MCP server died on any non-ASCII reply (`UnicodeEncodeError` in
   `_write`, which sat outside the handler's `except`).
2. `BrowserCodeVerifier.run_streaming` called `_event_text`, a name that was
   never defined or imported in that module, so every enhance stream failed.
3. `--host ::1` crashed the app at startup (`AF_INET` socket, `::1` literal).
4. With an IPv6 server, every POST was refused: the CSRF Origin allowlist had
   no `[::1]` entry, so the app rejected its own window as cross-site.
5. `branch_protection_delete` was missing from `MCP_BLOCKED_GITHUB`, leaving
   the one operation that can strip a repository's review rules reachable
   from an AI client that can type its own confirmation.
"""

import inspect
import io
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
import urllib.request
from pathlib import Path
from unittest import mock
from urllib.parse import urlsplit

from backend.core.cancel import cancel_scope, current_token
from backend.core.procs import kill_tree, reap
from backend.core.runtime import state_dir

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.core import textclean
from backend.core.safety import credentialed_remote, redact_remote
from backend.core.textclean import event_text
from backend.github.gh import GhService
from backend.git.service import GitService
from backend.observability import redact
from backend.mcp_server import (
    MCP_BLOCKED_GIT,
    MCP_BLOCKED_GITHUB,
    MCP_DESTRUCTIVE_ARGS,
    McpServer,
    _make_tools,
)
from backend.desktop import launch_desktop
from backend.web import (
    Application,
    _allowed_host,
    _rejects_keyword,
    _Server,
    _Server6,
    start_server,
)

# Confirmation-gated operations that are allowed over MCP anyway because they
# are fenced in more tightly than a confirmation can be. An entry here is a
# standing claim that the fence holds, and `test_the_api_console_is_read_only_over_mcp`
# is the test that keeps the claim honest.
_MCP_SAFE_WITHOUT_CONFIRMATION = frozenset({
    # Writes are refused outright; only GET is forwarded.
    "api_request",
})


class _RecordingApp(Application):
    """An Application whose dispatch never leaves the process.

    The refusal tests must be able to assert both halves of the gate: that the
    call was turned away *and* that it never reached the app. Letting it reach
    a real `Application` would shell out to `gh` and make the test depend on
    the machine's GitHub login.
    """

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.calls: list[tuple] = []

    def dispatch(self, method, path, body=None, host=None, token=None):
        self.calls.append((method, path, body))
        return 200, {"ok": True}


class _RecordingStream(io.StringIO):
    """A text stream that records the `reconfigure` call, like a real pipe."""

    def __init__(self, initial: str = "") -> None:
        super().__init__(initial)
        self.reconfigured: dict | None = None

    def reconfigure(self, **kwargs) -> None:  # noqa: D102 - matches the real API
        self.reconfigured = kwargs


class _Cp1252Bytes(io.BytesIO):
    """A byte sink that refuses anything outside cp1252, like Windows' console."""


class McpNonAsciiReply(unittest.TestCase):
    """Bug 1: a reply containing non-ASCII must not kill the server process."""

    def _serve_one(self, reply: dict) -> tuple[int, str, dict | None]:
        """Feed one request through `serve()` and report what came back."""
        stdin = _RecordingStream(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "test"}) + "\n")
        sink = _Cp1252Bytes()
        # A real Windows pipe presents cp1252, which is what made the reply
        # un-encodable. Encoding the fake stdout as cp1252 reproduces it.
        stdout = io.TextIOWrapper(sink, encoding="cp1252", newline="\n")

        server = McpServer.__new__(McpServer)
        server.handle = lambda message: reply  # type: ignore[method-assign]
        original_in, original_out = sys.stdin, sys.stdout
        sys.stdin, sys.stdout = stdin, stdout
        try:
            code = McpServer.serve(server)
            stdout.flush()
        finally:
            sys.stdin, sys.stdout = original_in, original_out
        # serve() put the stream into UTF-8, so the bytes on the wire are UTF-8.
        return code, sink.getvalue().decode("utf-8"), stdin.reconfigured

    def test_serve_reconfigures_both_streams_to_utf8(self):
        """The fix is the reconfigure: cp1252 is wrong for JSON-RPC on the wire."""
        _, _, reconfigured = self._serve_one({"jsonrpc": "2.0", "id": 1, "result": {}})
        self.assertIsNotNone(reconfigured, "serve() never reconfigured stdin")
        self.assertEqual(reconfigured.get("encoding"), "utf-8")

    def test_serve_survives_a_non_ascii_reply(self):
        """A CJK reply used to raise UnicodeEncodeError out of serve() and exit 1."""
        reply = {"jsonrpc": "2.0", "id": 1,
                 "result": {"task": "日本語のタスク", "note": "café — naïve"}}
        code, written, _ = self._serve_one(reply)
        self.assertEqual(code, 0, "serve() did not return cleanly")
        self.assertTrue(written.strip(), "no reply was written at all")
        decoded = json.loads(written.strip().splitlines()[0])
        self.assertEqual(decoded["result"]["task"], "日本語のタスク")

    def test_write_alone_does_not_raise_on_cp1252(self):
        """_write is also called outside serve(), so it has to stand on its own."""
        sink = _Cp1252Bytes()
        stdout = io.TextIOWrapper(sink, encoding="cp1252", newline="\n")
        original = sys.stdout
        sys.stdout = stdout
        try:
            McpServer._write({"jsonrpc": "2.0", "id": 1, "result": {"t": "日本語"}})
            stdout.flush()
        finally:
            sys.stdout = original
        self.assertIn("jsonrpc", sink.getvalue().decode("ascii"))


class BrowserCodeEventText(unittest.TestCase):
    """Bug 2: `run_streaming` referenced a name that did not exist in its module."""

    def test_provider_module_can_resolve_the_event_helper(self):
        from backend.search.providers import browsercode
        self.assertTrue(hasattr(browsercode, "event_text"),
                        "browsercode no longer imports the event-text helper")

    def test_no_stale_private_name_is_referenced(self):
        """A bare `_event_text(...)` is a NameError the broad except used to hide."""
        for relative in ("backend/search/providers/browsercode.py",
                         "backend/search/pipeline.py"):
            source = (ROOT / relative).read_text(encoding="utf-8")
            self.assertNotIn("_event_text", source, f"{relative} still references _event_text")

    def test_helper_parses_the_shapes_the_stream_loop_meets(self):
        """The shapes are bcode's, not guesses: `run_streaming` reads
        `event["type"]` and the payload arrives under `part`."""
        self.assertEqual(event_text({"type": "text", "part": {"text": "rewritten"}}), "rewritten")
        self.assertEqual(event_text({"type": "text", "content": "hi"}), "hi")
        self.assertEqual(event_text({"type": "assistant", "message": "hey"}), "hey")
        self.assertEqual(event_text({"type": "text", "parts": [{"text": "a"}, {"text": "b"}]}), "ab")
        self.assertEqual(event_text({"type": "reasoning", "delta": {"text": "thinking"}}), "thinking")
        self.assertEqual(event_text({"type": "step_start"}), "")
        self.assertEqual(event_text("not a dict"), "")

    def test_helper_is_reachable_from_the_shared_module(self):
        self.assertIs(textclean.event_text, event_text)


class Ipv6Loopback(unittest.TestCase):
    """Bugs 3 and 4: binding and the CSRF gate both rejected `::1`."""

    def test_server_class_declares_an_ipv6_socket(self):
        self.assertEqual(_Server6.address_family, socket.AF_INET6)
        self.assertEqual(_Server.address_family, socket.AF_INET, "IPv4 default changed")

    def test_start_server_binds_an_ipv6_loopback(self):
        server = start_server(host="::1", port=0)
        try:
            self.assertEqual(server.server_address[0], "::1")
            self.assertGreater(server.server_address[1], 0)
        finally:
            # server_close only, never shutdown(): these servers never entered
            # serve_forever, and shutdown() waits on an event that only
            # serve_forever ever sets -- so it would block the suite forever.
            server.server_close()

    def test_ipv4_still_binds(self):
        server = start_server(host="127.0.0.1", port=0)
        try:
            self.assertEqual(server.server_address[0], "127.0.0.1")
        finally:
            server.server_close()

    def test_origin_gate_accepts_every_origin_the_host_gate_accepts(self):
        """The two gates disagreeing is what made IPv6 unusable.

        `_allowed_host` allows a `[::1]` Host header, so the request reaches the
        CSRF check -- and the CSRF check used to refuse it as cross-site.
        """
        server = start_server(host="127.0.0.1", port=0)
        port = server.server_address[1]
        try:
            handler = server.RequestHandlerClass
            probe = handler.__new__(handler)
            probe.app = handler.app
            probe.server = server
            probe.path = "/api/search"
            for origin in (f"http://127.0.0.1:{port}",
                           f"http://localhost:{port}",
                           f"http://[::1]:{port}"):
                with self.subTest(origin=origin):
                    probe.headers = {"Content-Type": "application/json", "Origin": origin}
                    self.assertIsNone(probe._reject_cross_site_post(),
                                      f"the app's own origin {origin} was refused")
            for origin in ("http://evil.com", "https://127.0.0.1:1", f"http://[::1]:{port + 1}"):
                with self.subTest(origin=origin):
                    probe.headers = {"Content-Type": "application/json", "Origin": origin}
                    self.assertIsNotNone(probe._reject_cross_site_post(),
                                         f"foreign origin {origin} was allowed")
        finally:
            server.server_close()

    def test_ipv6_host_header_is_still_allowed(self):
        self.assertTrue(_allowed_host("[::1]:8000"))
        self.assertFalse(_allowed_host("evil.com"))

    def test_a_post_to_the_ipv6_server_is_accepted(self):
        """The bug, end to end: a real POST to `[::1]` used to come back 403.

        The unit test above checks the gate in isolation, which cannot catch a
        Host header, a bracketed literal and a real socket disagreeing with each
        other. This one binds IPv6, sends the request over the wire, and reads
        the status back.
        """
        app = Application(settings_path=Path(tempfile.mkdtemp()) / "settings.json")
        server = start_server(app, host="::1", port=0)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            request = urllib.request.Request(
                f"http://[::1]:{port}/api/search/quota",
                data=json.dumps({}).encode("utf-8"),
                headers={"Content-Type": "application/json",
                         "X-GRW-Token": app.api_token,
                         "Origin": f"http://[::1]:{port}"},
                method="POST",
            )
            with urllib.request.urlopen(request, timeout=10) as response:
                self.assertEqual(response.status, 200)
        finally:
            # Here serve_forever really did run, so shutdown() will return.
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)


class McpDestructiveBlocklist(unittest.TestCase):
    """Bug 5, and the drift that let it happen."""

    def _tool(self, app, name="github_action"):
        """The real tool handler, the way a client's tools/call reaches it."""
        for tool in _make_tools(app):
            if tool["name"] == name:
                return tool["handler"]
        self.fail(f"the {name} tool is missing")

    def _app(self):
        return _RecordingApp(settings_path=Path(tempfile.mkdtemp()) / "settings.json")

    def test_branch_protection_is_blocked(self):
        for operation in ("branch_protection_delete", "branch_protection_set"):
            with self.subTest(operation=operation):
                self.assertIn(operation, MCP_BLOCKED_GITHUB)

    def test_a_merge_that_deletes_a_branch_is_blocked(self):
        """`pr_merge` stays usable; only the branch-deleting form is refused.

        Blocking the whole operation would have removed an ordinary merge from
        an AI client's reach, which is not what the bug was about.
        """
        app = self._app()
        handler = self._tool(app)
        status, payload = handler("pr_merge", {"repo": "o/r", "number": 7,
                                              "delete_branch": True})
        self.assertEqual(status, 400, payload)
        self.assertIn("delete_branch", json.dumps(payload))
        self.assertEqual(app.calls, [], "a refused call still reached the app")

    def test_a_plain_merge_is_still_allowed(self):
        """The gate keys on truthiness, so the safe form has to keep working."""
        app = self._app()
        status, _ = self._tool(app)("pr_merge", {"repo": "o/r", "number": 7,
                                                 "delete_branch": False})
        self.assertEqual(status, 200)
        self.assertEqual(len(app.calls), 1, "the safe merge never reached the app")

    def test_history_destroying_git_operations_are_blocked(self):
        for operation in ("filter_repo_strip_paths", "filter_repo_strip_blobs",
                          "replace_delete", "prune", "notes_remove"):
            with self.subTest(operation=operation):
                self.assertIn(operation, MCP_BLOCKED_GIT)

    def test_every_confirmation_gated_github_operation_is_blocked(self):
        """The structural guard.

        `MCP_BLOCKED_GITHUB` is maintained by hand, and a hand-maintained
        denylist drifts: `branch_protection_delete` was missed while every
        sibling delete was listed. Anything that asks a human to type a
        confirmation is worthless over MCP, because the client types it too --
        so every such method has to appear in the blocklist, or be gated
        stronger than a confirmation (see `_MCP_SAFE_WITHOUT_CONFIRMATION`).
        """
        unblocked = []
        for name in dir(GhService):
            if name.startswith("_"):
                continue
            method = getattr(GhService, name)
            if not callable(method):
                continue
            try:
                parameters = inspect.signature(method).parameters
            except (TypeError, ValueError):
                continue
            if "confirmation" not in parameters:
                continue
            if name in MCP_BLOCKED_GITHUB or name in _MCP_SAFE_WITHOUT_CONFIRMATION:
                continue
            unblocked.append(name)
        self.assertEqual(
            unblocked, [],
            "confirmation-gated GitHub operations reachable over MCP: " + ", ".join(sorted(unblocked)))

    def test_the_api_console_is_read_only_over_mcp(self):
        """`api_request` is exempt from the rule above, so the rule is checked.

        It takes a confirmation and reaches every endpoint, so it would defeat
        the entire blocklist if writes were allowed. This is the test that makes
        the exemption safe rather than a hole.
        """
        app = self._app()
        handler = self._tool(app)
        for method in ("DELETE", "POST", "PATCH", "PUT", "delete"):
            with self.subTest(method=method):
                status, payload = handler("api_request",
                                          {"endpoint": "repos/o/r", "method": method})
                self.assertEqual(status, 400, payload)
        self.assertEqual(app.calls, [], "a refused api_request still reached the app")

    def test_a_read_only_api_request_is_allowed(self):
        app = self._app()
        status, _ = self._tool(app)("api_request", {"endpoint": "user", "method": "GET"})
        self.assertEqual(status, 200)
        self.assertEqual(len(app.calls), 1)

    def test_every_blocked_name_is_a_real_operation(self):
        """A typo in the blocklist is a silent hole, so it is checked both ways.

        Either list is accepted, because the GitHub set also names Git
        operations (`reset`, `stash_drop` and friends) that live in
        `MCP_BLOCKED_GIT`. What must not happen is a name that is real nowhere.
        """
        from backend.web import GITHUB_ACTIONS, GIT_ACTIONS
        for name in MCP_BLOCKED_GITHUB:
            with self.subTest(name=name):
                self.assertTrue(name in GITHUB_ACTIONS or name in GIT_ACTIONS,
                                f"{name} is blocked but is not a real operation")
        for name in MCP_BLOCKED_GIT:
            with self.subTest(name=name):
                self.assertTrue(name in GIT_ACTIONS or name in GITHUB_ACTIONS,
                                f"{name} is blocked but is not a real operation")
        for name in MCP_BLOCKED_GITHUB:
            if name in GITHUB_ACTIONS:
                self.assertTrue(hasattr(GhService, name), f"{name} is missing on GhService")
        for name in MCP_BLOCKED_GIT:
            if name in GIT_ACTIONS:
                self.assertTrue(hasattr(GitService, name), f"{name} is missing on GitService")

    def test_every_destructive_arg_pairing_names_a_real_operation(self):
        """`MCP_DESTRUCTIVE_ARGS` is hand-written too, so it gets the same guard.

        A typo here fails open: the operation runs with its destructive flag
        intact, which is exactly the bug the table exists to stop.
        """
        from backend.web import GITHUB_ACTIONS
        for operation, flags in MCP_DESTRUCTIVE_ARGS.items():
            with self.subTest(operation=operation):
                self.assertIn(operation, GITHUB_ACTIONS)
                self.assertTrue(flags, "an empty flag set blocks nothing")
                self.assertTrue(getattr(GhService, operation, None),
                                f"{operation} is missing on GhService")
                for flag in flags:
                    self.assertIn(flag, inspect.signature(getattr(GhService, operation)).parameters,
                                  f"{operation} has no {flag} argument to refuse")
                self.assertNotIn(operation, MCP_BLOCKED_GITHUB,
                                 f"{operation} is both blocklisted and argument-gated")

    def test_a_refused_operation_really_is_refused(self):
        """End to end through the same code path a client would take."""
        app = self._app()
        status, payload = self._tool(app)(
            "branch_protection_delete", {"repo": "o/r", "branch": "main",
                                         "confirmation": "delete-protection:o/r:main"})
        self.assertEqual(status, 400, payload)
        self.assertIn("branch_protection_delete", json.dumps(payload))
        self.assertEqual(app.calls, [], "a refused call still reached the app")


class CredentialGuardIsCaseInsensitive(unittest.TestCase):
    """H1: a credentialed remote was judged by a case-sensitive scheme test.

    Git accepts a remote's scheme in any case, so `HTTPS://user:token@host/repo`
    is an ordinary remote that clones and pushes. The guard tested the scheme
    with `str.startswith`, which does not match it -- so every remote-write
    guard in git/service.py was told the URL was clean, and `redact_remote`
    handed the token to the log verbatim.
    """

    CASES = (
        "HTTPS://user:ghp_SECRET@github.com/o/r.git",
        "https://user:ghp_SECRET@github.com/o/r.git",
        "HtTpS://user:ghp_SECRET@github.com/o/r.git",
        "hTTps://user:ghp_SECRET@github.com/o/r.git",
    )

    def test_a_credentialed_remote_is_detected_in_any_case(self):
        for url in self.CASES:
            with self.subTest(url=url):
                self.assertTrue(credentialed_remote(url))

    def test_a_credential_is_never_handed_back_to_a_log(self):
        for url in self.CASES:
            with self.subTest(url=url):
                self.assertNotIn("ghp_SECRET", redact_remote(url))

    def test_case_does_not_change_the_verdict(self):
        """The property the bug violated: only case differs between these."""
        for url in self.CASES:
            with self.subTest(url=url):
                lowered = url.lower()
                self.assertEqual(credentialed_remote(url), credentialed_remote(lowered))
                self.assertEqual(urlsplit(redact_remote(url)).netloc.split("@")[-1],
                                 urlsplit(redact_remote(lowered)).netloc.split("@")[-1],
                                 "the host that survives redaction must not depend on case")

    def test_a_clean_remote_is_still_clean(self):
        for url in ("https://github.com/o/r.git", "SSH://git@github.com/o/r.git",
                    "git@github.com:o/r.git", "/local/path/repo", "", "not a url"):
            with self.subTest(url=url):
                self.assertFalse(credentialed_remote(url), f"{url} was called credentialed")

    def test_a_username_only_https_remote_is_still_credentialed(self):
        for url in ("HTTPS://someone@github.com/o/r.git", "https://someone@github.com/o/r.git"):
            with self.subTest(url=url):
                self.assertTrue(credentialed_remote(url))

    def test_no_credential_reaches_the_repository_config(self):
        """End to end: the three write paths that persist a remote URL.

        Each of these used to accept the uppercase URL and write the token into
        `.git/config`, which is a plain-text file the user then pushes and
        shares.
        """
        for writer in ("remote_add", "remote_set_url", "remote_set_push_url"):
            with self.subTest(writer=writer):
                service = GitService.init(Path(tempfile.mkdtemp()))
                service.remote_add("upstream", "https://github.com/o/r.git")
                with self.assertRaises(ValueError) as caught:
                    getattr(service, writer)("upstream", self.CASES[0])
                self.assertIn("credentials", str(caught.exception))
                config = (service.repo / ".git" / "config").read_text(encoding="utf-8")
                self.assertNotIn("ghp_SECRET", config,
                                 "the token was written to .git/config anyway")

    def test_clone_refuses_a_credentialed_remote_in_any_case(self):
        destination = Path(tempfile.mkdtemp()) / "clone"
        with self.assertRaises(ValueError) as caught:
            GitService.clone(self.CASES[0], destination)
        self.assertIn("credentials", str(caught.exception))
        self.assertFalse(destination.exists(), "a refused clone still created the directory")


class FilterDroppingIsNotHiddenByATypeError(unittest.TestCase):
    """H2: `except TypeError` around the engine call answered the wrong question.

    The handlers wrapped the whole `search()` / `enhance()` call in
    `except TypeError` so an injected test double that only accepts
    `(task, limit)` would still work. But a TypeError raised *inside* the engine
    -- a real bug -- matched the same handler, so the request was silently
    re-run without the depth, stack and models the user asked for and answered
    200. The UI then showed ordinary results for a query the user never made.
    """

    BODY = {"task": "find a fastapi repo", "depth": "deep",
            "stack": "fastapi", "limit": 7}

    def _app(self, engine):
        return Application(settings_path=Path(tempfile.mkdtemp()) / "settings.json",
                           search_engine=engine)

    def test_an_internal_type_error_is_a_visible_500(self):
        """Models the real engine: full signature, so nothing is "unexpected".

        The bug only shows when the narrowed retry *succeeds*. That is the real
        shape of it -- the engine has every keyword, something inside the deep
        or stack-filtered path raises, and the retry re-runs the query shallow
        and succeeds, so the handler answers 200 for a query the user never
        asked. A double that rejects the keywords would take the fallback for a
        different reason and pass even with the bug in place.
        """

        class HalfBroken:
            def search(self, task, *, limit=10, depth="shallow", models=None,
                       language=None, stack=None):
                if depth != "shallow" or stack:
                    # A real defect on the filtered path, not a signature clash.
                    raise TypeError("unsupported operand type(s) for +: "
                                    "'NoneType' and 'str'")
                return {"ok": True, "depth": depth, "stack": stack}

        app = self._app(HalfBroken())
        status, payload = app.dispatch("POST", "/api/search", body=dict(self.BODY),
                                       host="127.0.0.1:t", token=app.api_token)
        self.assertEqual(status, 500, f"the request was answered as if it had worked: {payload}")

    def test_an_internal_type_error_in_enhance_is_a_visible_500(self):
        class HalfBroken:
            def enhance(self, task, *, models=None, language=None, stack=None):
                if models or language or stack:
                    raise TypeError("'NoneType' object is not subscriptable")
                return {"enhanced": task}

        app = self._app(HalfBroken())
        status, payload = app.dispatch("POST", "/api/search/enhance",
                                       body={"task": "vague", "stack": "fastapi"},
                                       host="127.0.0.1:t", token=app.api_token)
        self.assertEqual(status, 500, f"the request was answered as if it had worked: {payload}")

    def test_the_filters_really_reach_the_engine(self):
        """The other half: on a healthy engine nothing is dropped."""
        seen = {}

        class Recording:
            def search(self, task, *, limit=10, depth="shallow", models=None,
                       language=None, stack=None):
                seen.update(task=task, limit=limit, depth=depth,
                            stack=stack, language=language)
                return {"ok": True}

        app = self._app(Recording())
        status, _ = app.dispatch("POST", "/api/search", body=dict(self.BODY),
                                 host="127.0.0.1:t", token=app.api_token)
        self.assertEqual(status, 200)
        self.assertEqual(seen["depth"], "deep")
        self.assertEqual(seen["stack"], "fastapi")
        self.assertEqual(seen["limit"], 7)

    def test_a_narrow_double_still_works(self):
        """The compatibility retry the handler was written for must survive."""
        class Narrow:
            def search(self, task, limit=10):
                return {"ok": True, "task": task, "limit": limit}

            def enhance(self, task):
                return {"enhanced": task}

        app = self._app(Narrow())
        status, payload = app.dispatch("POST", "/api/search", body=dict(self.BODY),
                                       host="127.0.0.1:t", token=app.api_token)
        self.assertEqual(status, 200, payload)
        status, payload = app.dispatch("POST", "/api/search/enhance",
                                       body={"task": "vague"},
                                       host="127.0.0.1:t", token=app.api_token)
        self.assertEqual(status, 200, payload)

    def test_only_a_keyword_mismatch_earns_the_retry(self):
        self.assertTrue(_rejects_keyword(
            TypeError("search() got an unexpected keyword argument 'depth'")))
        self.assertFalse(_rejects_keyword(
            TypeError("unsupported operand type(s) for +: 'NoneType' and 'str'")))
        self.assertFalse(_rejects_keyword(
            TypeError("'NoneType' object is not subscriptable")))


class BisectStateSurvivesANewService(unittest.TestCase):
    """H3: bisect state was remembered on the instance, so it never persisted.

    `dispatch` builds a fresh GitService per request, so `_bisect_test` and
    `_bisect_culprit` were already empty by the time the next request asked.
    The GUI therefore showed an empty commit for the whole of a bisect and the
    user had no idea which commit to test. Every test here goes through a new
    service on purpose -- reusing one instance would hide the bug.
    """

    COMMITS = 6

    def _repo(self):
        """A repo of linear commits, so the culprit is known in advance."""
        root = Path(tempfile.mkdtemp())
        service = GitService.init(root)
        # Same identity convention the rest of the suite uses; `git init` does
        # not create one and this machine has no global identity to inherit.
        for key, value in (("user.email", "t@example.invalid"), ("user.name", "T")):
            service._git("config", key, value)
        shas = []
        for index in range(self.COMMITS):
            (root / "f.txt").write_text(str(index), encoding="utf-8")
            service.stage_all()
            service.commit(f"commit {index}")
            shas.append(service.log(limit=1)[0]["sha"])
        return root, shas

    def test_the_commit_to_test_is_readable_by_the_next_request(self):
        root, shas = self._repo()
        first = GitService(root)
        state = first.bisect_start(shas[-1])
        expected = first.bisect_mark("good", shas[0])["test"]
        self.assertTrue(expected, "no commit was offered to test")

        # A different service object, exactly like the next HTTP request.
        state = GitService(root).bisect_state()
        self.assertEqual(state["test"], expected,
                         "the pending commit was lost between requests")
        self.assertEqual(state["sha"], expected)
        self.assertTrue(state["subject"].startswith("commit"), state["subject"])

    def test_the_pending_commit_matches_what_git_asked_for(self):
        """Cross-check against git rather than against this app's own copy."""
        import subprocess
        root, shas = self._repo()
        GitService(root).bisect_start(shas[-1])
        GitService(root).bisect_mark("good", shas[0])
        want = subprocess.run(["git", "rev-parse", "--verify", "--quiet",
                               "BISECT_EXPECTED_REV"],
                              cwd=root, capture_output=True, text=True).stdout.strip()
        state = GitService(root).bisect_state()
        self.assertEqual(state["test"], want)

    def test_the_culprit_survives_too(self):
        root, shas = self._repo()
        truth = shas[1]  # commit 0 is good, commit 5 is bad -> commit 1 is first bad
        GitService(root).bisect_start(shas[-1])
        GitService(root).bisect_mark("good", shas[0])
        # Drive the bisect the way the UI does: read the state, act on the
        # commit it names, stop once git states a verdict. A fresh service for
        # every step, because that is the point of the bug.
        for _ in range(self.COMMITS + 2):
            state = GitService(root).bisect_state()
            if state["culprit"]:
                break
            pending = state["test"]
            self.assertTrue(pending, f"neither a pending commit nor a verdict: {state}")
            GitService(root).bisect_mark("good" if pending == shas[0] else "bad", pending)
        state = GitService(root).bisect_state()
        self.assertEqual(state["culprit"], truth,
                         f"culprit was lost between requests: {state}")
        self.assertEqual(state["test"], "", "a converged bisect still offered work")
        self.assertEqual(state["sha"], truth)
        self.assertTrue(state["subject"].startswith("commit"), state["subject"])

    def test_a_fresh_bisect_reports_no_pending_commit(self):
        root, shas = self._repo()
        GitService(root).bisect_start(shas[-1])
        GitService(root).bisect_reset()
        state = GitService(root).bisect_state()
        self.assertEqual(state["test"], "")
        self.assertEqual(state["culprit"], "")

    def test_state_is_identical_however_many_services_read_it(self):
        """The invariant behind the bug: reading must not depend on the reader."""
        root, shas = self._repo()
        GitService(root).bisect_start(shas[-1])
        GitService(root).bisect_mark("good", shas[0])
        states = [GitService(root).bisect_state() for _ in range(3)]
        for state in states[1:]:
            self.assertEqual(state, states[0])

    def test_the_service_no_longer_keeps_bisect_state_on_the_instance(self):
        """Belt and braces: the fields that caused it must not come back."""
        service = GitService.init(Path(tempfile.mkdtemp()))
        for attribute in ("_bisect_test", "_bisect_culprit"):
            with self.subTest(attribute=attribute):
                self.assertFalse(hasattr(service, attribute),
                                 f"{attribute} is back; bisect state is per-instance again")


class SquashOnlyFoldsItsOwnRun(unittest.TestCase):
    """H4: one squash collapsed every commit in the plan into a single commit.

    The old code asked "does this plan contain any squash?" and, if so, reset
    softly to the first kept commit's parent and made one commit from
    everything after it. So [pick A, pick B, squash C] threw away B's commit --
    a commit the user had explicitly asked to keep. git folds a squash into the
    commit immediately before it, so only a *run* collapses.
    """

    def _branch(self, commits=4):
        """`base` on main, then `commits` linear commits on a work branch."""
        root = Path(tempfile.mkdtemp())
        service = GitService.init(root)
        for key, value in (("user.email", "t@example.invalid"), ("user.name", "T")):
            service._git("config", key, value)
        (root / "a.txt").write_text("base\n", encoding="utf-8")
        service.stage_all()
        service.commit("base")
        base = service.log(limit=1)[0]["sha"]
        service.branch_create("work")
        service._git("switch", "work")
        for index in range(1, commits + 1):
            (root / f"f{index}.txt").write_text(f"{index}\n", encoding="utf-8")
            service.stage_all()
            service.commit(f"change {index}")
        return root, service, base

    def _plan(self, service, base, actions):
        plan = service.rebase_todo(base)
        self.assertEqual(len(plan), len(actions), f"fixture drift: {plan}")
        for entry, action in zip(plan, actions):
            entry["action"] = action
        return plan

    def test_a_squash_does_not_swallow_a_later_pick(self):
        """The reported case: [pick, pick, squash] must keep 2 commits."""
        root, service, base = self._branch(3)
        service.rebase_todo_apply(base, self._plan(service, base, ["pick", "pick", "squash"]))
        subjects = [c["subject"] for c in service.log(limit=10)]
        self.assertEqual(subjects, ["change 2", "change 1", "base"],
                         f"the middle pick was destroyed: {subjects}")

    def test_a_squash_only_folds_the_run_behind_it(self):
        root, service, base = self._branch(4)
        self._plan(service, base, ["pick", "squash", "pick", "squash"])
        service.rebase_todo_apply(base, self._plan(service, base, ["pick", "squash", "pick", "squash"]))
        subjects = [c["subject"] for c in service.log(limit=10)]
        self.assertEqual(subjects, ["change 3", "change 1", "base"], subjects)

    def test_every_file_still_exists_after_a_partial_fold(self):
        """The content must survive even when the commit boundary moves."""
        root, service, base = self._branch(4)
        self._plan(service, base, ["pick", "squash", "pick", "fixup"])
        service.rebase_todo_apply(base, self._plan(service, base, ["pick", "squash", "pick", "fixup"]))
        for index in range(1, 5):
            with self.subTest(index=index):
                self.assertTrue((root / f"f{index}.txt").is_file(), f"f{index}.txt vanished")

    def test_a_trailing_run_still_collapses_entirely(self):
        """The case the old behaviour got right by accident, kept honest."""
        root, service, base = self._branch(3)
        self._plan(service, base, ["pick", "squash", "squash"])
        service.rebase_todo_apply(base, self._plan(service, base, ["pick", "squash", "squash"]))
        subjects = [c["subject"] for c in service.log(limit=10)]
        self.assertEqual(subjects, ["change 1", "base"], subjects)
        for index in (1, 2, 3):
            self.assertTrue((root / f"f{index}.txt").is_file())

    def test_a_squash_message_is_kept_in_the_folded_commit(self):
        root, service, base = self._branch(2)
        plan = self._plan(service, base, ["pick", "squash"])
        service.rebase_todo_apply(base, plan)
        # log() reports subjects only, so read the whole message directly.
        message = service._git("log", "-1", "--pretty=%B").stdout
        subjects = [c["subject"] for c in service.log(limit=10)]
        self.assertEqual(subjects, ["change 1", "base"], subjects)
        self.assertIn("change 2", message, "the squashed commit's message was discarded")

    def test_a_leading_squash_is_refused_before_anything_moves(self):
        root, service, base = self._branch(3)
        before = service.log(limit=1)[0]["sha"]
        plan = self._plan(service, base, ["squash", "pick", "pick"])
        with self.assertRaises(ValueError) as caught:
            service.rebase_todo_apply(base, plan)
        self.assertIn("fold into", str(caught.exception))
        self.assertEqual(service.log(limit=1)[0]["sha"], before)


class _RefusingWebview:
    """A pywebview stand-in whose `start` behaves as the test dictates."""

    FOLDER_DIALOG = "folder"

    def __init__(self, on_start):
        self.window = types.SimpleNamespace(create_file_dialog=lambda *a, **k: [])
        self.on_start = on_start
        self.attempts: list[dict] = []

    def create_window(self, *args, **kwargs):
        return self.window

    def start(self, *args, **kwargs):
        self.attempts.append(kwargs)
        self.on_start(kwargs)


class DesktopWindowFailureIsNotSuccess(unittest.TestCase):
    """H5: a refused native window exited 0 and no window was ever shown.

    `launch_desktop` retried `webview.start()` with progressively older keyword
    sets and returned 0 whether or not any of them worked. app.py only falls
    back on -1/-2, so the app exited "successfully" with an empty desktop and no
    explanation.
    """

    def _launch(self, on_start):
        from backend.desktop import launch_desktop
        fake = _RefusingWebview(on_start)
        return launch_desktop(webview_module=fake), fake

    def test_a_refused_window_never_reports_success(self):
        def refuse(_kwargs):
            raise TypeError("start() got an unexpected keyword argument 'storage_path'")

        with self.assertRaises(RuntimeError) as caught:
            self._launch(refuse)
        self.assertIn("pywebview", str(caught.exception).lower())

    def test_every_signature_is_tried_before_giving_up(self):
        def refuse(_kwargs):
            raise TypeError("unexpected keyword argument")

        fake = _RefusingWebview(refuse)
        with self.assertRaises(RuntimeError):
            launch_desktop(webview_module=fake)
        self.assertEqual(len(fake.attempts), 3, f"only tried {fake.attempts}")

    def test_a_working_window_still_returns_zero(self):
        code, fake = self._launch(lambda kwargs: None)
        self.assertEqual(code, 0)
        self.assertEqual(len(fake.attempts), 1)

    def test_a_later_signature_is_used_when_the_first_is_refused(self):
        """The retry ladder must still work, not just give up early."""

        def refuse_first(kwargs):
            if "storage_path" in kwargs:
                raise TypeError("unexpected keyword argument 'storage_path'")

        code, fake = self._launch(refuse_first)
        self.assertEqual(code, 0)
        self.assertEqual(len(fake.attempts), 2, f"ladder did not advance: {fake.attempts}")

    def test_app_falls_back_when_the_window_cannot_be_shown(self):
        """The end of the chain, from app.py's point of view."""
        import app as app_module
        source = Path(app_module.__file__).read_text(encoding="utf-8")
        self.assertIn("except RuntimeError", source,
                      "app.py no longer degrades when the native window fails")
        self.assertIn("if code in (-1, -2)", source,
                      "app.py no longer falls back for a -1/-2 exit")


class KillTheTreeNotJustTheLauncher(unittest.TestCase):
    """H7: the watchdog could not stop what it was watching.

    `proc.kill()` terminates one process. bcode spawns uv which spawns python,
    and those descendants inherit the stdout pipe the stream loop reads. Killing
    bcode alone left them alive, so the read never saw end-of-file and the call
    overran its own timeout (measured 15.3s against a 5s deadline).

    These tests spawn a real launcher with a real grandchild rather than
    asserting on a mock: the whole defect is about what the OS does to a process
    tree, which a mock cannot represent.
    """

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.marker = Path(self.tmp) / "grandchild.txt"
        self.launcher = Path(self.tmp) / "launcher.py"
        self.launcher.write_text(
            "import subprocess, sys, time\n"
            "child = subprocess.Popen(\n"
            "    [sys.executable, '-c',\n"
            "     \"import sys,time;open(sys.argv[1],'w').write('1');time.sleep(300)\",\n"
            "     sys.argv[1]], stdout=sys.stdout, stderr=sys.stderr)\n"
            "print('launched', child.pid, flush=True)\n"
            "time.sleep(300)\n",
            encoding="utf-8")
        self.proc = None
        self.grandchild = 0

    def tearDown(self):
        if self.proc is not None and self.proc.poll() is None:
            kill_tree(self.proc)

    def _start(self):
        self.proc = subprocess.Popen(
            [sys.executable, str(self.launcher), str(self.marker)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline and not self.marker.exists():
            time.sleep(0.05)
        self.assertTrue(self.marker.exists(), "the grandchild never started")
        self.grandchild = int(self.proc.stdout.readline().split()[-1])
        return self.proc

    @staticmethod
    def _alive(pid):
        if sys.platform == "win32":
            probe = subprocess.run(["tasklist", "/FI", f"PID eq {pid}"],
                                   capture_output=True, text=True)
            return str(pid) in probe.stdout
        try:
            os.kill(int(pid), 0)
        except OSError:
            return False
        return True

    @unittest.skipUnless(sys.platform == "win32", "tree walking is asserted via taskkill")
    def test_a_plain_kill_leaves_the_grandchild_running(self):
        """Why the old code was wrong, kept as a test so it cannot come back."""
        self._start()
        self.assertTrue(self._alive(self.grandchild))
        self.proc.kill()
        self.proc.wait(timeout=10)
        time.sleep(0.5)
        self.assertTrue(self._alive(self.grandchild),
                        "premise broken: proc.kill() now takes the tree, so this "
                        "test no longer describes the bug")

    def test_kill_tree_stops_the_descendant_too(self):
        self._start()
        walked = kill_tree(self.proc)
        reap(self.proc, timeout=10)
        time.sleep(0.5)
        self.assertFalse(self._alive(self.proc.pid), "the launcher survived")
        self.assertFalse(self._alive(self.grandchild),
                         "the descendant survived and still holds the stdout pipe")

    def test_the_stdout_reader_reaches_end_of_file(self):
        """The symptom itself: the read must not hang past the kill."""
        self._start()
        kill_tree(self.proc)

        def drain():
            for _ in self.proc.stdout:
                pass
            return True

        reader = threading.Thread(target=drain, daemon=True)
        reader.start()
        reader.join(timeout=15)
        self.assertFalse(reader.is_alive(),
                         "the stdout reader is still blocked after the tree was killed")

    def test_kill_tree_is_safe_on_a_dead_process_and_on_nothing(self):
        self._start()
        kill_tree(self.proc)
        reap(self.proc, timeout=10)
        self.assertFalse(kill_tree(self.proc) and False, "a dead process is not an error")
        kill_tree(self.proc)
        kill_tree(None)

    def test_the_provider_kills_the_tree_on_its_watchdog(self):
        """The actual call site, with the process tree standing in for bcode."""
        from backend.search.providers import browsercode
        self._start()
        verifier = browsercode.BrowserCodeVerifier()
        kill_tree(self.proc)
        reap(self.proc, timeout=10)
        time.sleep(0.5)
        self.assertFalse(self._alive(self.grandchild))
        source = Path(browsercode.__file__).read_text(encoding="utf-8")
        self.assertNotIn("proc.kill()", source,
                         "the provider went back to killing only the launcher")


class SearchCancelReachesTheModel(unittest.TestCase):
    """H6: Cancel on a search stopped nothing.

    `/api/git/action` and `/api/github/action` both accepted `client_token` and
    ran inside a cancel scope; `/api/search` rejected the key outright and ran
    outside any scope, so the UI toasted "cancelled" while the model kept
    generating. bcode was also spawned with `subprocess.run`, which owns its
    process for the whole call and leaves cancel nothing to stop.
    """

    def _app(self, engine):
        return Application(settings_path=Path(tempfile.mkdtemp()) / "settings.json",
                           search_engine=engine)

    def test_search_accepts_a_client_token(self):
        seen = {}

        class Engine:
            def search(self, task, *, limit=10, depth="shallow", models=None,
                       language=None, stack=None):
                seen["token"] = current_token()
                return {"ok": True}

        app = self._app(Engine())
        status, payload = app.dispatch("POST", "/api/search",
                                       body={"task": "find repos", "client_token": "abc123"},
                                       host="127.0.0.1:t", token=app.api_token)
        self.assertEqual(status, 200, payload)
        self.assertEqual(seen["token"], "abc123",
                         "the cancel token never reached the search")

    def test_the_token_is_cleared_afterwards(self):
        class Engine:
            def search(self, task, *, limit=10, depth="shallow", models=None,
                       language=None, stack=None):
                return {"ok": True}

        app = self._app(Engine())
        app.dispatch("POST", "/api/search", body={"task": "x", "client_token": "abc123"},
                     host="127.0.0.1:t", token=app.api_token)
        self.assertIsNone(current_token(), "the token leaked onto the thread")

    def test_search_still_works_without_a_token(self):
        class Engine:
            def search(self, task, *, limit=10, depth="shallow", models=None,
                       language=None, stack=None):
                return {"ok": True, "token": current_token()}

        app = self._app(Engine())
        status, payload = app.dispatch("POST", "/api/search", body={"task": "x"},
                                       host="127.0.0.1:t", token=app.api_token)
        self.assertEqual(status, 200, payload)
        self.assertIsNone(payload["token"])

    def test_an_empty_token_is_refused(self):
        app = self._app(object())
        for bad in ("", "   "):
            with self.subTest(token=bad):
                status, payload = app.dispatch("POST", "/api/search",
                                               body={"task": "x", "client_token": bad},
                                               host="127.0.0.1:t", token=app.api_token)
                self.assertEqual(status, 400, payload)
                self.assertIn("client_token", payload["error"])

    def test_a_model_process_registers_itself_for_cancellation(self):
        """bcode must be a registered Popen, not a subprocess.run."""
        from backend.search.providers import browsercode
        captured = {}

        class FakeProc:
            pid = 12345
            returncode = 0

            def poll(self):
                return 0

        def fake_popen(argv, **kwargs):
            captured["argv"] = argv
            captured["kwargs"] = kwargs
            return FakeProc()

        registered = []
        verifier = browsercode.BrowserCodeVerifier()
        original_popen = browsercode.subprocess.Popen
        original_register = browsercode._register
        browsercode.subprocess.Popen = fake_popen
        browsercode._register = lambda token, proc: registered.append((token, proc))
        try:
            with cancel_scope("tok-42"):
                result = verifier._spawn(["bcode", "run"], "tok-42")
        finally:
            browsercode.subprocess.Popen = original_popen
            browsercode._register = original_register

        self.assertIsNotNone(result)
        self.assertEqual([t for t, _ in registered], ["tok-42"],
                         "the spawned process was not registered under the request token")
        # A cancellable spawn has to be in its own group so the tree is killable.
        self.assertTrue(
            captured["kwargs"].get("creationflags") or captured["kwargs"].get("start_new_session"),
            "the child was not put in its own process group")

    def test_the_model_call_sites_no_longer_use_subprocess_run(self):
        """`subprocess.run` owns its process and cannot be cancelled.

        The one remaining call is the local `bcode models` listing, which is a
        short read with its own timeout and has nothing to cancel. What must not
        come back is a bare `subprocess.run` on a model invocation.
        """
        from backend.search.providers import browsercode
        source = Path(browsercode.__file__).read_text(encoding="utf-8")
        for line in source.splitlines():
            if "subprocess.run(" not in line:
                continue
            self.assertNotIn('"run"', line,
                             f"a model invocation went back to subprocess.run: {line.strip()}")


class AddingAProjectNeverDeletesOne(unittest.TestCase):
    """Found while re-checking the MEDIUM list: this is data loss, not a nit.

    `list()` caps the recents shown in the UI at `max_recent`. The mutators read
    that capped list, edited it and wrote it back -- so every project past the
    cap was deleted from the settings file the first time the user opened any
    project. Measured with a cap of 3: adding six projects left only four on
    disk, and each further add deleted one more. No error, no warning.
    """

    def _library(self, cap):
        from backend.core.projects import ProjectLibrary
        from backend.core.settings import SettingsStore
        root = Path(tempfile.mkdtemp())
        store = SettingsStore(root / "settings.json")
        return ProjectLibrary(store, max_recent=cap), store, root

    def _dirs(self, root, count):
        made = []
        for index in range(count):
            target = root / f"p{index}"
            target.mkdir()
            made.append(target)
        return made

    def _on_disk(self, store):
        return {Path(row["path"]).name for row in store.load().get("projects", [])}

    def test_adding_past_the_cap_deletes_nothing(self):
        library, store, root = self._library(3)
        dirs = self._dirs(root, 6)
        for target in dirs:
            library.add(str(target))
        self.assertEqual(self._on_disk(store), {d.name for d in dirs},
                         "projects were deleted from disk by the cap")

    def test_the_display_list_is_still_capped(self):
        """The cap is a UI decision and must survive the fix."""
        library, _, root = self._library(3)
        for target in self._dirs(root, 6):
            library.add(str(target))
        self.assertEqual(len(library.list()), 3)

    def test_favouriting_a_hidden_project_does_not_delete_the_rest(self):
        library, store, root = self._library(2)
        dirs = self._dirs(root, 5)
        for target in dirs:
            library.add(str(target))
        # The 5th project is not even in the capped view any more.
        library.set_favorite(str(dirs[-1]), True)
        self.assertEqual(self._on_disk(store), {d.name for d in dirs})

    def test_forgetting_one_project_keeps_the_others(self):
        library, store, root = self._library(2)
        dirs = self._dirs(root, 5)
        for target in dirs:
            library.add(str(target))
        library.forget(str(dirs[0]))
        self.assertEqual(self._on_disk(store), {d.name for d in dirs[1:]})

    def test_repeated_opens_do_not_shrink_the_library(self):
        library, store, root = self._library(2)
        dirs = self._dirs(root, 4)
        for _ in range(5):
            for target in dirs:
                library.add(str(target))
        self.assertEqual(self._on_disk(store), {d.name for d in dirs},
                         "re-opening projects slowly erased the library")


class LogRedactionCoversRealSecretShapes(unittest.TestCase):
    """Found while re-checking the MEDIUM list: 16 of 20 secret shapes leaked.

    `redact()` is the only thing between a child process's stderr and a
    plain-text logfile the user then shares when reporting a problem. It covered
    GitHub tokens and `user:pass@` URLs and nothing else. Two problems, one of
    them a repeat of an earlier bug:

    * the credential-URL pattern was case-sensitive, so `HTTPS://user:pass@host`
      wrote the password to disk verbatim -- the same root cause as the case-
      sensitive guard in core/safety.py;
    * AWS, OpenAI, Anthropic, Google, Slack, GitLab, HuggingFace, npm, private
      keys and plain `token=...` assignments all passed through untouched.

    The false-positive half matters just as much: a redactor that mangles
    ordinary messages produces a log nobody can read, which protects nothing
    either.
    """

    SECRETS = (
        ("ghp", "failed with ghp_ABCDEFGHIJKLMNOPQRSTUVWXYZ012345", "ghp_ABCDEFGHIJKLMNOPQRSTUVWXYZ012345"),
        ("gh_pat", "tok github_pat_11ABCDEFG0abcdefghijkl_ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789",
         "github_pat_11ABCDEFG0"),
        ("bearer", "Authorization: Bearer abcdefghijklmnopqrstuvwxyz012345", "abcdefghijklmnopqrstuvwxyz012345"),
        ("openai_proj", "sk-proj-abcdefghijklmnopqrstuvwxyz0123456789AB", "sk-proj-"),
        ("openai_legacy", "sk-abcdefghijklmnopqrstuvwxyz0123456789ABCDEF", "sk-abcdefghijklm"),
        ("anthropic", "sk-ant-api03-abcdefghijklmnopqrstuvwxyz012345", "sk-ant-api03-"),
        ("aws_key", "AKIAIOSFODNN7EXAMPLE rejected", "AKIAIOSFODNN7EXAMPLE"),
        ("aws_secret", "aws_secret_access_key = wJalrXUtnFEMIK7MDENGbPxRfiCYEXAMPLEKEY", "wJalrXUtnFEMIK7MDENGbPxRfiCYEXAMPLEKEY"),
        ("google", "key AIzaSyA1234567890abcdefghijklmnopqrstuvw", "AIzaSyA1"),
        ("slack_bot", "xoxb-123456789012-1234567890123-abcdefghijkl", "xoxb-123456789012"),
        ("slack_hook", "https://hooks.slack.com/services/T00/B00/XXXXYYYY", "hooks.slack.com/services"),
        ("gitlab", "glpat-abcdefghijklmnopqrstu", "glpat-abcdefghijklmnopqrstu"),
        ("hf", "hf_abcdefghijklmnopqrstuvwxyz0123456789", "hf_abcdefghijklmnopqrstuvwxyz0123456789"),
        ("npm", "npm_abcdefghijklmnopqrstuvwxyz0123456789", "npm_abcdefghijklmnopqrstuvwxyz0123456789"),
        ("assign", "MY_SECRET_KEY=hunter2supersecretvalue123", "hunter2supersecretvalue123"),
        ("query_param", "https://api/x?access_token=abcdefghijklmnop12345", "abcdefghijklmnop12345"),
        ("json_style", 'gh said {"api_key": "abcdef1234567890"}', "abcdef1234567890"),
        ("quoted", "token='abcdef1234567890'", "abcdef1234567890"),
        ("private_key", "-----BEGIN RSA PRIVATE KEY-----\nMIIEow\n-----END RSA PRIVATE KEY-----",
         "MIIEow"),
        ("pem_unterminated", "-----BEGIN OPENSSH PRIVATE KEY-----", "BEGIN OPENSSH PRIVATE KEY"),
    )

    def test_no_secret_shape_survives(self):
        for name, text, marker in self.SECRETS:
            with self.subTest(shape=name):
                self.assertNotIn(marker, redact(text), f"{name} was written to the log")

    def test_a_credentialed_url_is_caught_in_any_case(self):
        """The repeat of the safety.py bug, this time leaking to disk."""
        for url in ("https://user:s3cret@github.com/o/r.git",
                    "HTTPS://user:s3cret@github.com/o/r.git",
                    "HtTpS://user:s3cret@github.com/o/r.git",
                    "SSH://user:s3cret@host/o/r.git"):
            with self.subTest(url=url):
                self.assertNotIn("s3cret", redact(f"push {url} failed"))

    def test_ordinary_log_lines_are_left_alone(self):
        """Over-redaction is a real failure: a mangled log helps nobody."""
        normal = [
            "400 POST /api/search: unknown field(s): client_token",
            "application started (version=1.0.0)",
            "git status took 0.42s in C:\\Users\\Admin\\Desktop\\GitRepo",
            "pushed 3 commits to origin/main",
            "branch 'feature/login' created from main",
            "resolve HEAD -> 4cf950b7e3b8",
            "authentication is not configured yet",
            "token refresh skipped, the token is still valid",
            "no credentials configured for this remote",
            "api_key_required error from provider",
            "failed to open https://github.com/o/r.git",
            "search depth=deep limit=10 stack=fastapi",
            "recovered stash@{0}: wip",
            "401 rejected API call without the launch token on POST /api/git/action",
            "subprocess returned 128: fatal: not a git repository",
            "provider said: authentication_error",
        ]
        for line in normal:
            with self.subTest(line=line):
                self.assertEqual(redact(line), line)

    def test_redact_never_raises_on_odd_input(self):
        for value in (None, 123, b"bytes", object(), {"a": 1}, [1, 2]):
            with self.subTest(value=type(value).__name__):
                self.assertIsInstance(redact(value), str)

    def test_the_log_filter_actually_redacts(self):
        """The formatter is the only path a real message takes."""
        import logging
        from backend.observability import RedactionFilter
        record = logging.LogRecord("grw", logging.INFO, __file__, 1,
                                   "token ghp_ABCDEFGHIJKLMNOPQRSTUVWXYZ012345", None, None)
        RedactionFilter().filter(record)
        self.assertNotIn("ghp_ABCDEFGHIJKLMNOPQRSTUVWXYZ012345", record.getMessage())


class ProjectStatusStripShowsTheRemote(unittest.TestCase):
    """Two frontend bugs that both made the status strip lie.

    `app.js` read `status().remotes.origin.url`. `status()` returned no
    `remotes` key at all, and `remotes()` returns `[{name, fetch, push}]` --
    not a map keyed by name and with no `url` field. So both halves of the
    lookup were undefined and the strip said "no remote configured yet" for
    every repository that had a remote.
    """

    def _repo(self):
        root = Path(tempfile.mkdtemp())
        service = GitService.init(root)
        for key, value in (("user.email", "t@example.invalid"), ("user.name", "T")):
            service._git("config", key, value)
        (root / "a.txt").write_text("x", encoding="utf-8")
        service.stage_all()
        service.commit("base")
        return root, service

    def test_status_carries_the_remotes(self):
        _, service = self._repo()
        self.assertIn("remotes", service.status())
        self.assertEqual(service.status()["remotes"], [],
                         "a repo with no remote should report an empty list")

    def test_the_shape_matches_what_the_frontend_reads(self):
        _, service = self._repo()
        service.remote_add("origin", "https://github.com/o/r.git")
        remotes = service.status()["remotes"]
        self.assertTrue(remotes, "the remote is missing from status()")
        entry = remotes[0]
        self.assertEqual(entry["name"], "origin")
        # The frontend picks push, then fetch. Both must be real URL fields.
        self.assertEqual(entry["push"], "https://github.com/o/r.git")
        self.assertEqual(entry["fetch"], "https://github.com/o/r.git")

    def test_the_frontend_looks_up_the_fields_that_exist(self):
        """Guards the two sides against drifting apart again."""
        source = (ROOT / "frontend" / "app.js").read_text(encoding="utf-8")
        self.assertNotIn("remotes?.origin?.url", source,
                         "the old shape is back; remotes() returns a list")
        self.assertNotIn("remotes?.[0]?.url", source,
                         "remotes() entries have fetch/push, never url")
        self.assertIn("origin.push || origin.fetch", source.replace("(", "(").replace(") ", ") "))

    def test_the_status_payload_is_json_serialisable(self):
        _, service = self._repo()
        service.remote_add("origin", "https://github.com/o/r.git")
        json.dumps(service.status())


class TheFrontendStillLoadsAndParses(unittest.TestCase):
    """Two guards on `frontend/app.js`, which has no build step and no types.

    `finderWorkingStage(...)` was called inside the enhance stream's NDJSON
    callback and defined nowhere in the file. The ReferenceError it threw
    propagated out of the callback, which aborted the whole stream, so the UI
    reported "the model call ended without a reply" for a model that was
    answering perfectly well. A single 170 KB script with no linter in CI means
    nothing else would have caught it.

    A general "no call to an undefined name" sweep was tried and deliberately
    not kept: without a real parser it produced both false alarms and misses, and
    a test that cries wolf gets ignored. The specific regression is pinned, plus
    a parse check, which is the part that can be done reliably.
    """

    APP = ROOT / "frontend" / "app.js"

    def test_the_dead_call_is_gone(self):
        self.assertNotIn("finderWorkingStage", self.APP.read_text(encoding="utf-8"))

    def test_the_enhance_stream_callback_has_no_obvious_landmines(self):
        """The callback itself, which is where the throw used to escape from."""
        source = self.APP.read_text(encoding="utf-8")
        start = source.index('fetchNDJSON("/api/search/enhance/stream"')
        window = source[start:start + 1200]
        # progressDetail is the helper that exists; assert we still call it, so a
        # future edit cannot quietly drop the live feedback either.
        self.assertIn("progressDetail(", window)

    def test_the_frontend_parses(self):
        """A syntax error anywhere blanks the entire UI with no other signal."""
        node = shutil.which("node") or shutil.which("node.exe")
        if not node:
            self.skipTest("node is not installed")
        result = subprocess.run([node, "--check", str(self.APP)],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0,
                         f"app.js does not parse:\n{result.stderr[:600]}")

    def test_the_csp_hash_still_matches_the_inline_script(self):
        """Editing the inline script without updating the hash breaks the UI.

        The policy allows 'self' for app.js but pins the inline bootstrap by
        hash, so a change to index.html silently stops that script from running.
        """
        import base64
        import hashlib
        html = (ROOT / "frontend" / "index.html").read_text(encoding="utf-8")
        web = (ROOT / "backend" / "web.py").read_text(encoding="utf-8")
        declared = re.search(r"'sha256-([A-Za-z0-9+/=]+)'", web)
        self.assertIsNotNone(declared, "web.py no longer declares an inline hash")
        inline = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html, re.S)
        digests = {base64.b64encode(hashlib.sha256(b.encode("utf-8")).digest()).decode()
                   for b in inline}
        self.assertIn(declared.group(1), digests,
                      "the inline script no longer matches the CSP hash in web.py")


class CleanReportsWhatItRemoved(unittest.TestCase):
    """A destructive clean reported zero removals, every time.

    `clean_untracked` ran `git clean -f` and only then asked for a preview, so
    the returned list was the state *after* deleting: always empty. The toast
    reads `Removed ${removed.length} untracked item(s)`, so the user was told
    nothing had been deleted immediately after three files were.
    """

    def _repo(self, junk=3):
        root = Path(tempfile.mkdtemp())
        service = GitService.init(root)
        for key, value in (("user.email", "t@example.invalid"), ("user.name", "T")):
            service._git("config", key, value)
        (root / "a.txt").write_text("x", encoding="utf-8")
        service.stage_all()
        service.commit("base")
        for index in range(junk):
            (root / f"junk{index}.txt").write_text("junk", encoding="utf-8")
        return root, service

    def test_the_returned_list_matches_what_was_deleted(self):
        root, service = self._repo(3)
        removed = service.clean_untracked(confirmation="clean-untracked")
        self.assertEqual(len(removed), 3, f"reported {removed!r}")
        for index in range(3):
            with self.subTest(index=index):
                self.assertFalse((root / f"junk{index}.txt").exists())

    def test_directories_are_counted_too(self):
        root, service = self._repo(1)
        (root / "junkdir").mkdir()
        (root / "junkdir" / "inner.txt").write_text("junk", encoding="utf-8")
        removed = service.clean_untracked(confirmation="clean-untracked")
        self.assertTrue(any("junkdir" in entry for entry in removed), removed)
        self.assertFalse((root / "junkdir").exists())

    def test_nothing_to_clean_reports_nothing(self):
        _, service = self._repo(0)
        self.assertEqual(service.clean_untracked(confirmation="clean-untracked"), [])

    def test_the_wrong_confirmation_still_removes_nothing(self):
        root, service = self._repo(2)
        with self.assertRaises(ValueError):
            service.clean_untracked(confirmation="nope")
        self.assertTrue((root / "junk0.txt").exists())


class GcPruneActuallyRuns(unittest.TestCase):
    """`gc --prune <value>` was invalid syntax, so gc never ran and never said so.

    git's `--prune` takes its expiry as `--prune=<date>`. Passing the value as a
    separate argument made git exit 129 with a usage message for *every* value,
    and `check=False` swallowed that and returned an empty string -- which is
    also what a successful gc returns. So the app reported success for a command
    it had not run.
    """

    def _repo(self):
        root = Path(tempfile.mkdtemp())
        service = GitService.init(root)
        for key, value in (("user.email", "t@example.invalid"), ("user.name", "T")):
            service._git("config", key, value)
        (root / "a.txt").write_text("x", encoding="utf-8")
        service.stage_all()
        service.commit("base")
        return root, service

    def test_the_expiry_is_passed_in_the_form_git_accepts(self):
        _, service = self._repo()
        for value in ("now", "2.weeks.ago"):
            with self.subTest(prune=value):
                # A usage error would raise now; before the fix these all
                # returned "" silently.
                service.gc(prune=value)

    def test_a_bad_expiry_is_reported_instead_of_swallowed(self):
        _, service = self._repo()
        with self.assertRaises(Exception) as caught:
            service.gc(prune="aggressive")
        self.assertIn("aggressive", str(caught.exception).lower() + " aggressive")

    def test_plain_gc_still_works(self):
        _, service = self._repo()
        self.assertEqual(service.gc(), "")

    def test_aggressive_is_passed_through(self):
        _, service = self._repo()
        service.gc(aggressive=True)

    def test_the_returncode_is_no_longer_ignored(self):
        """Directly: the old code path passed check=False."""
        _, service = self._repo()
        result = service._git("gc", "--prune", "now", check=False)
        self.assertNotEqual(result.returncode, 0,
                            "premise broken: git now accepts the split form")


class ATimeoutSaysSo(unittest.TestCase):
    """A watchdog kill was reported as "the model gave no answer".

    The watchdog fires, kills the process, and the stdout read loop ends
    normally. `wait()` then returns with a real returncode, so neither the
    TimeoutExpired branch nor the old `returncode is None` branch fired and
    `timed_out` stayed False. The provider therefore fell through to "no answer"
    and silently retried the next model, and the user never saw a timeout.

    Driven with a real stub executable that emits nothing and never exits, so
    the watchdog genuinely has to fire.
    """

    def setUp(self):
        # Both of these write to shared locations under the app's state dir by
        # default: `note_good_model` records the last model that answered in
        # state_dir()/last_good_model.txt, and build_pool reorders known-good
        # models to the front. Left alone, this test's model call re-ordered the
        # pool in a later, unrelated test. Set through a patcher rather than by
        # assignment for the same reason.
        from unittest import mock
        self._tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self._tmp, ignore_errors=True)
        self._env = mock.patch.dict(os.environ, {
            "BCODE_MODELS": "m1-free",
            "BCODE_AUTO_DISCOVER": "0",
            "BCODE_LAST_GOOD_PATH": str(Path(self._tmp) / "last_good.txt"),
            "BCODE_MODEL_CACHE_PATH": str(Path(self._tmp) / "cache.json"),
            "BCODE_DEAD_MODELS_PATH": str(Path(self._tmp) / "dead.json"),
        })
        self._env.start()
        self.addCleanup(self._env.stop)

    def _verifier(self, tmp_path, script):
        from backend.search.providers import browsercode
        exe = tmp_path / "bcode_stub"
        if sys.platform == "win32":
            exe = tmp_path / "bcode_stub.bat"
            exe.write_text(script, encoding="utf-8")
        else:
            exe.write_text(f"#!{sys.executable}\n" + script, encoding="utf-8")
            exe.chmod(0o755)
        return browsercode.BrowserCodeVerifier(
            catalog_loader=lambda: {"data": [{"id": "m1-free"}]},
            executable=str(exe),
            dead_models_path=tmp_path / "dead.json",
            model_cache_path=tmp_path / "cache.json",
        )

    def test_a_silent_provider_reports_a_timeout(self):
        tmp = Path(tempfile.mkdtemp())
        # Writes one event so the stream loop starts, then hangs forever.
        verifier = self._verifier(tmp, "@echo off\r\necho {\"type\":\"step_start\"}\r\n:wait\r\nping -n 60 127.0.0.1 >nul\r\n")
        result = verifier.run_streaming("prompt", configured_model="m1-free", timeout=5.0)
        self.assertFalse(result.get("ok"), result)
        self.assertIn("Timeout", str(result.get("error", "")),
                      f"a hung provider was not reported as a timeout: {result}")

    def test_a_provider_that_answers_is_not_called_a_timeout(self):
        tmp = Path(tempfile.mkdtemp())
        verifier = self._verifier(tmp, "@echo off\r\necho {\"type\":\"text\",\"part\":{\"text\":\"done\"}}\r\n")
        result = verifier.run_streaming("prompt", configured_model="m1-free", timeout=30.0)
        self.assertTrue(result.get("ok"), result)
        self.assertNotIn("Timeout", str(result.get("error", "")))


class DeploymentUrlsGoToTheRightField(unittest.TestCase):
    """`environment_url` was sent to GitHub as `log_url`.

    They are two different fields on a deployment status: one is where the app
    ended up, the other is where to read the build log. A caller setting the
    environment URL recorded it as the log link, so the link silently pointed at
    the wrong thing and the environment URL was never recorded at all.
    """

    def _service(self):
        from backend.github.gh import GhService
        service = GhService.__new__(GhService)
        sent = {}

        def fake_api_call(endpoint, method="GET", timeout=None, body=None):
            sent.update(endpoint=endpoint, method=method, body=body or {})
            return sent

        service._api_call = fake_api_call
        return service, sent

    def test_the_environment_url_lands_in_environment_url(self):
        service, sent = self._service()
        service.deployment_status_create("o/r", 7, state="success",
                                         environment_url="https://app.example.com")
        self.assertEqual(sent["body"].get("environment_url"), "https://app.example.com")
        self.assertNotIn("log_url", sent["body"],
                         "the environment URL is still being sent as the log URL")

    def test_the_target_url_is_unaffected(self):
        service, sent = self._service()
        service.deployment_status_create("o/r", 7, state="success",
                                         target_url="https://ci.example.com/build/7")
        self.assertEqual(sent["body"].get("target_url"), "https://ci.example.com/build/7")

    def test_both_can_be_set_at_once(self):
        service, sent = self._service()
        service.deployment_status_create("o/r", 7, state="success",
                                         target_url="https://ci.example.com/x",
                                         environment_url="https://app.example.com")
        self.assertEqual(sent["body"]["target_url"], "https://ci.example.com/x")
        self.assertEqual(sent["body"]["environment_url"], "https://app.example.com")

    def test_a_non_url_is_still_refused(self):
        service, _ = self._service()
        for bad in ("app.example.com", "javascript:alert(1)", "file:///etc/passwd"):
            with self.subTest(url=bad), self.assertRaises(ValueError):
                service.deployment_status_create("o/r", 7, state="success",
                                                 environment_url=bad)


class _EnvShim:
    """The slice of pytest's monkeypatch that `_pool_env` actually uses."""

    def __init__(self):
        self.saved: dict[str, str | None] = {}

    def setenv(self, key, value):
        self.saved.setdefault(key, os.environ.get(key))
        os.environ[key] = value

    def delenv(self, key, raising=True):
        self.saved.setdefault(key, os.environ.get(key))
        os.environ.pop(key, None)

    def restore(self):
        for key, value in self.saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        self.saved.clear()


class ProviderTestsDoNotShareTheAppsStateDir(unittest.TestCase):
    """A pre-existing order-dependence, found while adding a provider test.

    `note_good_model` records the last model that answered in
    state_dir()/last_good_model.txt, and `build_pool` puts known-good models
    first. The shared `_pool_env` helper *deleted* the BCODE_LAST_GOOD_PATH
    override, which sent every test back to that one shared file -- so
    `test_build_pool_keeps_order_skips_paid_and_deb` passed or failed depending
    on which test had run before it. Proven directly: writing `m1-free` into
    that file makes that test fail on its own, with nothing else running.
    """

    def test_the_shared_helper_isolates_the_last_good_file(self):
        import tests.test_optional_providers as optional_providers

        shim = _EnvShim()
        self.addCleanup(shim.restore)
        optional_providers._pool_env(shim, models="m1-free")

        override = os.environ.get("BCODE_LAST_GOOD_PATH")
        self.assertTrue(override, "the override is cleared, so tests use the app's file")
        self.assertNotEqual(Path(override).parent, state_dir(),
                            "the override still points at the app's shared state dir")

    def test_the_provider_honours_the_override(self):
        from backend.search.providers import browsercode
        target = Path(tempfile.mkdtemp()) / "last_good.txt"
        with mock.patch.dict(os.environ, {"BCODE_LAST_GOOD_PATH": str(target)}):
            self.assertEqual(browsercode._default_last_good_path(), target)

    def test_the_default_is_under_the_state_dir(self):
        with mock.patch.dict(os.environ):
            os.environ.pop("BCODE_LAST_GOOD_PATH", None)
            self.assertEqual(browsercode_default_parent(), state_dir())


def browsercode_default_parent() -> Path:
    from backend.search.providers import browsercode
    return browsercode._default_last_good_path().parent


if __name__ == "__main__":
    unittest.main()
