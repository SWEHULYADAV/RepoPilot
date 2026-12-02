from __future__ import annotations

"""Everything this app writes must stay inside its own folder.

The owner's requirement is literal: deleting the application folder must take
every trace with it — no caches hiding in %LOCALAPPDATA%, no Python runtimes
in a shared uv directory, nothing that another project on the same stack could
trip over. These tests fail if a write path ever escapes again.
"""

from pathlib import Path
from types import SimpleNamespace
import os

import pytest

import backend.core.runtime as runtime
import backend.search.providers.browsercode as bc


@pytest.fixture
def portable_root(tmp_path, monkeypatch):
    """Pin the state directory at a throwaway root for the duration of a test."""
    monkeypatch.setenv("GRW_STATE_DIR", str(tmp_path / ".grw"))
    runtime.state_dir(refresh=True)
    yield tmp_path
    monkeypatch.delenv("GRW_STATE_DIR", raising=False)
    runtime.state_dir(refresh=True)


def test_state_dir_is_beside_the_app_and_never_in_the_user_profile(monkeypatch):
    monkeypatch.delenv("GRW_STATE_DIR", raising=False)
    path = runtime.state_dir(refresh=True)
    assert path == runtime.app_dir() / ".grw"
    assert path.is_relative_to(runtime.app_dir())
    for stray in ("AppData", ".config", ".local", ".cache"):
        assert stray not in path.parts, f"state escaped into {stray}: {path}"


def test_settings_and_logs_resolve_inside_the_state_dir(portable_root):
    from backend.observability import default_log_dir
    from backend.web import _settings_default_path

    state = runtime.state_dir()
    assert _settings_default_path().is_relative_to(state)
    assert default_log_dir().is_relative_to(state)


def test_model_caches_resolve_inside_the_state_dir(portable_root, monkeypatch):
    monkeypatch.delenv("BCODE_DEAD_MODELS_PATH", raising=False)
    monkeypatch.delenv("BCODE_MODEL_CACHE_PATH", raising=False)
    state = runtime.state_dir()
    assert bc._default_dead_models_path().is_relative_to(state)
    assert bc._default_model_cache_path().is_relative_to(state)


def test_child_process_env_redirects_every_shared_cache(portable_root):
    """uv's defaults are %LOCALAPPDATA%\\uv and ~/.cache — both are shared."""
    env = runtime.portable_child_env({"PATH": "x"})
    state = runtime.state_dir()
    redirected = [
        "UV_CACHE_DIR", "UV_PYTHON_INSTALL_DIR", "UV_TOOL_DIR", "UV_TOOL_BIN_DIR",
        "XDG_CACHE_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_CONFIG_HOME",
        "TEMP", "TMP", "TMPDIR",
    ]
    for key in redirected:
        assert key in env, f"{key} was left at its shared default"
        assert Path(env[key]).is_relative_to(state), f"{key} escaped to {env[key]}"
    assert env["PATH"] == "x", "the inherited environment must still come through"


class _PopenStub:
    """Just enough Popen for the provider's model call."""

    pid = 4242
    returncode = 0

    def communicate(self, timeout=None, input=None):
        return "ok", ""

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        return self.returncode

    def kill(self):
        self.returncode = -9

    def terminate(self):
        self.returncode = -15


def test_bcode_runs_with_the_confined_environment(portable_root, monkeypatch, tmp_path):
    exe = tmp_path / "bcode.exe"
    exe.write_text("stub")
    monkeypatch.setenv("BCODE_MODELS", "m1-free")
    verifier = bc.BrowserCodeVerifier(
        catalog_loader=lambda: {"data": [{"id": "m1-free"}]}, executable=str(exe),
        dead_models_path=tmp_path / "dead.json", model_cache_path=tmp_path / "cache.json",
    )
    seen: dict = {}

    def fake_popen(argv, **kwargs):
        seen.update(kwargs)
        return _PopenStub()

    # The model call is a Popen (not subprocess.run) so /api/cancel can stop it;
    # the confined environment it asserts on is passed the same way either way.
    monkeypatch.setattr(bc.subprocess, "Popen", fake_popen)
    verifier.run("task", configured_model="m1-free", timeout=5.0)
    state = runtime.state_dir()
    assert Path(seen["cwd"]).is_relative_to(state)
    assert Path(seen["env"]["UV_CACHE_DIR"]).is_relative_to(state)


@pytest.mark.skipif(os.name != "nt", reason="the installer is Windows-only for now")
def test_install_lands_in_the_app_folder_and_reports_progress(portable_root, monkeypatch):
    """The runtime goes to <root>/BCODE, and the bar actually moves."""
    import zipfile

    def fake_download(url, dest, *, timeout=120.0, on_progress=None):
        member = "uv.exe" if "uv" in url else "bcode.exe"
        with zipfile.ZipFile(dest, "w") as zf:
            zf.writestr(member, b"x" * 200_000)
        if on_progress:
            on_progress(5_000_000, 10_000_000)
            on_progress(10_000_000, 10_000_000)

    monkeypatch.setattr(bc, "_download", fake_download)
    seen: list[tuple[str, int]] = []
    result = bc.install_bcode(root=portable_root, on_progress=lambda phase, pct: seen.append((phase, pct)))

    assert Path(result["uv"]).is_relative_to(portable_root)
    assert Path(result["bcode"]).is_relative_to(portable_root)
    assert Path(result["uv"]).is_file() and Path(result["bcode"]).is_file()
    percents = [pct for _phase, pct in seen]
    assert percents == sorted(percents), f"progress went backwards: {seen}"
    assert percents[-1] == 100
    assert any("uv" in phase.lower() for phase, _ in seen)
    assert any("browsercode" in phase.lower() for phase, _ in seen)


@pytest.mark.skipif(os.name != "nt", reason="the installer is Windows-only for now")
def test_install_scratch_files_never_touch_the_system_temp(portable_root, monkeypatch):
    """A ~40 MB download must not land on C:\\ outside the app folder."""
    recorded: dict = {}
    real_tempdir = bc.tempfile.TemporaryDirectory

    def spy(*args, **kwargs):
        recorded["dir"] = kwargs.get("dir")
        return real_tempdir(*args, **kwargs)

    monkeypatch.setattr(bc.tempfile, "TemporaryDirectory", spy)
    monkeypatch.setattr(bc, "_download", lambda *a, **k: None)
    (portable_root / "BCODE" / ".uv" / "bin").mkdir(parents=True)
    (portable_root / "BCODE" / ".uv" / "bin" / "uv.exe").write_text("stub")
    (portable_root / "BCODE" / ".bcode" / "bin").mkdir(parents=True)
    (portable_root / "BCODE" / ".bcode" / "bin" / "bcode.exe").write_text("stub")

    bc.install_bcode(root=portable_root)
    assert recorded["dir"] is not None, "TemporaryDirectory used the system temp folder"
    assert Path(recorded["dir"]).is_relative_to(runtime.state_dir())
