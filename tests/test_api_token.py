from __future__ import annotations

"""The loopback API must refuse callers that do not hold this launch's token.

Motivation: the server binds to 127.0.0.1 and the CSRF gates stop a hostile
*webpage*, but neither stopped another *process* on the machine. Anything able
to open a TCP connection to the port could drive ~76 Git operations and ~60
GitHub operations using the user's own credentials. A per-launch token in a
header closes that; these tests are the guarantee that it stays closed.
"""

import json
import inspect
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from backend.web import Application, start_server


def _free_port() -> int:
    import socket

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


class _Served(unittest.TestCase):
    """A real Application behind a real HTTP server on loopback."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.app = Application(settings_path=Path(self.tmp.name) / "settings.json")
        self.server = start_server(self.app, host="127.0.0.1", port=0)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.port = self.server.server_address[1]

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)
        self.tmp.cleanup()

    def call(self, path, *, body=None, method=None, token=None, fetch_site=None, host=None):
        headers = {"Content-Type": "application/json"}
        if token is not None:
            headers["X-GRW-Token"] = token
        if fetch_site is not None:
            headers["Sec-Fetch-Site"] = fetch_site
        request = urllib.request.Request(
            f"http://127.0.0.1:{self.port}{path}",
            data=json.dumps(body).encode() if body is not None else None,
            headers=headers, method=method or ("POST" if body is not None else "GET"),
        )
        try:
            with urllib.request.urlopen(request, timeout=15) as response:
                return response.status, json.loads(response.read().decode() or "{}")
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode(errors="replace")
            try:
                return exc.code, json.loads(raw or "{}")
            except json.JSONDecodeError:
                return exc.code, {"raw": raw}


class LaunchTokenTests(_Served):
    def test_the_token_is_random_per_launch(self):
        with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b:
            first = Application(settings_path=Path(a) / "s.json")
            second = Application(settings_path=Path(b) / "s.json")
            self.assertNotEqual(first.api_token, second.api_token)
            self.assertGreaterEqual(len(first.api_token), 32)

    def test_health_stays_open_so_a_launcher_can_probe_the_port(self):
        status, payload = self.call("/api/health")
        self.assertEqual(status, 200)
        self.assertTrue(payload["ok"])

    def test_a_call_without_the_token_is_refused(self):
        for path, body in (
            ("/api/system/status", None),
            ("/api/projects", None),
            ("/api/search/quota", {}),
            ("/api/git/action", {"path": "x", "operation": "status", "args": {}}),
            ("/api/github/action", {"operation": "version", "args": {}}),
        ):
            with self.subTest(path=path):
                status, _ = self.call(path, body=body)
                self.assertEqual(status, 401, f"{path} answered a tokenless caller")

    def test_a_call_with_the_wrong_token_is_refused(self):
        status, _ = self.call("/api/system/status", token="not-the-token")
        self.assertEqual(status, 401)

    def test_an_empty_token_is_refused(self):
        status, _ = self.call("/api/system/status", token="")
        self.assertEqual(status, 401)

    def test_the_real_token_is_accepted(self):
        status, payload = self.call("/api/system/status", token=self.app.api_token)
        self.assertEqual(status, 200)
        self.assertIn("version", payload)

    def test_a_read_only_call_still_works_with_the_token(self):
        status, payload = self.call("/api/projects", token=self.app.api_token)
        self.assertEqual(status, 200)
        self.assertIn("projects", payload)

    def test_the_token_is_not_accepted_as_a_query_parameter(self):
        # It must not leak into a URL that ends up in a log or a referrer.
        request = urllib.request.Request(
            f"http://127.0.0.1:{self.port}/api/system/status?token={self.app.api_token}",
            headers={"Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(request, timeout=15) as response:
                status = response.status
        except urllib.error.HTTPError as exc:
            status = exc.code
        self.assertEqual(status, 401)


class SecFetchSiteTests(_Served):
    """A browser sets Sec-Fetch-Site and page JavaScript cannot forge it, so a
    cross-site value is stronger evidence than the Origin comparison alone."""

    def test_cross_site_is_refused_even_with_a_valid_token(self):
        for site in ("cross-site", "same-site"):
            with self.subTest(site=site):
                status, _ = self.call("/api/search/quota", body={}, token=self.app.api_token, fetch_site=site)
                self.assertEqual(status, 403)

    def test_same_origin_and_none_are_allowed(self):
        for site in ("same-origin", "none"):
            with self.subTest(site=site):
                status, _ = self.call("/api/search/quota", body={}, token=self.app.api_token, fetch_site=site)
                self.assertEqual(status, 200)

    def test_a_missing_sec_fetch_site_is_allowed_for_the_real_app(self):
        # The pywebview/Edge shells and any direct caller do not send it, so its
        # absence cannot be treated as hostile.
        status, _ = self.call("/api/search/quota", body={}, token=self.app.api_token)
        self.assertEqual(status, 200)


class TokenDeliveryTests(_Served):
    def test_only_index_html_receives_the_token(self):
        status, body, mime = self.app.static_file("/")
        self.assertEqual(status, 200)
        self.assertIn(self.app.api_token.encode(), body)
        self.assertIn(b"grw-api-token", body)

        for asset in ("/app.js", "/styles.css"):
            with self.subTest(asset=asset):
                _status, payload, _mime = self.app.static_file(asset)
                self.assertNotIn(self.app.api_token.encode(), payload)

    def test_every_response_carries_a_content_security_policy(self):
        # Static responses used to go out with no CSP at all, while JSON
        # responses had one. That let a file dropped into frontend/ become a
        # same-origin page riding the very token index.html carries.
        import backend.web as web

        for name in ("_serve_static", "_send_json"):
            source = inspect.getsource(getattr(web._Handler, name))
            with self.subTest(handler=name):
                self.assertIn("Content-Security-Policy", source)
                self.assertIn("_CSP", source)
        self.assertIn("frame-ancestors 'none'", web._CSP)
        self.assertIn("script-src 'self'", web._CSP)


if __name__ == "__main__":
    unittest.main()
