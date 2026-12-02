from __future__ import annotations

"""A second launch must hand over to the window that is already open.

Double-clicking the EXE again used to start a whole second app: another
loopback server on another port, a second WebView2 profile, and two processes
writing the same settings file — the kind of thing that silently loses a
favorite or a recent project. The guard is a named mutex, so Windows releases
it even if the first process is killed and a stale lock cannot lock anyone out.
"""

import os
import uuid

import pytest

import app as app_module
from backend.core.runtime import SingleInstance


@pytest.mark.skipif(os.name != "nt", reason="the guard is a Windows named mutex")
def test_second_holder_of_the_same_name_is_refused():
    name = f"Local\\GitRepoWorkbench-test-{uuid.uuid4().hex}"
    first, second = SingleInstance(name), SingleInstance(name)
    try:
        assert first.acquire() is True
        assert second.acquire() is False, "two instances both believed they were first"
    finally:
        first.release()
        second.release()


@pytest.mark.skipif(os.name != "nt", reason="the guard is a Windows named mutex")
def test_the_name_is_free_again_after_release():
    name = f"Local\\GitRepoWorkbench-test-{uuid.uuid4().hex}"
    first = SingleInstance(name)
    assert first.acquire() is True
    first.release()
    second = SingleInstance(name)
    try:
        assert second.acquire() is True
    finally:
        second.release()


def test_release_is_safe_to_call_without_acquiring():
    SingleInstance("Local\\never-acquired").release()  # must not raise


def test_a_second_launch_raises_the_open_window_instead_of_serving(monkeypatch):
    """No server, no window — just focus what is already on screen."""
    monkeypatch.setitem(app_module.main.__globals__, "SingleInstance", _Taken)
    focused = {}
    monkeypatch.setitem(app_module.main.__globals__, "find_app_window", lambda: 4242)
    monkeypatch.setitem(app_module.main.__globals__, "activate_window",
                        lambda hwnd: focused.setdefault("hwnd", hwnd) is None or True)

    def _must_not_run(*args, **kwargs):
        raise AssertionError("a second instance started a server")

    monkeypatch.setitem(app_module.main.__globals__, "desktop_mode", _must_not_run)
    monkeypatch.setitem(app_module.main.__globals__, "browser_mode", _must_not_run)
    assert app_module.main([]) == 0
    assert focused["hwnd"] == 4242


def test_the_guard_can_be_switched_off_for_a_deliberate_second_copy(monkeypatch):
    monkeypatch.setitem(app_module.main.__globals__, "SingleInstance", _Taken)
    ran = {}

    def _desktop(app, args):
        ran["desktop"] = True
        return 0

    monkeypatch.setitem(app_module.main.__globals__, "desktop_mode", _desktop)
    assert app_module.main(["--no-single-instance"]) == 0
    assert ran.get("desktop") is True


class _Taken:
    """A guard that always reports another instance already holds the name."""

    def __init__(self, *args, **kwargs):
        self.is_first = False

    def acquire(self) -> bool:
        return False

    def release(self) -> None:
        return None
