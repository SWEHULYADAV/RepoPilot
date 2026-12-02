from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import types
import unittest

from backend.desktop import DesktopBridge, launch_desktop
from backend.version import VERSION
from backend.web import Application


class FakeWindow:
    def __init__(self):
        self.dialog_calls = []

    def create_file_dialog(self, dialog_type, allow_multiple=False):
        self.dialog_calls.append((dialog_type, allow_multiple))
        return ["/tmp/example-project"]


class FakeWebview:
    FOLDER_DIALOG = "folder"

    def __init__(self):
        self.window = FakeWindow()
        self.create_args = None
        self.started = False

    def create_window(self, *args, **kwargs):
        self.create_args = (args, kwargs)
        return self.window

    def start(self, *args, **kwargs):
        self.started = True


class DesktopLauncherTests(unittest.TestCase):
    def test_desktop_bridge_returns_selected_folder(self):
        fake = FakeWebview()
        bridge = DesktopBridge(fake)
        bridge._window = fake.window
        self.assertEqual(bridge.choose_folder(), "/tmp/example-project")

    def test_desktop_bridge_open_url_allows_http_only(self):
        import backend.desktop as desktop_module
        opened = []
        original = desktop_module.webbrowser.open
        desktop_module.webbrowser.open = lambda url: opened.append(url) or True
        try:
            bridge = DesktopBridge(FakeWebview())
            self.assertTrue(bridge.open_url("https://github.com/owner/repo"))
            self.assertEqual(opened, ["https://github.com/owner/repo"])
            for bad in (None, "", "   ", "javascript:alert(1)", "file:///etc/passwd",
                        "https://user:pass@github.com/owner", "ftp://example.com/x"):
                self.assertFalse(bridge.open_url(bad), bad)
            self.assertEqual(len(opened), 1)
        finally:
            desktop_module.webbrowser.open = original

    def test_launch_desktop_binds_loopback_and_registers_bridge(self):
        fake = FakeWebview()
        with tempfile.TemporaryDirectory() as td:
            app = Application(settings_path=Path(td) / "settings.json")
            result = launch_desktop(app, webview_module=fake)
        self.assertEqual(result, 0)
        self.assertTrue(fake.started)
        self.assertIsNotNone(fake.create_args)
        args, kwargs = fake.create_args
        self.assertEqual(args[0], "GitRepoWorkbench")
        self.assertTrue(args[1].startswith("http://127.0.0.1:"))
        self.assertIsInstance(kwargs.get("js_api"), DesktopBridge)

    def test_app_self_test_is_non_interactive_and_machine_readable(self):
        proc = subprocess.run(
            [sys.executable, "app.py", "--self-test"],
            cwd=Path(__file__).resolve().parents[1],
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        data = json.loads(proc.stdout)
        self.assertEqual(data["version"], VERSION)
        self.assertTrue(data["python_ok"])
        self.assertIn("git", data)
        self.assertNotIn("token", json.dumps(data).lower())


if __name__ == "__main__":
    unittest.main()

def test_js_bridge_exposes_only_callables_so_the_window_cannot_hang():
    """Regression guard for the "(Not Responding)" window.

    pywebview builds `window.pywebview.api` by walking dir() of the bridge and
    recursing into every public non-callable attribute that has a __module__
    (webview/util.py: get_functions). The bridge used to hold the webview
    module and the Window object as public attributes, so that walk never
    terminated: the JS object was never generated, the window never finished
    loading, and Windows painted it as not responding. Any public non-callable
    added here brings the hang straight back.
    """
    import inspect

    bridge = DesktopBridge(types.SimpleNamespace(FileDialog=None))
    bridge._window = types.SimpleNamespace(create_file_dialog=lambda *a, **k: None)
    public = [name for name in dir(bridge) if not name.startswith("_")]
    assert public, "the bridge must still expose its methods"
    walked = [
        name for name in public
        if not (inspect.ismethod(getattr(bridge, name)) or inspect.isfunction(getattr(bridge, name)))
    ]
    assert walked == [], (
        f"public non-callable attributes on the JS bridge: {walked} - pywebview will recurse into them and the window will hang"
    )


def test_bridge_still_works_through_its_private_handles():
    calls = []

    class _Win:
        def create_file_dialog(self, kind, allow_multiple=False):
            calls.append((kind, allow_multiple))
            return [r"C:\chosen"]

    module = types.SimpleNamespace(FileDialog=types.SimpleNamespace(FOLDER="folder"))
    bridge = DesktopBridge(module)
    bridge._window = _Win()
    assert bridge.choose_folder() == r"C:\chosen"
    assert calls == [("folder", False)]
