from __future__ import annotations

"""Tests for runtime-mode selection and WebView2 engine hardening.

This is a desktop app, so every launch — the EXE and `python app.py` alike —
defaults to the app window rather than a tab in whatever browser happens to
be running. `--browser` still forces a tab, and `--desktop` must never start
a legacy MSHTML window: it degrades to browser mode with a clear message.
"""

import argparse
import types
from pathlib import Path

import backend.core.runtime as runtime

import backend.desktop as desktop_module
from app import main as app_main
from backend.desktop import _webview2_runtime_present, launch_desktop, runtime_mode


def _args(**kw) -> argparse.Namespace:
    return argparse.Namespace(desktop=kw.get("desktop", False), browser=kw.get("browser", False))


def test_default_mode_is_the_app_window_without_flags(monkeypatch):
    """Source runs open the app window too — it is a desktop app."""
    monkeypatch.setattr(desktop_module.sys, "frozen", False, raising=False)
    assert runtime_mode(_args()) == "desktop"
    assert runtime_mode(_args(browser=True)) == "browser"


def test_frozen_standalone_defaults_to_desktop(monkeypatch):
    """A double-clicked EXE must open the app window, not a browser tab."""
    monkeypatch.setattr(desktop_module.sys, "frozen", True, raising=False)
    assert runtime_mode(_args()) == "desktop"
    # Explicit flags still win over the frozen default.
    assert runtime_mode(_args(browser=True)) == "browser"


def test_explicit_flags_win():
    assert runtime_mode(_args(desktop=True)) == "desktop"
    assert runtime_mode(_args(browser=True)) == "browser"


def test_runtime_mode_survives_missing_namespace_attributes():
    assert runtime_mode(argparse.Namespace()) == "desktop"
    assert runtime_mode(object()) == "desktop"


class _FakeWebviewOK:
    """Stands in for pywebview with a working modern engine."""

    class FileDialog:
        FOLDER = "folder"

    def __init__(self):
        self.started = False
        self.create_args = None
        self.window = types.SimpleNamespace()

    def create_window(self, *args, **kwargs):
        self.create_args = (args, kwargs)
        return self.window

    def start(self, *args, **kwargs):
        self.started = True


def _stub_application():
    return types.SimpleNamespace(shutdown=lambda: None, server_close=lambda: None)


def test_launch_app_window_runs_edge_and_cleans_up(monkeypatch, tmp_path):
    """The standalone shell must launch Edge with --app and clean up on exit."""
    launched = {}

    class _Proc:
        def wait(self):
            return 0

        def poll(self):
            return 0  # process exited immediately (Edge relaunch handoff)

        def terminate(self):
            pass

    monkeypatch.setattr(desktop_module, "_find_edge", lambda: "C:/fake/msedge.exe")
    monkeypatch.setattr(desktop_module, "start_server", lambda *a, **k: types.SimpleNamespace(
        server_address=("127.0.0.1", 8765),
        serve_forever=lambda *a, **k: None,
        shutdown=lambda: None,
        server_close=lambda: None,
    ))
    monkeypatch.setattr(desktop_module, "_wait_until_ready", lambda url, **k: True)
    monkeypatch.setattr(desktop_module, "_app_window_visible", lambda: False)
    monkeypatch.setenv("GRW_STATE_DIR", str(tmp_path / ".grw"))
    runtime.state_dir(refresh=True)
    def _fake_popen(cmd, **kwargs):
        launched["cmd"] = cmd
        return _Proc()

    monkeypatch.setattr(desktop_module.subprocess, "Popen", _fake_popen)
    code = desktop_module.launch_app_window(_stub_application())
    assert code == 0
    cmd = launched["cmd"]
    assert cmd[0] == "C:/fake/msedge.exe"
    assert any(str(a).startswith("--app=http://127.0.0.1:8765") for a in cmd)
    profile = [str(a) for a in cmd if str(a).startswith("--user-data-dir=")]
    assert len(profile) == 1
    # The browser profile belongs inside `.grw/`, not the system temp folder:
    # nothing this app writes may outlive a deletion of its own folder. It is
    # kept (not wiped) so the theme and any sign-in survive a restart.
    profile_path = Path(profile[0].split("=", 1)[1])
    assert profile_path.is_relative_to(runtime.state_dir())
    monkeypatch.delenv("GRW_STATE_DIR", raising=False)
    runtime.state_dir(refresh=True)


def test_launch_app_window_returns_minus_two_without_edge(monkeypatch):
    monkeypatch.setattr(desktop_module, "_find_edge", lambda: "")
    assert desktop_module.launch_app_window(_stub_application()) == -2


def test_launch_desktop_starts_shell_when_runtime_present(monkeypatch):
    fake = _FakeWebviewOK()
    monkeypatch.setattr(desktop_module, "_webview2_runtime_present", lambda module: True)
    code = launch_desktop(webview_module=fake)
    assert code == 0
    assert fake.started
    args, _ = fake.create_args
    assert args[0] == "GitRepoWorkbench"
    assert args[1].startswith("http://127.0.0.1:")


def test_launch_desktop_refuses_legacy_engine_and_reports(monkeypatch, capsys):
    fake = _FakeWebviewOK()
    monkeypatch.setattr(desktop_module, "_webview2_runtime_present", lambda module: False)
    code = launch_desktop(webview_module=fake)
    assert code == -1
    assert fake.started is False
    out = capsys.readouterr().out.lower()
    assert "webview2" in out
    assert "browser mode" in out


def test_app_main_falls_back_to_browser_after_refusal(monkeypatch, capsys):
    # --desktop with no Edge app-window and a missing runtime: app.main must
    # degrade to browser mode.
    monkeypatch.setitem(app_main.__globals__, "launch_app_window", lambda app: -2)
    monkeypatch.setattr(desktop_module, "_webview2_runtime_present", lambda module: False)
    started = {}
    real_browser = app_main.__globals__["browser_mode"]

    def spy_browser(app, **kwargs):
        started["called"] = True
        return 0  # do not actually serve

    # Stub the server so browser_mode returns without binding a socket.
    class _StubServer:
        server_address = ("127.0.0.1", 0)

        def serve_forever(self, *a, **k):
            return None

        def server_close(self, *a, **k):
            return None

    monkeypatch.setitem(app_main.__globals__, "browser_mode", spy_browser)
    monkeypatch.setattr("app.start_server", lambda *a, **k: _StubServer())
    try:
        # --no-single-instance: the guard is a real named mutex, so a copy of
        # the app running on this machine would otherwise send main() down the
        # "already running" path and this test would assert on the wrong thing.
        code = app_main(["--desktop", "--no-open", "--no-single-instance"])
    finally:
        monkeypatch.setitem(app_main.__globals__, "browser_mode", real_browser)
    assert code == 0
    assert started.get("called") is True
    out = capsys.readouterr().out.lower()
    assert "continuing in browser mode" in out


def test_webview2_probe_is_safe_off_windows(monkeypatch):
    monkeypatch.setattr(desktop_module.os, "name", "posix", raising=False)
    assert _webview2_runtime_present(None) is True
