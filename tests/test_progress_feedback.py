"""Progress feedback contract.

The UI must always answer "is something happening, what, and for how long?".
Two guarantees are covered here:

* the backend hands network operations' real Git output back to the UI, so a
  push/pull/fetch shows what actually happened instead of a bare "done";
* the frontend renders a live status card that is reachable from any scroll
  position, with stage text, an elapsed timer, and a result state.
"""

from __future__ import annotations

from pathlib import Path
import re
import subprocess
import unittest

import pytest

from backend.git.service import GitService, _transcript

ROOT = Path(__file__).resolve().parents[1]


def sh(cwd: Path, *args: str) -> str:
    proc = subprocess.run(["git", *args], cwd=cwd, text=True, capture_output=True, check=True)
    return proc.stdout.strip()


@pytest.fixture
def repo_with_remote(tmp_path):
    bare = tmp_path / "remote.git"
    sh(tmp_path, "init", "--bare", "--initial-branch=main", str(bare))
    work = tmp_path / "work"
    work.mkdir()
    sh(work, "init", "-b", "main")
    sh(work, "config", "user.name", "Test User")
    sh(work, "config", "user.email", "test@example.invalid")
    (work / "README.md").write_text("one\n", encoding="utf-8")
    sh(work, "add", "README.md")
    sh(work, "commit", "-m", "initial")
    service = GitService(work)
    service.remote_add("origin", str(bare))
    return service, bare


def test_push_returns_a_readable_transcript(repo_with_remote):
    service, _bare = repo_with_remote
    out = service.push("origin", "main", set_upstream=True)
    assert isinstance(out, str) and out.strip(), "push must report what it did"
    # Git reports the ref update on stderr; the transcript keeps it.
    assert "main" in out


def test_fetch_and_pull_return_transcripts_even_when_up_to_date(repo_with_remote):
    service, _bare = repo_with_remote
    service.push("origin", "main", set_upstream=True)
    fetched = service.fetch("origin")
    pulled = service.pull("origin", "main", strategy="ff-only")
    for out in (fetched, pulled):
        assert isinstance(out, str) and out.strip(), "a no-op sync still reports its outcome"


def test_quick_push_result_carries_the_transcript(repo_with_remote):
    service, bare = repo_with_remote
    result = service.quick_push(
        remote_url=str(bare), name="Test User", email="test@example.invalid",
        branch_mode="current", commit_message="",
    )
    assert result["pushed"] is True
    assert isinstance(result.get("transcript"), str)


class _FakeResult:
    def __init__(self, stdout: str = "", stderr: str = ""):
        self.stdout = stdout
        self.stderr = stderr


def test_transcript_collapses_carriage_return_progress_and_redacts_secrets():
    cr = chr(13)
    lf = chr(10)
    noisy = "Writing objects:  40%" + cr + "Writing objects: 100%, done." + lf + "To https://ghp_" + "a" * 36 + "@github.com/o/r.git"
    out = _transcript(_FakeResult(stderr=noisy))
    assert "40%" not in out, "only the final state of a redrawn line is kept"
    assert "Writing objects: 100%, done." in out
    assert "ghp_" not in out, "token-shaped material never reaches the UI"


def test_transcript_is_length_capped():
    out = _transcript(_FakeResult(stdout=("line" + chr(10)) * 5000))
    assert len(out) < 4200


class FrontendProgressContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = (ROOT / "frontend" / "index.html").read_text(encoding="utf-8")
        cls.css = (ROOT / "frontend" / "styles.css").read_text(encoding="utf-8")
        cls.js = (ROOT / "frontend" / "app.js").read_text(encoding="utf-8")

    def test_status_card_has_every_part_the_user_needs(self):
        for control in ("busy-banner", "busy-banner-icon", "busy-banner-text",
                        "busy-banner-stage", "busy-banner-time", "busy-banner-close"):
            self.assertIn('id="' + control + '"', self.html)

    def test_status_card_is_pinned_and_never_covers_the_page(self):
        # A strip in normal flow scrolls away exactly when a slow operation is
        # started from a panel further down the page; a floating overlay hides
        # the controls behind it. The strip therefore rides in the sticky top
        # region together with the header.
        top_rule = re.search(r"\.workspace-top \{[^}]*\}", self.css)
        self.assertIsNotNone(top_rule)
        self.assertIn("position: sticky", top_rule.group(0))
        self.assertIn("z-index", top_rule.group(0))
        card_rule = re.search(r"\.busy-banner \{[^}]*\}", self.css)
        self.assertIsNotNone(card_rule)
        self.assertNotIn("position: fixed", card_rule.group(0))
        self.assertNotIn("position: absolute", card_rule.group(0))
        # ...and it really is inside that region, above the header.
        region = self.html.split('<div class="workspace-top">')[1].split("</header>")[0]
        self.assertIn('id="busy-banner"', region)

    def test_status_card_shows_success_failure_and_not_ready_states(self):
        # Three states, not two. "Not set up yet" (an optional integration that
        # is simply off) previously reported a green success banner directly
        # above a payload reading "enabled": false.
        self.assertIn(".busy-banner.is-ok", self.css)
        self.assertIn(".busy-banner.is-error", self.css)
        self.assertIn(".busy-banner.is-note", self.css)
        self.assertIn('banner.classList.add(mode === "ok" ? "is-ok" : mode === "note" ? "is-note" : "is-error")', self.js)
        # The amber must be visually distinct from the green, not a relabelling.
        note_rule = re.search(r"\.busy-banner\.is-note \{[^}]*\}", self.css)
        ok_rule = re.search(r"\.busy-banner\.is-ok \{[^}]*\}", self.css)
        self.assertIsNotNone(note_rule)
        self.assertIsNotNone(ok_rule)
        self.assertNotEqual(note_rule.group(0), ok_rule.group(0))

    def test_a_failure_is_logged_once_not_twice(self):
        # toast() writes to the activity log itself. run() also toasts *and*
        # logs, so every failure used to appear twice: once bare, once prefixed
        # with the operation name.
        self.assertIn("{ log = true } = {}", self.js)
        self.assertIn('toast(error.message, "error", { log: false })', self.js)
        self.assertIn("logActivity(`${label} failed: ${error.message}`, \"error\")", self.js)

    def test_the_install_progress_bar_does_not_overstate_success(self):
        # "Installed 100%" followed by "not set up yet" is a contradiction. The
        # bar has to say which of the two actually happened.
        self.assertNotIn('paintInstallProgress("Installed", 100)', self.js)
        self.assertIn("Runtime downloaded — a model still needs selecting", self.js)
        self.assertIn("Installed and ready", self.js)

    def test_a_conflicting_operation_still_refreshes_the_conflict_list(self):
        # A conflicting merge answers 409 *after* changing the repository. If the
        # refresh only ran on success, the user saw an error toast over a
        # clean-looking screen while the repo held unmerged entries.
        self.assertIn("NO_REFRESH_OPS", self.js)
        self.assertIn("if (shouldRefresh) { await refreshProjectStatus().catch(() => {}); }", self.js)

    def test_a_dead_backend_does_not_leak_the_browser_error(self):
        # When the app process closes, the browser reports an opaque
        # "Failed to fetch". That reached the user verbatim, naming neither the
        # cause nor the fix.
        self.assertIn("Cannot reach this app's backend", self.js)
        self.assertIn("catch (cause)", self.js)

    def test_the_dead_backend_message_names_the_address_and_correct_advice(self):
        # A tab left open after the app closed keeps rendering, so every
        # request fails while the page looks healthy. Telling that user to
        # "close this tab" or even to reload it is wrong: nothing is listening
        # on that address any more. The message has to name the address so the
        # two situations can be told apart.
        self.assertIn("self.location.origin", self.js)
        self.assertIn("is no longer", self.js)
        self.assertIn("reloading this tab will not", self.js)
        # The old advice is what people were actually following, unsuccessfully.
        self.assertNotIn("close this tab and start GitRepoWorkbench again", self.js)

    def test_a_successful_install_is_not_reported_as_not_set_up(self):
        # Pressing Install and getting "not set up" undersells a download that
        # worked. `installed` is its own outcome and wins over notReady.
        self.assertIn('const installed = !!(result && result.installed === true)', self.js)
        self.assertIn('const note = !installed && !!(result && result.notReady === true)', self.js)
        self.assertIn("Installed — choose a model to switch it on", self.js)
        self.assertIn("installed - choose a model to switch it on", self.js)

    def test_a_second_job_names_the_running_one_and_offers_cancel(self):
        # "Another operation is already running. Wait for it to finish." told
        # the user nothing about what to wait for, and offered no way out.
        self.assertIn('runningOperation = entry', self.js)
        self.assertIn("cancelRunningOperation", self.js)
        self.assertIn('id="operation-cancel"', self.html)
        self.assertIn("press Cancel in the status bar", self.js)
        self.assertNotIn("Another operation is already running.", self.js)

    def test_read_only_lookups_do_not_need_the_single_operation_slot(self):
        # One 30-second model call used to lock every button in the app.
        self.assertIn("CONCURRENT_SAFE", self.js)
        self.assertIn("const ownSlot = !state.busy", self.js)
        # ...and one of them must not paint over the running operation's banner.
        self.assertIn("if (!ownSlot) {", self.js)
        self.assertIn("runningOperation.controller.abort()", self.js)

    def test_the_cancel_button_survives_the_banner_reset(self):
        # startProgress() hides both banner buttons, so showing Cancel before
        # calling it meant Cancel never appeared at all.
        start = self.js.index("startProgress(label);")
        after = self.js.index('if (cancelBtn) cancelBtn.classList.remove("hidden");', start)
        self.assertGreater(after, start)

    def test_an_unfilled_field_is_not_a_failure(self):
        self.assertIn("class NeedsInputError", self.js)
        self.assertIn("error.needsInput", self.js)
        self.assertIn('stopProgress(false, label, error.message, "note")', self.js)
        self.assertIn("waiting for input.", self.js)

    def test_long_operations_get_stage_text(self):
        self.assertIn("const OP_STAGES", self.js)
        for kind in ("push", "pull", "fetch", "clone", "search"):
            self.assertIn(kind + ":", self.js)
        self.assertIn("function stagesFor", self.js)

    def test_run_reports_start_elapsed_and_result(self):
        self.assertIn("logActivity(`${label} — started.`)", self.js)
        self.assertIn("stopProgress(true, label)", self.js)
        # A failure must name its reason in the strip, not defer to the log.
        self.assertIn("stopProgress(false, label, error.message)", self.js)
        self.assertNotIn("See the activity log for the full error", self.js)
        self.assertIn("s elapsed", self.js)

    def test_a_not_ready_result_is_not_reported_as_success(self):
        # run() must be able to end on the neutral state, so a handler can
        # return `notReady` without being counted as a green success.
        self.assertIn("result && result.notReady === true", self.js)
        self.assertIn('mode === "note" ? "Not set up"', self.js)
        # A provider check must not just dump the raw payload as the answer.
        self.assertNotIn('$("provider-output").textContent=JSON.stringify(data,null,2)', self.js)

    def test_clicked_button_shows_its_own_working_state(self):
        self.assertIn('trigger.classList.add("is-working")', self.js)
        self.assertIn('trigger.classList.remove("is-working")', self.js)
        self.assertIn("button.is-working", self.css)

    def test_network_output_is_surfaced_to_the_user(self):
        self.assertIn("function progressDetail", self.js)
        self.assertIn("progressDetail(out)", self.js)
        self.assertIn("progressDetail(result.transcript)", self.js)
        self.assertIn("if (progressDetailText) logActivity(progressDetailText)", self.js)
