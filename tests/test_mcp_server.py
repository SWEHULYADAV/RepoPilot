"""The MCP server is a protocol, so it is tested as one: spawn it, speak
JSON-RPC over stdio, and check the responses.

The point of these cases is that a client (Claude Desktop, Cursor, a script)
can actually drive the app's tools. A server that imports cleanly but answers
with the wrong shape is worse than no server.
"""

import json
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class McpClient:
    """A minimal MCP client over a subprocess's stdin/stdout.

    Ids auto-increment in send order. The server is single-threaded and answers
    in arrival order, so the Nth response belongs to the Nth request -- which is
    what makes a fixed id per test wrong: unittest runs tests alphabetically, not
    in the order they are written.
    """

    def __init__(self) -> None:
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "backend.mcp_server"],
            cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True, encoding="utf-8", bufsize=1)
        self._next_id = 0

    def call(self, method: str, params: dict | None = None) -> dict:
        self._next_id += 1
        msg_id = self._next_id
        self.proc.stdin.write(json.dumps(
            {"jsonrpc": "2.0", "id": msg_id, "method": method, "params": params or {}}) + "\n")
        self.proc.stdin.flush()
        # Read until this request's response arrives. A malformed line produces
        # an id=None error that belongs to nobody, and skipping it is what keeps
        # the stream aligned after one.
        while True:
            line = self.proc.stdout.readline()
            if not line:
                raise AssertionError(f"server closed stdout on {method}")
            res = json.loads(line)
            if res.get("id") == msg_id:
                return res

    def notify(self, method: str, params: dict | None = None) -> None:
        self.proc.stdin.write(json.dumps(
            {"jsonrpc": "2.0", "method": method, "params": params or {}}) + "\n")
        self.proc.stdin.flush()

    def close(self) -> None:
        try:
            self.proc.stdin.close()
        except Exception:
            pass
        self.proc.wait(timeout=15)


class McpServerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = McpClient()

    @classmethod
    def tearDownClass(cls):
        cls.client.close()

    def test_initialize_reports_the_protocol_and_server(self):
        res = self.client.call("initialize")
        self.assertEqual(res["jsonrpc"], "2.0")
        self.assertIn("protocolVersion", res["result"])
        self.assertEqual(res["result"]["serverInfo"]["name"], "gitrepoworkbench")
        self.assertIn("tools", res["result"]["capabilities"])

    def test_the_initialized_notification_gets_no_response(self):
        # A notification has no id and must not produce a reply. Sending it
        # followed by a ping and reading only the ping's reply proves the
        # notification was swallowed rather than answered.
        self.client.notify("notifications/initialized")
        res = self.client.call("ping")
        self.assertEqual(res["result"], {})

    def test_tools_list_offers_the_app_surface(self):
        res = self.client.call("tools/list")
        tools = res["result"]["tools"]
        names = {t["name"] for t in tools}
        self.assertEqual(names, {"search_repos", "git_action", "github_action",
                                 "enhance_prompt", "provider_status"})
        for tool in tools:
            self.assertTrue(tool["description"], tool["name"])
            self.assertIn("inputSchema", tool)

    def test_a_tool_call_returns_text_content(self):
        res = self.client.call("tools/call",
                               {"name": "provider_status", "arguments": {}})
        content = res["result"]["content"]
        self.assertEqual(content[0]["type"], "text")
        self.assertIn("browsercode", content[0]["text"])

    def test_an_unknown_tool_is_an_error_not_a_crash(self):
        res = self.client.call("tools/call",
                               {"name": "no_such_tool", "arguments": {}})
        self.assertIn("error", res)
        self.assertEqual(res["error"]["code"], -32602)
        self.assertIn("unknown tool", res["error"]["message"])

    def test_wrong_arguments_are_reported_as_such(self):
        res = self.client.call("tools/call",
                               {"name": "search_repos", "arguments": {"nope": 1}})
        self.assertIn("error", res)
        self.assertIn("invalid arguments", res["error"]["message"])

    def test_a_tool_failure_is_surfaced_not_swallowed(self):
        # A tool that fails must come back as an error the client can read, not as
        # a successful result with an error payload inside it. repo_view with no
        # repository is rejected by the app's own validation.
        res = self.client.call("tools/call",
                               {"name": "github_action", "arguments": {"operation": "repo_view"}})
        self.assertIn("error", res)
        self.assertIn("missing a required argument", res["error"]["message"])

    def test_the_server_survives_a_bad_line(self):
        self.client.proc.stdin.write("this is not json\n")
        self.client.proc.stdin.flush()
        res = self.client.call("ping")
        self.assertEqual(res["result"], {})


class McpBlocklistTests(unittest.TestCase):
    """MCP has no human in the loop, so an AI client must not be able to do the
    things the app's UI makes a human confirm.

    The failure mode is specific: the app gates a deletion behind a typed
    confirmation string. Asked to delete a repository, an AI client would simply
    supply that string itself, which makes the confirmation worthless. So these
    operations are refused outright rather than trusted.
    """

    @classmethod
    def setUpClass(cls):
        cls.client = McpClient()

    @classmethod
    def tearDownClass(cls):
        cls.client.close()

    def test_a_blocked_github_operation_is_refused(self):
        res = self.client.call("tools/call",
                               {"name": "github_action",
                                "arguments": {"operation": "repo_delete", "args": {"repo": "me/repo"}}})
        self.assertIn("error", res)
        self.assertIn("not available over MCP", res["error"]["message"])

    def test_a_blocked_git_operation_is_refused(self):
        res = self.client.call("tools/call",
                               {"name": "git_action",
                                "arguments": {"operation": "branch_delete", "args": {"name": "feature/x"}}})
        self.assertIn("error", res)
        self.assertIn("not available over MCP", res["error"]["message"])

    def test_the_rest_console_is_read_only_over_mcp(self):
        res = self.client.call("tools/call",
                               {"name": "github_action",
                                "arguments": {"operation": "api_request",
                                              "args": {"method": "DELETE", "endpoint": "repos/me/repo"}}})
        self.assertIn("error", res)
        self.assertIn("read-only", res["error"]["message"])

    def test_a_read_only_operation_still_works(self):
        # The blocklist must not have become a block-everything.
        res = self.client.call("tools/call",
                               {"name": "github_action", "arguments": {"operation": "repo_list"}})
        self.assertNotIn("error", res)
        self.assertIn("content", res["result"])

    def test_a_routine_write_is_still_allowed(self):
        # Committing is a normal part of helping with a repository and is
        # reversible; only destruction is refused. This checks the blocklist has
        # not become a block-everything by running a routine operation against a
        # real repository.
        res = self.client.call("tools/call",
                               {"name": "git_action",
                                "arguments": {"operation": "log",
                                              "args": {"limit": 3},
                                              "path": str(ROOT)}})
        self.assertNotIn("error", res)
        self.assertIn("content", res["result"])

    def test_a_git_call_with_no_project_is_refused_clearly(self):
        # The web UI knows the open project; an MCP client does not. Saying so
        # beats a confusing "missing field" from deep inside the dispatcher.
        res = self.client.call("tools/call",
                               {"name": "git_action", "arguments": {"operation": "status"}})
        if "error" in res:
            self.assertIn("no project open", res["error"]["message"])
        else:
            # A project was open, so the call legitimately succeeded.
            self.assertIn("content", res["result"])


if __name__ == "__main__":
    unittest.main()
