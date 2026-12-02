"""The Changes panel had no manual refresh control.

`bind("refresh-changes", ...)` existed in app.js but no element carried that id,
and `bind()` is null-safe, so the handler was silently dead. The result: edit a
file in an external editor and the panel kept showing the old tree until the
project was re-opened.
"""

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HTML = (ROOT / "frontend" / "index.html").read_text(encoding="utf-8")
JS = (ROOT / "frontend" / "app.js").read_text(encoding="utf-8")


class ChangesRefreshTests(unittest.TestCase):
    def test_the_refresh_button_exists_in_the_toolbar(self):
        toolbar = HTML.split('class="table-toolbar changes-toolbar"', 1)[1].split("</div>", 1)[0]
        self.assertIn('id="refresh-changes"', toolbar)

    def test_it_is_the_first_control_so_it_is_reachable(self):
        toolbar = HTML.split('class="table-toolbar changes-toolbar"', 1)[1].split("</div>", 1)[0]
        self.assertLess(toolbar.index('id="refresh-changes"'), toolbar.index('id="stage-selected"'))

    def test_the_existing_handler_is_now_live(self):
        # The binding predated the button; what matters is that the id it names
        # now exists, otherwise the null-safe bind() swallows it again.
        self.assertIn('bind("refresh-changes"', JS)
        self.assertEqual(JS.count('bind("refresh-changes"'), 1)

    def test_the_button_is_labelled(self):
        markup = HTML.split('id="refresh-changes"', 1)[1].split("</button>", 1)[0]
        self.assertTrue('title=' in markup or 'aria-label' in markup)

    def test_the_toolbar_still_holds_its_other_controls(self):
        toolbar = HTML.split('class="table-toolbar changes-toolbar"', 1)[1].split("</div>", 1)[0]
        for control in ("stage-selected", "unstage-selected", "stage-all", "unstage-all", "changes-summary"):
            self.assertIn(control, toolbar)

    def test_ids_are_still_unique(self):
        ids = re.findall(r'id="([a-z0-9-]+)"', HTML)
        self.assertEqual(len(ids), len(set(ids)), "duplicate id in index.html")


if __name__ == "__main__":
    unittest.main()
