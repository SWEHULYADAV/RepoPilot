"""The operation banner is shared by every provider, so it must not describe
one provider on another's behalf.

The bug this pins: `run()` hardcoded BrowserCode's "installed - choose a model
to switch it on" for every result with `installed: true`, so a successful
Agent Reach check was reported with BrowserCode's sentence -- telling the user
to pick an AI model for a diagnostic tool that has no models at all.
"""

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HTML = (ROOT / "frontend" / "index.html").read_text(encoding="utf-8")
JS = (ROOT / "frontend" / "app.js").read_text(encoding="utf-8")


def _function(name: str) -> str:
    start = JS.index(name)
    # crude but sufficient: up to the next top-level `function`/`async function`.
    # The earliest boundary wins -- returning on the first marker *found* let a
    # later plain `function` swallow the `async function` that actually follows.
    rest = JS[start + len(name):]
    cuts = [rest.find(m) for m in ("\nfunction ", "\nasync function ") if rest.find(m) > 0]
    if not cuts:
        return JS[start:]
    return JS[start:start + len(name) + min(cuts)]


class ProviderBannerTests(unittest.TestCase):
    def test_run_does_not_hardcode_one_providers_wording(self):
        block = _function("async function run(")
        self.assertIn("result.detail", block)
        self.assertNotIn("installed - choose a model to switch it on", block)

    def test_run_falls_back_to_a_neutral_wording(self):
        block = _function("async function run(")
        self.assertIn('|| "installed"', block)

    def test_every_provider_verdict_carries_its_own_banner(self):
        block = _function("function providerVerdict(")
        # Four exits for BrowserCode, two for Agent Reach, one generic.
        self.assertGreaterEqual(block.count("banner:"), 6)

    def test_agent_reach_never_mentions_a_model(self):
        block = _function("function providerVerdict(")
        tail = block.split('if (!isBrowserCode', 1)[1]
        # "models" (as in "Probed 11 models") is not about picking one, so match
        # the wording that would actually be wrong here.
        self.assertNotIn("choose a model", tail)
        self.assertNotIn("switch it on", tail)

    def test_browser_code_keeps_the_model_hint_where_it_belongs(self):
        block = _function("function providerVerdict(")
        self.assertEqual(
            block.count('banner: "installed - choose a model to switch it on"'), 2)
        head = block.split('if (!isBrowserCode', 1)[0]
        self.assertIn("installed - choose a model to switch it on", head)

    def test_check_provider_passes_the_banner_through_as_detail(self):
        block = _function("async function checkProvider(")
        self.assertIn("detail: verdict.banner", block)

    def test_the_panel_keeps_the_full_explanation(self):
        """A short banner must not cost the user the sentence explaining what
        to do next, so the long text still lands in the panel."""
        block = _function("function providerVerdict(")
        self.assertIn("Agent Reach is installed and its diagnostic check ran.", block)
        self.assertIn("16 channels checked" if "16 channels checked" in block else "channels checked", block)
        block2 = _function("async function checkProvider(")
        self.assertIn('box.textContent = verdict.text', block2)


class VerifyModelsButtonTests(unittest.TestCase):
    """"Verified zero-cost" is not the same as "answering right now".

    The free tier is shared and throttles, so a model that answered yesterday may
    not answer today. Without a probe the user has no way to tell an outage from
    a broken app -- which is exactly the confusion this button exists to end.
    """

    def test_the_button_exists_next_to_the_other_provider_checks(self):
        self.assertIn('id="verify-models"', HTML)
        row = HTML.split('id="browsercode-status"', 1)[1].split("</div>", 1)[0]
        self.assertIn('id="verify-models"', row)

    def test_the_panel_explains_why_probing_is_worth_doing(self):
        panel = HTML.split('class="panel advanced-only provider-diagnostics"', 1)[1]
        panel = panel.split("</section>", 1)[0]
        self.assertRegex(panel, r"throttl|reachable")

    def test_the_handler_reports_live_and_dead_separately(self):
        block = _function("async function verifyModels(")
        self.assertIn("/api/browsercode/verify-models", block)
        self.assertIn("data.live", block)
        self.assertIn("data.dead", block)
        self.assertIn("Read-only", block)

    def test_the_probe_does_not_rewrite_the_model_list(self):
        """It is a diagnostic. Silently changing which models the app uses would
        make the user's own selection meaningless."""
        block = _function("async function verifyModels(")
        self.assertNotIn("add_dead_model", block)
        self.assertNotIn("note_good_model", block)

    def test_a_total_outage_is_flagged_as_a_warning(self):
        block = _function("async function verifyModels(")
        self.assertIn("is-warning", block)
        self.assertIn("live.length === 0", block)


if __name__ == "__main__":
    unittest.main()
