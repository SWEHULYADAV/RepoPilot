"""Native folder picker.

The default shell is a Chromium app window, which cannot open an OS folder
picker from the page. The backend is a desktop process on the same machine, so
it opens the dialog and hands the path back. These tests cover the plumbing;
the dialog itself is driven in a child process and is never opened here.
"""

from __future__ import annotations

from pathlib import Path
import os
import subprocess
import sys
import tempfile
import unittest

import backend.dialogs as dialogs
from backend.dialogs import PICK_SENTINEL, pick_folder_via_subprocess, picker_command
from backend.web import Application

ROOT = Path(__file__).resolve().parents[1]


class _Completed:
    def __init__(self, stdout: str = "", stderr: str = ""):
        self.stdout = stdout
        self.stderr = stderr
        self.returncode = 0


class PickerCommandTests(unittest.TestCase):
    def test_source_run_invokes_app_py(self):
        cmd = picker_command()
        self.assertEqual(cmd[0], sys.executable)
        self.assertTrue(cmd[-2].endswith("app.py"), cmd)
        self.assertEqual(cmd[-1], "--pick-folder")

    def test_frozen_build_invokes_itself(self):
        original = getattr(sys, "frozen", None)
        sys.frozen = True  # type: ignore[attr-defined]
        try:
            self.assertEqual(picker_command(), [sys.executable, "--pick-folder"])
        finally:
            if original is None:
                del sys.frozen  # type: ignore[attr-defined]
            else:
                sys.frozen = original  # type: ignore[attr-defined]


class PickerSubprocessTests(unittest.TestCase):
    def _patch_run(self, fn):
        original = dialogs.subprocess.run
        dialogs.subprocess.run = fn
        self.addCleanup(lambda: setattr(dialogs.subprocess, "run", original))

    def test_reads_the_sentinel_line_and_ignores_other_output(self):
        seen: dict = {}

        def fake_run(cmd, **kw):
            seen["cmd"] = cmd
            return _Completed("some unrelated chatter\n" + PICK_SENTINEL + r"C:\Projects\demo" + "\n")

        self._patch_run(fake_run)
        self.assertEqual(pick_folder_via_subprocess(), r"C:\Projects\demo")
        self.assertIn("--pick-folder", seen["cmd"])

    def test_start_directory_is_passed_through(self):
        seen: dict = {}

        def fake_run(cmd, **kw):
            seen["cmd"] = cmd
            return _Completed(PICK_SENTINEL + "\n")

        self._patch_run(fake_run)
        self.assertEqual(pick_folder_via_subprocess(r"C:\Start"), "")
        self.assertEqual(seen["cmd"][-1], r"C:\Start")

    def test_cancelled_dialog_reports_no_path(self):
        self._patch_run(lambda cmd, **kw: _Completed(PICK_SENTINEL + "\n"))
        self.assertEqual(pick_folder_via_subprocess(), "")

    def test_a_dialog_that_never_returns_does_not_hang_the_caller(self):
        def fake_run(cmd, **kw):
            raise subprocess.TimeoutExpired(cmd, kw.get("timeout", 1))

        self._patch_run(fake_run)
        self.assertEqual(pick_folder_via_subprocess(), "")

    def test_missing_interpreter_degrades_quietly(self):
        def fake_run(cmd, **kw):
            raise OSError("not found")

        self._patch_run(fake_run)
        self.assertEqual(pick_folder_via_subprocess(), "")


class PickerEndpointTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.app = Application(settings_path=Path(self.tmp.name) / "settings.json")

    def dispatch(self, body):
        return self.app.dispatch("POST", "/api/dialog/pick-folder", body=body, host="127.0.0.1:4711", token=self.app.api_token)

    def test_endpoint_returns_the_chosen_path(self):
        import backend.web as web

        original = web.pick_folder
        web.pick_folder = lambda initial="": r"D:\work\repo"
        self.addCleanup(lambda: setattr(web, "pick_folder", original))
        status, payload = self.dispatch({})
        self.assertEqual(status, 200)
        self.assertEqual(payload, {"path": r"D:\work\repo", "cancelled": False})

    def test_endpoint_reports_cancellation(self):
        import backend.web as web

        original = web.pick_folder
        web.pick_folder = lambda initial="": ""
        self.addCleanup(lambda: setattr(web, "pick_folder", original))
        status, payload = self.dispatch({})
        self.assertEqual(status, 200)
        self.assertTrue(payload["cancelled"])
        self.assertEqual(payload["path"], "")

    def test_unknown_fields_are_rejected(self):
        status, _ = self.dispatch({"initial": ".", "surprise": 1})
        self.assertEqual(status, 400)


class PickerStrategyTests(unittest.TestCase):
    """Windows gets the shell dialog in-process; everything else shells out.

    The fallback re-runs this application to host a Tk dialog, which in the
    packaged build means unpacking the one-file EXE again — several seconds
    every time the user clicks "Choose…". The shell dialog costs nothing, so
    it is tried first and the subprocess is kept for when it cannot run.
    """

    def setUp(self):
        if os.name != "nt":
            self.skipTest("the shell folder dialog is Windows-only")
        self.original_native = dialogs.pick_folder_native
        self.original_sub = dialogs.pick_folder_via_subprocess
        self.addCleanup(lambda: setattr(dialogs, "pick_folder_native", self.original_native))
        self.addCleanup(lambda: setattr(dialogs, "pick_folder_via_subprocess", self.original_sub))

    def test_windows_uses_the_shell_dialog_first(self):
        calls = []

        def native(initial="", owner_hwnd=0):
            calls.append("native")
            return r"C:\picked"

        dialogs.pick_folder_native = native
        dialogs.pick_folder_via_subprocess = lambda initial="": calls.append("subprocess") or ""
        self.assertEqual(dialogs.pick_folder(), r"C:\picked")
        self.assertEqual(calls, ["native"], "the child process must not be started when COM works")

    def test_a_refusing_shell_dialog_falls_back_to_the_child_process(self):
        def boom(initial="", owner_hwnd=0):
            raise OSError("COM unavailable")

        dialogs.pick_folder_native = boom
        dialogs.pick_folder_via_subprocess = lambda initial="": r"D:\fallback"
        self.assertEqual(dialogs.pick_folder(), r"D:\fallback")


class FrontendPickerContractTests(unittest.TestCase):
    def test_ui_asks_the_backend_instead_of_telling_the_user_to_paste(self):
        js = (ROOT / "frontend" / "app.js").read_text(encoding="utf-8")
        self.assertIn("/api/dialog/pick-folder", js)
        self.assertNotIn("Native folder picker is available in the desktop build", js)
        # The pywebview shell still uses its own dialog when it is the host.
        self.assertIn("window.pywebview.api.choose_folder", js)


if __name__ == "__main__":
    unittest.main()
