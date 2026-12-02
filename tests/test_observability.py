from __future__ import annotations

from pathlib import Path
import logging
import tempfile
import unittest

from backend.observability import redact, setup_logging


class RedactionTests(unittest.TestCase):
    def test_github_classic_tokens_are_scrubbed(self):
        text = "failed for token ghp_0123456789abcdefghijklmnopqrstuv please retry"
        self.assertNotIn("ghp_0123456789", redact(text))
        self.assertIn("***REDACTED***", redact(text))

    def test_fine_grained_pat_is_scrubbed(self):
        text = "github_pat_11ABCDEFG0abcdefghijklmnopqrstuvwxyz1234567890abcd"
        self.assertNotIn("github_pat_11ABCDEFG0", redact(text))

    def test_bearer_header_is_scrubbed(self):
        text = "Authorization: Bearer abcdef1234567890abcdef12"
        self.assertNotIn("abcdef1234567890", redact(text))

    def test_url_with_credentials_is_scrubbed(self):
        text = "cloning https://user:secretpw@github.com/owner/repo.git now"
        out = redact(text)
        self.assertNotIn("secretpw", out)
        self.assertIn("https://***:***@github.com/owner/repo.git", out)

    def test_plain_text_is_untouched(self):
        text = "git push origin main failed with exit code 1"
        self.assertEqual(redact(text), text)

    def test_non_string_input_never_raises(self):
        self.assertEqual(redact(None), "None")
        self.assertEqual(redact(123), "123")


class SetupLoggingTests(unittest.TestCase):
    def test_creates_log_file_and_writes_redacted_records(self):
        with tempfile.TemporaryDirectory() as td:
            log_dir = Path(td) / "logs"
            logger = setup_logging(log_dir, force=True)
            try:
                self.assertTrue(log_dir.is_dir())
                logger.warning("token ghp_0123456789abcdefghijklmnopqrstuv leaked")
                for handler in logger.handlers:
                    handler.flush()
                content = (log_dir / "grw.log").read_text(encoding="utf-8")
                self.assertIn("leaked", content)
                self.assertNotIn("ghp_0123456789", content)
                self.assertIn("***REDACTED***", content)
            finally:
                for handler in list(logger.handlers):
                    logger.removeHandler(handler)
                    handler.close()

    def test_setup_is_idempotent_without_force(self):
        with tempfile.TemporaryDirectory() as td:
            first = setup_logging(Path(td), force=True)
            try:
                count = len(first.handlers)
                again = setup_logging(Path(td))
                self.assertEqual(len(again.handlers), count)
                self.assertIs(first, again)
            finally:
                for handler in list(first.handlers):
                    first.removeHandler(handler)
                    handler.close()

    def test_unwritable_location_degrades_silently(self):
        # A path that cannot be a directory (existing file) must not raise.
        with tempfile.TemporaryDirectory() as td:
            blocker = Path(td) / "blocker"
            blocker.write_text("not a dir", encoding="utf-8")
            logger = setup_logging(blocker / "logs", force=True)
            self.assertEqual(logger.handlers, [])

    def test_invalid_level_falls_back_to_info(self):
        with tempfile.TemporaryDirectory() as td:
            logger = setup_logging(Path(td), level="SHOUTY", force=True)
            try:
                self.assertEqual(logger.level, logging.INFO)
            finally:
                for handler in list(logger.handlers):
                    logger.removeHandler(handler)
                    handler.close()


if __name__ == "__main__":
    unittest.main()
