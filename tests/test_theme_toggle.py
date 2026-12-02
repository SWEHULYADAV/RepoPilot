"""The theme toggle is an icon-only button in the header.

Two things it must not lose when it stops being a text button: an accessible
name (a bare icon is invisible to a screen reader and to anyone hovering),
and a visible control that stays the same size in both themes.
"""

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HTML = (ROOT / "frontend" / "index.html").read_text(encoding="utf-8")
CSS = (ROOT / "frontend" / "styles.css").read_text(encoding="utf-8")
JS = (ROOT / "frontend" / "app.js").read_text(encoding="utf-8")


def _toggle_markup() -> str:
    start = HTML.index('id="theme-toggle"')
    return HTML[start:HTML.index("</button>", start)]


class ThemeToggleIconTests(unittest.TestCase):
    def test_the_toggle_is_an_icon_button_not_a_text_button(self):
        markup = _toggle_markup()
        self.assertIn('class="secondary icon-button"', markup)
        # The old label was the only content; it must not come back as the
        # visible text or the button grows a stray word next to the icon.
        self.assertNotIn(">Dark mode</button>", markup)

    def test_both_icons_exist_so_the_theme_can_switch_without_reloading(self):
        markup = _toggle_markup()
        self.assertEqual(markup.count("<svg"), 2)
        self.assertIn("theme-icon-dark", markup)
        self.assertIn("theme-icon-light", markup)

    def test_the_icons_show_the_mode_you_would_switch_to(self):
        css = CSS
        # In the light theme the moon (switch to dark) is the one shown.
        # The selectors have to out-specify `.icon-button .nav-icon`, which
        # also sets `display: block` -- a plain class lost to it, so both icons
        # rendered at once.
        self.assertIn(".icon-button .theme-icon-light { display: none; }", css)
        self.assertIn('html[data-theme="dark"] .icon-button .theme-icon-dark { display: none; }', css)
        self.assertIn('html[data-theme="dark"] .icon-button .theme-icon-light { display: block; }', css)

    def test_the_icons_are_hidden_from_screen_readers(self):
        self.assertEqual(_toggle_markup().count('aria-hidden="true"'), 2)
        self.assertIn("focusable=\"false\"", _toggle_markup())

    def test_the_control_keeps_an_accessible_name_that_tracks_the_theme(self):
        markup = _toggle_markup()
        self.assertIn('class="sr-only theme-label"', markup)
        self.assertIn("Switch to dark theme", markup)
        self.assertIn("Switch to ${dark?\"light\":\"dark\"} theme", JS)

    def test_paint_theme_updates_the_name_instead_of_rewriting_the_icons(self):
        start = JS.index("function paintTheme()")
        block = JS[start:JS.index("function toggleTheme", start)]
        self.assertIn("theme-label", block)
        self.assertIn("aria-label", block)
        # Rewriting innerHTML would drop the two-SVG structure on first toggle.
        self.assertNotIn("innerHTML", block)

    def test_an_icon_button_has_a_fixed_size_so_the_header_does_not_jitter(self):
        rule = re.search(r"\.icon-button \{([^}]*)\}", CSS)
        self.assertIsNotNone(rule, "no .icon-button rule")
        self.assertIn("width:", rule.group(1))
        self.assertIn("padding: 0", rule.group(1))
        self.assertIn(".icon-button .nav-icon {", CSS)


if __name__ == "__main__":
    unittest.main()
