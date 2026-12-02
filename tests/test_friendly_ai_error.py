"""A provider 500 must not reach the user as raw provider text.

The upstream free tier returns "Unexpected server error. Check server logs for
details." when it is having an outage. Forwarding that verbatim tells a desktop
app's user to go and read logs they do not have, and reads as though the app is
broken. It is a transient outage on the provider's side, and the message should
say so and say what to do.
"""

import unittest

from backend.search.pipeline import _friendly_ai_error


class FriendlyAiErrorTests(unittest.TestCase):
    def test_a_server_error_becomes_actionable_guidance(self):
        out = _friendly_ai_error("Unexpected server error. Check server logs for details.")
        self.assertIn("transient outage", out)
        self.assertIn("try again", out.lower())
        self.assertNotIn("server logs", out.lower())

    def test_the_provider_log_instruction_is_stripped_everywhere(self):
        for raw in ("Unexpected server error. Check server logs for details.",
                    "boom. Check the server logs for details.",
                    "HTTP 500. check server logs for details"):
            self.assertNotIn("server logs", _friendly_ai_error(raw).lower())

    def test_other_500_wordings_are_covered(self):
        for raw in ("Internal Server Error", "status 500", "Error 500"):
            self.assertIn("transient outage", _friendly_ai_error(raw))

    def test_a_timeout_still_reports_the_real_budget(self):
        out = _friendly_ai_error("the model did not answer within 25s")
        self.assertIn("25s", out)
        self.assertNotIn("server logs", out.lower())

    def test_a_missing_runner_is_still_named(self):
        self.assertIn("runner was not found", _friendly_ai_error("FileNotFoundError: bcode.exe"))

    def test_an_unrelated_error_is_passed_through_unchanged(self):
        self.assertEqual(_friendly_ai_error("some other failure"), "some other failure")

    def test_empty_input_is_not_an_error(self):
        self.assertIsNone(_friendly_ai_error(""))

    def test_a_client_version_requirement_becomes_actionable(self):
        """The free tier now requires a newer client than the installed
        BrowserCode reports. Raw, this reads as an opaque version error; the user
        needs to know to update BrowserCode or skip enhancement."""
        out = _friendly_ai_error(
            "Error from provider (Console): OpenCode 1.18.0 or newer is required "
            "to use the free tier")
        self.assertIn("too old", out)
        self.assertIn("Update BrowserCode", out)
        self.assertIn("search without enhancement", out)


if __name__ == "__main__":
    unittest.main()
