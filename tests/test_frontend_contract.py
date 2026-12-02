from __future__ import annotations

from pathlib import Path
import re
import unittest

from backend.version import VERSION

ROOT = Path(__file__).resolve().parents[1]
HTML = ROOT / "frontend" / "index.html"
CSS = ROOT / "frontend" / "styles.css"
JS = ROOT / "frontend" / "app.js"


class FrontendContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = HTML.read_text(encoding="utf-8")
        cls.css = CSS.read_text(encoding="utf-8")
        cls.js = JS.read_text(encoding="utf-8")

    def test_two_mode_navigation_and_guided_hub(self):
        # Exactly two modes: the My Repo hub and Find Repos.
        for view in ("home", "finder"):
            self.assertIn(f'data-view="{view}"', self.html)
            self.assertIn(f'id="view-{view}"', self.html)
        # Title tracks the shipped version rather than a hardcoded string,
        # so a release bump cannot leave the window titled last version.
        major_minor = ".".join(VERSION.split(".")[:2])
        self.assertIn(f"GitRepoWorkbench {major_minor}", self.html)
        # Every legacy workflow area survives as part of the single hub.
        for control in ("project-status-strip", "project-list", "changes-list", "branch-list",
                        "remote-list", "quick-push", "github-repo"):
            self.assertIn(f'id="{control}"', self.html)
        # Numbered, guided steps with live-refresh affordances.
        self.assertIn('class="step-num"', self.html)
        self.assertIn('class="step-jump secondary" data-step="changes"', self.html)
        self.assertIn('class="step-jump secondary" data-step="branches"', self.html)
        self.assertIn('class="step-jump secondary" data-step="sync"', self.html)

    def test_every_backend_operation_is_reachable_from_the_ui(self):
        """No operation may need a terminal.

        The point of this app is that everything you do with Git and GitHub is
        done here. Operations used to accumulate in the backend with no control
        anywhere — secrets, Actions runs, collaborator changes, PR reviews —
        and two .gitignore buttons even shipped with no handler at all, so
        clicking them did nothing. This fails the moment that happens again.
        """
        web = (ROOT / "backend" / "web.py").read_text(encoding="utf-8")
        ui = self.js + self.html

        def declared(name: str) -> list[str]:
            body = re.search(name + r"\s*=\s*\{(.*?)\n\}", web, re.S).group(1)
            return sorted(set(re.findall(r'"([a-z_]+)"', body)))

        for group in ("GIT_ACTIONS", "GITHUB_ACTIONS"):
            operations = declared(group)
            self.assertGreater(len(operations), 50, group)
            unreachable = [op for op in operations if f'"{op}"' not in ui]
            self.assertEqual(unreachable, [], f"{group} with no control in the UI: {unreachable}")

    def test_buttons_that_exist_actually_do_something(self):
        """A control with no handler is worse than a missing one."""
        handled = set(re.findall(r'bind\("([^"]+)"', self.js))
        handled |= set(re.findall(r'\$\("([^"]+)"\)\.addEventListener', self.js))
        # Inputs, outputs and containers are addressed by id without a handler;
        # only <button> elements are required to be wired up. Submit buttons
        # and dialog buttons (`value=...`) are driven by their form instead.
        dead = sorted({
            name
            for tag, name in re.findall(r'<button([^>]*\bid="([^"]+)"[^>]*)>', self.html)
            if 'type="submit"' not in tag and "value=" not in tag
            and name not in handled and f'"{name}"' not in self.js and f"'{name}'" not in self.js
        })
        self.assertEqual(dead, [], f"buttons with no handler anywhere: {dead}")

    def test_long_tool_stacks_are_behind_one_picker(self):
        """Seven tools stacked in one column is why this panel felt confusing.

        Each drawer is a single <select> plus one visible pane, so a tool is
        two clicks away instead of a scroll past six other tools' inputs.
        """
        for drawer in ("sync", "branch"):
            self.assertIn(f'data-drawer="{drawer}"', self.html)
        for tool in ("remotes", "stash", "tags", "gitignore", "lfs", "worktrees", "trash",
                     "rewrites", "cleanup", "recovery"):
            self.assertIn(f'data-tool="{tool}"', self.html)
        # Panes start hidden and the picker reveals exactly one.
        self.assertIn('class="tool-pane"', self.html)
        self.assertIn("function bindToolDrawers", self.js)
        self.assertIn("bindToolDrawers()", self.js)
        self.assertIn(".tool-pane[hidden]", self.css)

    def test_the_search_form_asks_for_language_and_stack(self):
        """Prose rarely names the stack, so the form asks outright."""
        for control in ("finder-language", "finder-stack"):
            self.assertIn(f'id="{control}"', self.html)
        self.assertIn('list="finder-language-options"', self.html)
        self.assertIn('list="finder-stack-options"', self.html)
        self.assertIn("function finderConstraints", self.js)
        # Both the search and the rewrite have to carry the same constraints.
        self.assertEqual(self.js.count("...finderConstraints()"), 2)

    def test_browsercode_install_shows_real_progress(self):
        for control in ("bcode-progress", "bcode-progress-phase", "bcode-progress-pct", "bcode-progress-fill"):
            self.assertIn(f'id="{control}"', self.html)
        self.assertIn("/api/browsercode/install/status", self.js)
        self.assertIn("function installBrowserCode", self.js)
        self.assertIn(".install-progress-fill", self.css)

    def test_dark_mode_accent_is_not_the_glaring_orange(self):
        """A saturated warm accent on near-black reads as glare."""
        dark = self.css.split('html[data-theme="dark"]', 1)[1].split("}", 1)[0]
        accent = re.search(r"--accent:\s*(#[0-9a-fA-F]{6})", dark).group(1)
        red, green, blue = (int(accent[i:i + 2], 16) for i in (1, 3, 5))
        self.assertGreater(blue, red, f"dark accent {accent} is still warm")

    def test_activity_log_exists_and_clear_log_is_real(self):
        # The footer "Clear log" button operates on a visible activity log,
        # not just the status text.
        for control in ("activity-log", "activity-count", "clear-log"):
            self.assertIn(f'id="{control}"', self.html)
        self.assertIn("function logActivity", self.js)
        self.assertIn('id="activity-log"', self.html)
        self.assertIn("logActivity(`${label} failed:", self.js)
        self.assertIn("MAX_LOG_ENTRIES", self.js)

    def test_html_ids_are_unique(self):
        ids = re.findall(r'\bid="([^"]+)"', self.html)
        dupes = sorted({value for value in ids if ids.count(value) > 1})
        self.assertEqual(dupes, [])

    def test_no_native_prompt_confirm_or_ai_slop_gradients(self):
        combined = self.html + "\n" + self.css + "\n" + self.js
        self.assertNotRegex(combined, r"\b(?:window\.)?(?:prompt|confirm)\s*\(")
        self.assertNotIn("linear-gradient", self.css)
        self.assertNotIn("radial-gradient", self.css)
        self.assertIn('id="confirm-dialog"', self.html)

    def test_advanced_mode_and_exact_confirmation_are_present(self):
        self.assertIn('id="advanced-toggle"', self.html)
        self.assertIn("advanced-only", self.html)
        self.assertIn('id="confirm-token"', self.html)
        self.assertIn("openExactConfirmation", self.js)

    def test_js_calls_product_apis_and_defines_repo_url(self):
        for route in ("/api/search", "/api/git/action", "/api/github/action", "/api/projects"):
            self.assertIn(route, self.js)
        self.assertRegex(self.js, r"function\s+repoUrl\s*\(")
        self.assertRegex(self.js, r"function\s+fetchJSON\s*\(")
        self.assertIn("pywebview", self.js)
        self.assertIn("function githubHost", self.js)

    def test_search_result_contract_surfaces_evidence_and_risk(self):
        for word in ("evidence", "missing", "risks", "score"):
            self.assertIn(word, self.js.lower())
        self.assertIn("Object.values(r.evidence", self.js)



    def test_home_exposes_simple_quick_push_workflow(self):
        for control in ("quick-remote", "quick-name", "quick-email", "quick-branch-mode", "quick-new-branch", "quick-message", "quick-push"):
            self.assertIn(f'id="{control}"', self.html)
        self.assertIn("/api/git/quick-push", self.js)
        self.assertIn("--force-with-lease", self.html + self.js)

    def test_gui_exposes_full_lifecycle_and_recovery_controls(self):
        required_ids = (
            "pr-number", "pr-view", "pr-edit", "pr-close", "pr-reopen", "pr-merge", "pr-checks",
            "issue-number", "issue-view", "issue-edit", "issue-close", "issue-reopen", "issue-comment",
            "release-view", "release-edit", "release-delete", "release-upload", "release-download",
            "worktree-path", "worktree-add", "worktree-remove", "trash-list", "trash-path", "trash-file", "trash-restore",
            "browsercode-status", "agent-reach-status",
        )
        for control in required_ids:
            self.assertIn(f'id="{control}"', self.html)


    def test_lifecycle_controls_are_wired_to_backend_operations(self):
        operations = (
            "pr_view", "pr_edit", "pr_close", "pr_reopen", "pr_merge", "pr_checks",
            "issue_view", "issue_edit", "issue_close", "issue_reopen", "issue_comment",
            "release_view", "release_edit", "release_delete", "release_upload", "release_download",
            "worktree_add", "worktree_remove", "list_trash", "trash_file", "restore_trash",
        )
        for operation in operations:
            self.assertIn(f'"{operation}"', self.js)
        self.assertIn("/api/browsercode/status", self.js)
        self.assertIn("/api/agent-reach/doctor", self.js)
        self.assertIn("unwrapResult", self.js)

    def test_destructive_admin_controls_are_advanced_only(self):
        patterns = [
            r'class="[^"]*advanced-only[^"]*"[^>]*>[^<]*(?:Archive|Delete)',
            r'data-action="repo-delete"',
            r'data-action="force-push"',
        ]
        self.assertRegex(self.html, patterns[0])
        self.assertIn('data-action="repo-delete"', self.html)
        self.assertIn('data-action="force-push"', self.html)


if __name__ == "__main__":
    unittest.main()


def test_large_repo_changes_ui_has_paging_stage_all_and_conflict_recovery_controls():
    html = HTML.read_text(encoding="utf-8")
    js = JS.read_text(encoding="utf-8")
    for control in ("changes-summary", "changes-prev", "changes-next", "stage-all", "unstage-all", "operation-recovery"):
        assert f'id="{control}"' in html
    for control in ("merge-abort", "rebase-abort", "rebase-continue", "cherry-pick-abort", "cherry-pick-continue", "revert-abort", "revert-continue"):
        assert f'id="{control}"' in html
    assert "total_files" in js
    assert "next_offset" in js
    assert "state.busy" in js


def test_quick_push_object_does_not_duplicate_name_field():
    js = JS.read_text(encoding="utf-8")
    marker = 'name:$("quick-name").value.trim()'
    assert js.count(marker) == 1


def test_quick_push_surfaces_large_file_warnings_to_the_user():
    js = JS.read_text(encoding="utf-8")
    assert "result.warnings" in js
    assert "Large-file warning" in js


def test_finder_has_enhance_button_and_model_dropdown():
    html = HTML.read_text(encoding="utf-8")
    js = JS.read_text(encoding="utf-8")
    assert 'id="finder-enhance"' in html
    assert 'id="enhance-note"' in html
    assert 'id="finder-models"' in html
    assert 'id="finder-depth"' in html
    assert "/api/search/enhance" in js
    assert "/api/browsercode/models" in js
    # A failed enhancement must say the text was left alone and why,
    # instead of finishing as a silent success.
    assert "the model call failed" in js
    assert "Your text was NOT changed" in js
    assert "Prompt not rewritten" in js
    assert 'id="finder-quota"' in html
    assert "/api/search/quota" in js
    assert "loadFinderQuota" in js


def test_results_have_progress_copy_and_open_affordances():
    html = HTML.read_text(encoding="utf-8")
    js = JS.read_text(encoding="utf-8")
    css = CSS.read_text(encoding="utf-8")
    assert 'id="progress-bar"' in html
    assert "finder-copy" in js
    assert "finder-open" in js
    assert "function copyText" in js
    assert "function openExternal" in js
    assert "open_url" in js
    assert "progress-slide" in css
    assert "user-select" in css and ".result-item" in css


def test_home_flows_and_token_setup_guide_exist():
    html = HTML.read_text(encoding="utf-8")
    js = JS.read_text(encoding="utf-8")
    for control in ("flow-branch", "flow-start-feature", "flow-message", "flow-publish", "flow-sync",
                    "auth-host", "auth-token", "github-auth-token", "copy-winget"):
        assert f'id="{control}"' in html
    assert 'type="password"' in html
    assert "auth_login_token" in js
    assert "flowPublish" in js
    assert "repoFromRemoteUrl" in js
    assert "refreshAccounts" in js
    assert "/api/github/action" in js


def test_all_form_controls_have_accessible_labels():
    from html.parser import HTMLParser

    class FormAudit(HTMLParser):
        def __init__(self):
            super().__init__()
            self.labels = set()
            self.controls = []

        def handle_starttag(self, tag, attrs):
            values = dict(attrs)
            if tag == "label" and values.get("for"):
                self.labels.add(values["for"])
            if tag in {"input", "select", "textarea"} and values.get("type") != "hidden":
                self.controls.append(values)

    audit = FormAudit()
    audit.feed(HTML.read_text(encoding="utf-8"))
    missing = [
        values.get("id")
        for values in audit.controls
        if values.get("id")
        and values.get("id") not in audit.labels
        and not values.get("aria-label")
        and not values.get("aria-labelledby")
    ]
    assert missing == []
