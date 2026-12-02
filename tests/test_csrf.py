from __future__ import annotations

"""HTTP-level tests for the loopback CSRF defense (web.py `_reject_cross_site_post`).

The attack this blocks: a webpage in the user's browser posts to
http://127.0.0.1:<port>/api/... (Host is loopback, so dispatch's host check
passes) with a text/plain body — no CORS preflight required. Both gates must
reject it while normal same-origin JSON requests keep working.
"""

import json
import socket
import threading
import unittest
import urllib.error
import urllib.request

from backend.web import Application, start_server


def _free_port() -> int:
    """Grab a port that is (almost certainly) free right now.

    A fixed port like 9999 flakes when another process on the machine listens
    there; binding and releasing one gives us a safe look-alike.
    """
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


class _Base(unittest.TestCase):
    def setUp(self):
        import tempfile
        from pathlib import Path

        self.tmp = tempfile.TemporaryDirectory()
        self.app = Application(settings_path=Path(self.tmp.name) / "settings.json")

    def tearDown(self):
        self.tmp.cleanup()

    def _serve(self):
        self.server = start_server(self.app, host="127.0.0.1", port=0)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.port = self.server.server_address[1]
        return self.port

    def _shutdown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)

    def _post(self, *, content_type: str, origin: str | None, body: bytes, token: str | None = None):
        # The token is sent by default so these tests exercise the CSRF gates.
        # A caller that omits it is a different scenario, covered separately by
        # the launch-token tests, not by the cross-site ones.
        headers = {"Content-Type": content_type, "X-GRW-Token": token if token is not None else self.app.api_token}
        if origin is not None:
            headers["Origin"] = origin
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}/api/search/quota",
            data=body,
            headers=headers,
            method="POST",
        )
        return req


class CrossSitePostRejectedTests(_Base):
    def run_rejection(self, content_type, origin):
        port = self._serve()
        try:
            origin = origin.replace("{port}", str(port)) if origin is not None else None
            req = self._post(content_type=content_type, origin=origin, body=b"{}")
            with self.assertRaises(urllib.error.HTTPError) as cm:
                urllib.request.urlopen(req, timeout=3)
            payload = json.loads(cm.exception.read().decode("utf-8"))
            self.assertIn("error", payload)
            return cm.exception.code
        finally:
            self._shutdown()

    def test_text_plain_cross_site_post_is_rejected(self):
        # The no-preflight attack: form-encoded/text fetch from a hostile page.
        self.assertEqual(self.run_rejection("text/plain", "http://127.0.0.1:{port}"), 415)

    def test_form_urlencoded_post_is_rejected(self):
        self.assertEqual(self.run_rejection("application/x-www-form-urlencoded", None), 415)

    def test_json_with_foreign_origin_is_rejected(self):
        self.assertEqual(self.run_rejection("application/json", "http://evil.example"), 403)

    def test_json_with_wrong_port_origin_is_rejected(self):
        self.assertEqual(self.run_rejection("application/json", f"http://127.0.0.1:{_free_port()}"), 403)

    def test_malformed_origin_is_rejected(self):
        self.assertEqual(self.run_rejection("application/json", "not a url"), 403)


class SameOriginStillWorksTests(_Base):
    def test_json_post_with_matching_origin_passes(self):
        port = self._serve()
        try:
            req = self._post(
                content_type="application/json",
                origin=f"http://127.0.0.1:{port}",
                body=json.dumps({}).encode("utf-8"),
            )
            with urllib.request.urlopen(req, timeout=3) as response:
                self.assertEqual(response.status, 200)
        finally:
            self._shutdown()

    def test_json_post_without_origin_passes_non_browser_clients(self):
        port = self._serve()
        try:
            req = self._post(content_type="application/json", origin=None, body=b"{}")
            with urllib.request.urlopen(req, timeout=3) as response:
                self.assertEqual(response.status, 200)
        finally:
            self._shutdown()

    def test_localhost_origin_also_accepted(self):
        port = self._serve()
        try:
            req = self._post(
                content_type="application/json",
                origin=f"http://localhost:{port}",
                body=b"{}",
            )
            with urllib.request.urlopen(req, timeout=3) as response:
                self.assertEqual(response.status, 200)
        finally:
            self._shutdown()

    def test_get_requests_are_not_affected(self):
        port = self._serve()
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=3) as response:
                self.assertEqual(response.status, 200)
        finally:
            self._shutdown()


if __name__ == "__main__":
    unittest.main()
