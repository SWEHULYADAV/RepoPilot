"""Contract tests for the REST-surface panes.

The generic frontend tests already prove every button is bound and every
operation is reachable. These pin the things that would otherwise only fail on
a user's machine: a confirmation token that the UI and the backend compute
differently, or a destructive control that stopped demanding a token.
"""

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HTML = (ROOT / "frontend" / "index.html").read_text(encoding="utf-8")
JS = (ROOT / "frontend" / "app.js").read_text(encoding="utf-8")

TOOLS = ("gh-gists", "gh-protection", "gh-orgs", "gh-transfer", "gh-deploy",
         "gh-codespaces", "gh-api")


def _pane(tool: str) -> str:
    """A pane's markup, up to the next pane (nested divs make '</div>' useless)."""
    tail = HTML.split(f'data-tool="{tool}"', 1)[1]
    for other in ("gh-account",) + TOOLS + ('<pre id="github-advanced-output"',):
        index = tail.find(f'data-tool="{other}"' if other.startswith("gh-") else other)
        if index > 0:
            tail = tail[:index]
    return tail


def _binding(button: str) -> str:
    """A binding's source, up to the next `bind(` at the same indentation."""
    start = JS.find(f'bind("{button}"')
    assert start > 0, f"no binding for {button}"
    following = JS.find("\n  bind(", start)
    return JS[start:following if following > 0 else len(JS)]


class RestPaneContractTests(unittest.TestCase):
    def test_every_new_pane_is_in_the_github_tool_picker(self):
        for tool in TOOLS:
            self.assertIn(f'<option value="{tool}">', HTML, tool)
            self.assertIn(f'<div class="tool-pane" data-tool="{tool}" hidden>', HTML, tool)

    def test_panes_carry_a_heading(self):
        for tool in TOOLS:
            self.assertIn("<h3>", _pane(tool), tool)

    def test_confirmation_tokens_match_the_backend_ones(self):
        """The typed token is compared byte-for-byte on the server. A template
        that drifted from the service's expected string would fail only when a
        user tried a real deletion -- which is the worst possible time."""
        backend = (ROOT / "backend" / "github" / "gh.py").read_text(encoding="utf-8")
        pairs = {
            "delete-gist:${gistId}": 'f"delete-gist:{gist}"',
            "set-protection:${theRepo}:${branch}": 'f"set-protection:{repo}:{raw_branch}"',
            "delete-protection:${theRepo}:${branch}": 'f"delete-protection:{repo}:{raw_branch}"',
            "create-ruleset:${theRepo}:${name}": 'f"create-ruleset:{repo}:{title}"',
            "update-ruleset:${theRepo}:${id}": 'f"update-ruleset:{repo}:{ident}"',
            "delete-ruleset:${theRepo}:${id}": 'f"delete-ruleset:{repo}:{ident}"',
            "transfer:${theRepo}->${newOwner}": 'f"transfer:{repo}->{owner}"',
            "delete-codespace:${name}": 'f"delete-codespace:{raw}"',
            "remove-team-member:${org}:${slug}:${user}": 'f"remove-team-member:{org}:{slug}:{user}"',
            "cancel-org-invitation:${org}:${id}": 'f"cancel-org-invitation:{org}:{ident}"',
            "create-pages:${theRepo}": 'f"create-pages:{repo}"',
            "update-pages:${theRepo}": 'f"update-pages:{repo}"',
            "delete-pages:${theRepo}": 'f"delete-pages:{repo}"',
            "rebuild-pages:${theRepo}": 'f"rebuild-pages:{repo}"',
            "set-environment:${theRepo}:${name}": 'f"set-environment:{repo}:{raw}"',
            "delete-environment:${theRepo}:${name}": 'f"delete-environment:{repo}:{raw}"',
        }
        for template, expected in pairs.items():
            self.assertIn(f"`{template}`", JS, f"frontend token missing: {template}")
            self.assertIn(expected, backend, f"backend no longer builds: {expected}")

    def test_destructive_controls_go_through_the_typed_confirmation(self):
        """Not "has a button" -- the click must route through requireExact, so a
        stray refactor cannot turn a deletion into a one-click action."""
        for button in ("gist-delete", "protection-apply", "protection-clear",
                       "ruleset-create", "ruleset-update", "ruleset-delete",
                       "team-remove", "org-invitation-cancel",
                       "repo-transfer-api", "codespace-delete",
                       "pages-create", "pages-update", "pages-rebuild", "pages-delete",
                       "env-apply", "env-delete"):
            self.assertIn("requireExact", _binding(button), button)

    def test_the_console_confirms_writes_once_but_get_never(self):
        block = _binding("api-send")
        self.assertIn("requirePlainConfirm", block)
        self.assertIn("requireExact", block)
        get_branch = block.split('if(verb==="GET")', 1)[1].split("} else", 1)[0]
        self.assertIn("send(undefined)", get_branch)
        self.assertNotIn("require", get_branch)

    def test_the_console_parses_json_before_asking_to_send(self):
        """Asking someone to confirm a write and only then reporting malformed
        JSON is backwards."""
        block = _binding("api-send")
        self.assertIn("JSON.parse(body)", block)
        self.assertLess(block.index("JSON.parse(body)"), block.index("requirePlainConfirm"))

    def test_the_console_explains_how_to_write_a_path(self):
        self.assertIn('id="api-endpoint-hint"', HTML)
        self.assertIn('aria-describedby="api-endpoint-hint"', HTML)

    def test_gist_pane_explains_the_file_block_format(self):
        self.assertIn("blank line", _pane("gh-gists"))

    def test_gist_id_field_says_where_to_find_the_id(self):
        self.assertIn('placeholder="a1b2c3d4e5f6"', HTML)

    def test_transfer_pane_states_the_irreversible_part(self):
        self.assertIn("cannot be undone", _pane("gh-transfer"))

    def test_transfer_pane_does_not_pretend_a_pending_status_exists(self):
        """GitHub exposes no sender-side transfer status. The button has to
        read the repository and say so, not imply a live progress check."""
        self.assertIn("no sender-side pending-transfer status", _pane("gh-transfer"))

    def test_pages_actions_are_confirmed_because_a_site_is_immediately_public(self):
        for button in ("pages-create", "pages-update", "pages-rebuild", "pages-delete"):
            self.assertIn("requireExact", _binding(button), button)

    def test_environment_delete_and_save_are_confirmed(self):
        for button in ("env-apply", "env-delete"):
            self.assertIn("requireExact", _binding(button), button)

    def test_recording_a_deployment_is_not_gated_behind_a_typed_token(self):
        """A deployment record is a normal part of a release; blocking it
        behind a typed token would just train people to paste tokens."""
        block = _binding("deploy-create")
        self.assertNotIn("requireExact", block)
        self.assertIn('githubAction("deployment_create"', block)

    def test_deployment_pane_defaults_the_ref_to_main(self):
        self.assertIn('id="deploy-ref" value="main"', HTML)

    def test_codespace_pane_warns_about_waiting(self):
        self.assertIn("minutes", _pane("gh-codespaces"))

    def test_ruleset_list_button_lives_in_the_protection_pane(self):
        """It used to sit in the Actions row, far from everything else that
        manages branch rules."""
        self.assertIn('id="load-rulesets"', _pane("gh-protection"))
        self.assertEqual(HTML.count('id="load-rulesets"'), 1)

    def test_every_new_control_is_used_by_app_js_or_its_own_pane(self):
        """A control is either read by app.js or exists for accessibility
        (aria-describedby, a <label for>). An id nobody references at all is
        a control the user can see but never affect."""
        for tool in TOOLS:
            pane = _pane(tool)
            ids = re.findall(r'id="([a-z0-9-]+)"', pane)
            self.assertTrue(ids, tool)
            for control in ids:
                in_js = f'"{control}"' in JS
                in_html = (f'for="{control}"' in HTML
                           or f'aria-describedby="{control}"' in HTML
                           or f'aria-labelledby="{control}"' in HTML)
                self.assertTrue(in_js or in_html, f"{control} is referenced by nothing")


if __name__ == "__main__":
    unittest.main()
