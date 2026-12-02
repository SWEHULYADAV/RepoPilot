"""Tests for a fresh install having a working prompt-enhancement model.

Found by running the shipped EXE: it returned

    "Enhancing prompt - failed in 15.7s ... model-not-configured"

because BCODE_MODELS is unset on a normal install, so pool_status() gave up
before auto-discovery could run. The whole point of the finder is that a vague
request can be rewritten, and it was dead on first run.

Also covers two follow-on defects found while measuring the fix:
  * the friendly error claimed "no free model will answer", which is false -
    space-bunny-free still answers on the bundled build;
  * rotation was alphabetical, so a cold machine walked past ten broken models
    (about 15s each) before reaching the one that works: 162-207s per call.
"""
from __future__ import annotations

import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from backend.search.providers.browsercode import (  # noqa: E402
    BrowserCodeVerifier,
    _is_free_candidate,
    _KNOWN_GOOD_ORDER,
    _OPENCODE_TIER_RE,
)

CLEAN_ENV = (
    "BCODE_MODELS", "BCODE_MODEL", "BCODE_AUTO_DISCOVER", "BCODE_AUTO_DISCOVER_LIMIT",
    "BCODE_VERIFY_BEFORE_RUN", "BCODE_DEAD_MODELS_PATH", "BCODE_MODEL_CACHE_PATH",
    "BCODE_LAST_GOOD_PATH",
)

CATALOG = {
    "data": [
        # verified zero-cost, alphabetical
        {"id": "aaa-flash-free"},
        {"id": "bbb-mini-free"},
        # the one that actually answers on the bundled build
        {"id": "space-bunny-free"},
        {"id": "zzz-large-free"},
        # genuinely priced - must never be discovered
        {"id": "gpt-5", "pricing": {"input": 1.0, "output": 2.0}},
        {"id": "big-pickle", "pricing": {"input": 3.0, "output": 6.0}},
    ]
}


class _CleanEnv(unittest.TestCase):
    def setUp(self):
        import os
        import tempfile
        self._saved = {k: os.environ.pop(k, None) for k in CLEAN_ENV}
        # note_good_model() writes to a global path, so without this a test that
        # succeeds would leak into the developer's real .grw state and make
        # later tests order-dependent.
        self._tmp = tempfile.mkdtemp()
        os.environ["BCODE_LAST_GOOD_PATH"] = str(pathlib.Path(self._tmp) / "last_good.txt")

    def tearDown(self):
        import os
        for k, v in self._saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def _verifier(tmp_path, **kw):
    return BrowserCodeVerifier(
        catalog_loader=lambda: CATALOG,
        executable="bcode",
        dead_models_path=tmp_path / "dead.json",
        model_cache_path=tmp_path / "cache.json",
        **kw,
    )


class AutoDiscoveryIsOnByDefault(_CleanEnv):
    def test_fresh_install_gets_a_pool_with_nothing_configured(self):
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            v = _verifier(pathlib.Path(td))
            status = v.pool_status(bcode_available=True)
            self.assertTrue(status["enabled"],
                            f"a fresh install must have a working pool, got {status}")
            self.assertEqual(status["reason"], "verified-zero-cost")
            self.assertTrue(status["models"])

    def test_known_good_model_is_tried_first(self):
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            v = _verifier(pathlib.Path(td))
            pool = v.pool_status(bcode_available=True)["models"]
            self.assertEqual(pool[0], "space-bunny-free",
                             f"known-good must lead, got {pool}")

    def test_discovery_never_adds_a_paid_model(self):
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            v = _verifier(pathlib.Path(td))
            pool = v.pool_status(bcode_available=True)["models"]
            self.assertNotIn("gpt-5", pool)
            self.assertNotIn("big-pickle", pool)

    def test_opting_out_restores_model_not_configured(self):
        import os
        import tempfile
        os.environ["BCODE_AUTO_DISCOVER"] = "0"
        with tempfile.TemporaryDirectory() as td:
            v = _verifier(pathlib.Path(td))
            status = v.pool_status(bcode_available=True)
            self.assertFalse(status["enabled"])
            self.assertEqual(status["reason"], "model-not-configured")

    def test_explicitly_choosing_no_models_is_respected(self):
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            v = _verifier(pathlib.Path(td))
            status = v.pool_status(candidates=[], bcode_available=True)
            self.assertFalse(status["enabled"])
            self.assertEqual(status["reason"], "model-not-configured")

    def test_a_configured_pool_is_respected_verbatim(self):
        """An explicit BCODE_MODELS is the user's choice and is not widened.

        Discovery exists for the fresh-install case where nothing is set. Once
        someone has named models, silently adding others would make the pool
        harder to reason about and could override a deliberate pin.
        """
        import os
        import tempfile
        os.environ["BCODE_MODELS"] = "bbb-mini-free"
        with tempfile.TemporaryDirectory() as td:
            v = _verifier(pathlib.Path(td))
            status = v.pool_status(bcode_available=True)
            self.assertEqual(status["models"], ["bbb-mini-free"])
            self.assertEqual(status["model"], "bbb-mini-free")

    def test_dead_ids_are_not_discovered(self):
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            td_path = pathlib.Path(td)
            v = _verifier(td_path)
            v.add_dead_model("space-bunny-free")
            pool = v.build_pool()
            self.assertNotIn("space-bunny-free", pool)

    def test_discovery_cap_is_honoured_and_never_truncates_the_known_good(self):
        import os
        import tempfile
        os.environ["BCODE_AUTO_DISCOVER_LIMIT"] = "1"
        with tempfile.TemporaryDirectory() as td:
            v = _verifier(pathlib.Path(td))
            pool = v.build_pool()
            self.assertLessEqual(len(pool), 1)
            self.assertEqual(pool[0], "space-bunny-free")


class LastGoodIsRemembered(_CleanEnv):
    def test_winner_is_written_and_read_back(self):
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            os_path = pathlib.Path(td) / "last_good.txt"
            import os
            os.environ["BCODE_LAST_GOOD_PATH"] = str(os_path)
            v = _verifier(pathlib.Path(td))
            self.assertEqual(v.last_good_model(), "")
            v.note_good_model("space-bunny-free")
            self.assertTrue(os_path.is_file())
            # A fresh instance must pick it up from disk.
            v2 = _verifier(pathlib.Path(td))
            self.assertEqual(v2.last_good_model(), "space-bunny-free")
            self.assertEqual(v2.build_pool()[0], "space-bunny-free")

    def test_blank_input_is_ignored(self):
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            v = _verifier(pathlib.Path(td))
            v.note_good_model("   ")
            self.assertEqual(v.last_good_model(), "")


class VersionGateIsTreatedAsPerModel(_CleanEnv):
    def test_error_text_is_recognised(self):
        self.assertTrue(_OPENCODE_TIER_RE.search(
            "Error: OpenCode 1.18.0 or newer is required to use the free tier"))

    def test_the_message_no_longer_claims_no_free_model_can_work(self):
        from backend.search.providers.browsercode import _explain_model_error
        msg = _explain_model_error(
            "Error: OpenCode 1.18.0 or newer is required to use the free tier")
        self.assertIn("newer OpenCode", msg)
        self.assertNotIn("no free model will answer", msg)
        # It must not send the user to pick another model: that was the action
        # already tried and it does not help.
        self.assertNotIn("Pick another model", msg)
        self.assertIn("Search works without AI", msg)

    def test_other_errors_pass_through(self):
        from backend.search.providers.browsercode import _explain_model_error
        self.assertEqual(_explain_model_error("boom"), "boom")

    def test_failing_models_are_marked_dead_so_rotation_converges(self):
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            v = _verifier(pathlib.Path(td))

            def fake_run(prompt, *, configured_model, timeout=45.0):
                return {"ok": False, "status": {"model": configured_model},
                        "error": "Error: OpenCode 1.18.0 or newer is required to use the free tier"}

            v.run = fake_run
            outcome = v.run_with_fallback("hello")
            self.assertFalse(outcome["ok"])
            dead = v.get_dead_models()
            # Every model in the discovered pool is unusable on this build, so
            # the whole pool goes into cooldown. The next call then costs one
            # cheap lookup instead of fifteen seconds per model.
            for mid in ("space-bunny-free", "aaa-flash-free", "bbb-mini-free",
                        "zzz-large-free"):
                with self.subTest(model=mid):
                    self.assertIn(mid, dead)

    def test_a_winner_is_remembered_and_leads_the_next_pool(self):
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            td_path = pathlib.Path(td)
            v = _verifier(td_path)

            def fake_run(prompt, *, configured_model, timeout=45.0):
                if configured_model == "zzz-large-free":
                    return {"ok": True, "status": {"model": configured_model},
                            "result": {"text": "a query string"}}
                return {"ok": False, "status": {"model": configured_model},
                        "error": "Error: OpenCode 1.18.0 or newer is required to use the free tier"}

            v.run = fake_run
            outcome = v.run_with_fallback("hello")
            self.assertTrue(outcome["ok"])
            self.assertEqual(v.last_good_model(), "zzz-large-free")
            # A fresh instance reads the memory and leads with the winner.
            v2 = _verifier(td_path)
            self.assertEqual(v2.build_pool()[0], "zzz-large-free")


class CatalogSafety(_CleanEnv):
    def test_free_candidate_gate_unchanged(self):
        self.assertTrue(_is_free_candidate({"id": "x-free"}))
        self.assertFalse(_is_free_candidate({"id": "x", "pricing": {"input": 1, "output": 1}}))

    def test_known_good_is_a_preference_not_an_allowlist(self):
        # A preference list that also acted as an allow-list would break the
        # feature whenever BrowserCode renames the model.
        self.assertTrue(_KNOWN_GOOD_ORDER)
        self.assertIn("space-bunny-free", _KNOWN_GOOD_ORDER)


if __name__ == "__main__":
    unittest.main(verbosity=2)
