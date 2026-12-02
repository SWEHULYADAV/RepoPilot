import json
import os
import tempfile
import zipfile
from pathlib import Path
import pytest
from backend.search.providers.browsercode import (
    BrowserCodeVerifier, is_zero_cost_model, _discover_executable, _extract_member, install_bcode,
)
from backend.search.providers.agent_reach import AgentReachBridge


def _write_zip(zip_path: Path, member_path: str, content: bytes = b"stub-binary") -> Path:
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr(member_path, content)
    return zip_path


def test_extract_member_finds_file_regardless_of_zip_folder_nesting(tmp_path):
    zip_path = _write_zip(tmp_path / "a.zip", "release/win64/uv.exe", b"fake-uv")
    dest = tmp_path / "out" / "uv.exe"
    _extract_member(zip_path, "uv.exe", dest)
    assert dest.read_bytes() == b"fake-uv"


def test_extract_member_raises_when_member_missing(tmp_path):
    zip_path = _write_zip(tmp_path / "a.zip", "release/win64/something-else.txt")
    with pytest.raises(ValueError):
        _extract_member(zip_path, "uv.exe", tmp_path / "out" / "uv.exe")


def test_install_bcode_refuses_on_non_windows(monkeypatch, tmp_path):
    monkeypatch.setattr(os, "name", "posix")
    with pytest.raises(ValueError, match="Windows"):
        install_bcode(root=tmp_path)


def test_install_bcode_skips_download_when_already_present(monkeypatch, tmp_path):
    monkeypatch.setattr(os, "name", "nt")
    uv_bin = tmp_path / "BCODE" / ".uv" / "bin" / "uv.exe"
    bcode_bin = tmp_path / "BCODE" / ".bcode" / "bin" / "bcode.exe"
    uv_bin.parent.mkdir(parents=True); uv_bin.write_text("already-here")
    bcode_bin.parent.mkdir(parents=True); bcode_bin.write_text("already-here")

    def boom(*a, **k):
        raise AssertionError("_download should not be called when files already exist")
    import backend.search.providers.browsercode as bc
    monkeypatch.setattr(bc, "_download", boom)
    result = install_bcode(root=tmp_path)
    assert result == {"uv": str(uv_bin), "bcode": str(bcode_bin)}


def test_install_bcode_downloads_missing_pieces(monkeypatch, tmp_path):
    monkeypatch.setattr(os, "name", "nt")
    import backend.search.providers.browsercode as bc

    def fake_download(url, dest, *, timeout=120.0, on_progress=None):
        member = "uv.exe" if "uv" in url else "bcode.exe"
        _write_zip(dest, member, b"real-stub")  # _download normally writes the zip straight to `dest`

    monkeypatch.setattr(bc, "_download", fake_download)
    result = install_bcode(root=tmp_path)
    assert Path(result["uv"]).read_bytes() == b"real-stub"
    assert Path(result["bcode"]).read_bytes() == b"real-stub"


def test_discover_executable_prefers_env_override(monkeypatch, tmp_path):
    monkeypatch.setenv("BCODE_BIN", "/custom/path/bcode")
    assert _discover_executable(root=tmp_path) == "/custom/path/bcode"


def test_discover_executable_finds_portable_bcode_install(monkeypatch, tmp_path):
    monkeypatch.delenv("BCODE_BIN", raising=False)
    name = "bcode.exe" if os.name == "nt" else "bcode"
    portable = tmp_path / "BCODE" / ".bcode" / "bin"
    portable.mkdir(parents=True)
    (portable / name).write_text("stub")
    assert _discover_executable(root=tmp_path) == str(portable / name)


def test_discover_executable_falls_back_to_system_path(monkeypatch, tmp_path):
    monkeypatch.delenv("BCODE_BIN", raising=False)
    monkeypatch.setattr("shutil.which", lambda name: None)
    assert _discover_executable(root=tmp_path) == "bcode"


def test_zero_cost_model_requires_both_input_and_output_zero():
    assert is_zero_cost_model({"id":"free", "cost":{"input":0,"output":0}})
    assert not is_zero_cost_model({"id":"paid", "cost":{"input":0.1,"output":0}})
    assert not is_zero_cost_model({"id":"unknown"})


def test_browsercode_disables_unverified_configured_model(tmp_path):
    v = BrowserCodeVerifier(catalog_loader=lambda: {"data": [{"id":"big-pickle", "cost":{"input":0,"output":0}}]},
                            dead_models_path=tmp_path / "dead.json", model_cache_path=tmp_path / "cache.json")
    status = v.status(configured_model="openai/gpt-paid", bcode_available=True)
    assert status["enabled"] is False
    assert status["reason"] == "model-not-verified-free"


def test_browsercode_enables_only_catalog_verified_free_model(tmp_path):
    v = BrowserCodeVerifier(catalog_loader=lambda: {"models": [{"id":"big-pickle", "pricing":{"input":0,"output":0}}]},
                            dead_models_path=tmp_path / "dead.json", model_cache_path=tmp_path / "cache.json")
    status = v.status(configured_model="big-pickle", bcode_available=True)
    assert status["enabled"] is True
    assert status["model"] == "big-pickle"


def test_catalog_failure_disables_browsercode_not_fallback_to_name(tmp_path):
    def broken():
        raise OSError("offline")
    v = BrowserCodeVerifier(catalog_loader=broken, dead_models_path=tmp_path / "dead.json",
                            model_cache_path=tmp_path / "missing-cache.json")
    status = v.status(configured_model="mimo-free", bcode_available=True)
    assert status["enabled"] is False
    assert "catalog" in status["reason"]


def test_agent_reach_only_runs_doctor_and_strips_secrets():
    calls = []
    def runner(argv, *, env, timeout):
        calls.append((argv, env, timeout))
        return 0, json.dumps({"reddit":{"status":"ok","active_backend":"rdt-cli"}}), ""
    bridge = AgentReachBridge(runner=runner, executable="agent-reach")
    status = bridge.doctor(parent_env={"PATH":"/bin", "GH_TOKEN":"secret", "TWITTER_AUTH_TOKEN":"cookie", "HOME":"/tmp/home"})
    assert calls[0][0] == ["agent-reach", "doctor", "--json"]
    assert "GH_TOKEN" not in calls[0][1]
    assert "TWITTER_AUTH_TOKEN" not in calls[0][1]
    assert status["available"] is True
    assert status["channels"]["reddit"]["active_backend"] == "rdt-cli"


def test_agent_reach_malformed_output_degrades_safely():
    bridge = AgentReachBridge(runner=lambda argv, **kw: (1, "not-json", "bad"), executable="agent-reach")
    status = bridge.doctor(parent_env={"PATH":"/bin"})
    assert status["available"] is False
    assert status["channels"] == {}


class _FakeProc:
    """A stand-in for the Popen that runs bcode.

    `run()` used `subprocess.run`, which has no handle for /api/cancel to stop,
    so the model call is a Popen now. Only the surface the provider touches is
    implemented: communicate() for the output and poll()/returncode for the exit
    status.
    """

    def __init__(self, returncode, stdout, stderr):
        self.returncode = returncode
        self.pid = 4242
        self._stdout = stdout
        self._stderr = stderr

    def communicate(self, timeout=None, input=None):
        return self._stdout, self._stderr

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        return self.returncode

    def kill(self):
        self.returncode = -9

    def terminate(self):
        self.returncode = -15


def _pool_env(monkeypatch, models="", single="", **extra):
    for key in ("BCODE_MODELS", "BCODE_MODEL", "BCODE_AUTO_DISCOVER", "BCODE_VERIFY_BEFORE_RUN",
                "BCODE_DEAD_COOLDOWN_HOURS", "BCODE_DEAD_MODELS_PATH", "BCODE_MODEL_CACHE_PATH",
                "BCODE_AUTO_DISCOVER_LIMIT", "BCODE_LAST_GOOD_PATH"):
        monkeypatch.delenv(key, raising=False)
    # Point the last-good-model file somewhere private. Clearing the override
    # above makes it fall back to state_dir()/last_good_model.txt, which is
    # shared with the real app and with every other test -- so whether
    # build_pool() put "m1-free" or "m2-free" first depended on which test had
    # run before this one. Verified: writing m1-free into that file makes
    # test_build_pool_keeps_order_skips_paid_and_deb fail on its own.
    monkeypatch.setenv("BCODE_LAST_GOOD_PATH",
                       str(Path(tempfile.mkdtemp()) / "last_good_model.txt"))
    if models:
        monkeypatch.setenv("BCODE_MODELS", models)
    if single:
        monkeypatch.setenv("BCODE_MODEL", single)
    # Auto-discovery defaults to ON so a fresh install has a working pool, but
    # these tests assert the configured-pool behaviour specifically and expect
    # no extra ids, so they switch discovery off.
    monkeypatch.setenv("BCODE_AUTO_DISCOVER", "0")
    for key, value in extra.items():
        monkeypatch.setenv(key, value)


def _free_catalog():
    return {"data": [
        {"id": "m1-free", "cost": {"input": 0, "output": 0}},
        {"id": "m2-free", "cost": {"input": 0, "output": 0}},
        {"id": "paid", "cost": {"input": 1, "output": 0}},
    ]}


def test_pool_parses_models_then_single_in_order(monkeypatch, tmp_path):
    _pool_env(monkeypatch, models="opencode/m1-free, m2-free, M1-FREE ", single="m2-free")
    v = BrowserCodeVerifier(catalog_loader=lambda: _free_catalog(), executable="bcode",
                            dead_models_path=tmp_path / "dead.json", model_cache_path=tmp_path / "cache.json")
    assert v.configured_pool() == ["opencode/m1-free", "m2-free", "M1-FREE"]


def test_build_pool_keeps_order_skips_paid_and_dead(monkeypatch, tmp_path):
    _pool_env(monkeypatch, models="paid,m2-free,m1-free")
    v = BrowserCodeVerifier(catalog_loader=lambda: _free_catalog(), executable="bcode",
                            dead_models_path=tmp_path / "dead.json", model_cache_path=tmp_path / "cache.json")
    assert v.build_pool() == ["m2-free", "m1-free"]
    v.add_dead_model("m2-free")
    assert v.build_pool() == ["m1-free"]
    assert v.pool_status(bcode_available=True)["model"] == "m1-free"


def test_dead_cooldown_expires(monkeypatch, tmp_path):
    import json as _json
    from datetime import datetime, timezone
    monkeypatch.setenv("BCODE_DEAD_COOLDOWN_HOURS", "0.0001")  # ~0.36s
    dead = tmp_path / "dead.json"
    old = (datetime.now(timezone.utc).timestamp() - 3600)
    dead.write_text(_json.dumps([{"model": "m1-free", "dead_at": datetime.fromtimestamp(old, tz=timezone.utc).isoformat()}]),
                    encoding="utf-8")
    v = BrowserCodeVerifier(catalog_loader=lambda: _free_catalog(), executable="bcode",
                            dead_models_path=dead, model_cache_path=tmp_path / "cache.json")
    assert v.get_dead_models() == []


def test_catalog_failure_falls_back_to_fresh_persistent_cache(monkeypatch, tmp_path):
    import json as _json
    from datetime import datetime, timezone
    _pool_env(monkeypatch, models="m1-free")
    cache = tmp_path / "cache.json"
    cache.write_text(_json.dumps({"fetched_at": datetime.now(timezone.utc).isoformat(), "catalog": _free_catalog()}),
                     encoding="utf-8")

    def broken():
        raise OSError("offline")

    v = BrowserCodeVerifier(catalog_loader=broken, executable="bcode",
                            dead_models_path=tmp_path / "dead.json", model_cache_path=cache)
    assert v.build_pool() == ["m1-free"]


def test_run_with_fallback_tries_next_and_marks_dead(monkeypatch, tmp_path):
    _pool_env(monkeypatch, models="m1-free,m2-free")
    calls = []

    v = BrowserCodeVerifier(catalog_loader=lambda: _free_catalog(), executable="bcode",
                            dead_models_path=tmp_path / "dead.json", model_cache_path=tmp_path / "cache.json")

    def fake_run(prompt, *, configured_model, timeout=45.0):
        calls.append(configured_model)
        if configured_model == "m1-free":
            return {"ok": False, "status": {"enabled": True, "model": "m1-free"}, "error": "400 unknown model id"}
        return {"ok": True, "status": {"enabled": True, "model": "m2-free"}, "result": {"text": "hello"}}

    monkeypatch.setattr(v, "run", fake_run)
    out = v.run_with_fallback("do work", models=["m1-free", "m2-free"], timeout=5.0)
    assert out["ok"] is True
    assert calls == ["m1-free", "m2-free"]
    assert "m1-free" in v.get_dead_models()


def _live_shaped_catalog():
    # Live Zen shape: id/object/created/owned_by only, no pricing fields.
    def entry(mid):
        return {"id": mid, "object": "model", "created": 1789042468, "owned_by": "opencode"}
    return {"object": "list", "data": [entry(m) for m in (
        "claude-opus-5", "gpt-5", "big-pickle", "deepseek-v4-flash-free",
        "muse-spark-1.2-contributor-free", "mimo-v2.5-free",
    )]}


def test_live_catalog_without_pricing_admits_only_free_suffix(monkeypatch, tmp_path):
    _pool_env(monkeypatch, models="gpt-5,mimo-v2.5-free,big-pickle")
    v = BrowserCodeVerifier(catalog_loader=lambda: _live_shaped_catalog(), executable="bcode",
                            dead_models_path=tmp_path / "dead.json", model_cache_path=tmp_path / "cache.json")
    assert v.build_pool() == ["mimo-v2.5-free"]
    status = v.status(configured_model="opencode/mimo-v2.5-free", bcode_available=True)
    assert status["enabled"] is True
    assert v.status(configured_model="gpt-5", bcode_available=True)["reason"] == "model-not-verified-free"


def test_verified_models_dropdown_matches_streamcode_free_set(monkeypatch, tmp_path):
    _pool_env(monkeypatch)
    v = BrowserCodeVerifier(catalog_loader=lambda: _live_shaped_catalog(), executable="bcode",
                            dead_models_path=tmp_path / "dead.json", model_cache_path=tmp_path / "cache.json")
    result = v.list_verified_models()
    assert result["ok"] is True
    assert result["models"] == ["deepseek-v4-flash-free", "mimo-v2.5-free", "muse-spark-1.2-contributor-free"]
    assert all(m.endswith("-free") for m in result["models"])


def test_explicit_pricing_still_wins_over_suffix(monkeypatch, tmp_path):
    _pool_env(monkeypatch, models="mimo-v2.5-free")
    catalog = {"data": [{"id": "mimo-v2.5-free", "cost": {"input": 1, "output": 0}}]}
    v = BrowserCodeVerifier(catalog_loader=lambda: catalog, executable="bcode",
                            dead_models_path=tmp_path / "dead.json", model_cache_path=tmp_path / "cache.json")
    assert v.build_pool() == []


def test_run_retries_bare_id_with_provider_prefix_once(monkeypatch, tmp_path):
    import backend.search.providers.browsercode as bc
    from types import SimpleNamespace
    _pool_env(monkeypatch, models="m1-free")
    exe = tmp_path / "bcode.exe"
    exe.write_text("stub")
    v = BrowserCodeVerifier(catalog_loader=lambda: {"data": [{"id": "m1-free"}]}, executable=str(exe),
                            dead_models_path=tmp_path / "dead.json", model_cache_path=tmp_path / "cache.json")
    calls = []
    sandboxed = []

    def fake_popen(argv, **kwargs):
        calls.append(list(argv))
        sandboxed.append((kwargs.get("env"), kwargs.get("cwd")))
        if argv[3] == "m1-free":
            return _FakeProc(1, "", "Error: unknown model 'm1-free'")
        return _FakeProc(0, "rewritten task", "")

    # The model call is a registered Popen, not subprocess.run: `run` owned its
    # process for the whole call, which left /api/cancel nothing to stop.
    monkeypatch.setattr(bc.subprocess, "Popen", fake_popen)
    out = v.run("do work", configured_model="m1-free", timeout=5.0)
    assert out["ok"] is True
    assert [c[3] for c in calls] == ["m1-free", "opencode/m1-free"]
    assert out["status"]["model"] == "opencode/m1-free"
    # Mapping is remembered: next call goes straight to the prefixed form.
    calls.clear()
    out2 = v.run("more work", configured_model="m1-free", timeout=5.0)
    assert out2["ok"] is True
    assert [c[3] for c in calls] == ["opencode/m1-free"]


def test_run_does_not_prefix_retry_on_rate_limit(monkeypatch, tmp_path):
    import backend.search.providers.browsercode as bc
    _pool_env(monkeypatch, models="m1-free")
    exe = tmp_path / "bcode.exe"
    exe.write_text("stub")
    v = BrowserCodeVerifier(catalog_loader=lambda: {"data": [{"id": "m1-free"}]}, executable=str(exe),
                            dead_models_path=tmp_path / "dead.json", model_cache_path=tmp_path / "cache.json")
    calls = []
    sandboxed = []

    def fake_popen(argv, **kwargs):
        calls.append(list(argv))
        sandboxed.append((kwargs.get("env"), kwargs.get("cwd")))
        return _FakeProc(1, "", "429 rate limit exceeded")

    monkeypatch.setattr(bc.subprocess, "Popen", fake_popen)
    out = v.run("do work", configured_model="m1-free", timeout=5.0)
    assert out["ok"] is False
    assert len(calls) == 1
    assert "429" in (out.get("error") or "")


def test_concurrent_liveness_verdicts_and_throttle_demotion(monkeypatch, tmp_path):
    _pool_env(monkeypatch, models="m1-free,m2-free,m3-free")
    table = {"m1-free": (200, "ok", None), "m2-free": (429, "rate limit", None),
             "m3-free": (None, "", TimeoutError("timed out"))}
    v = BrowserCodeVerifier(catalog_loader=lambda: _free_catalog(), executable="bcode",
                            dead_models_path=tmp_path / "dead.json", model_cache_path=tmp_path / "cache.json",
                            verify_post=lambda m, t: table[m])
    verdicts = v.test_models_alive(["m1-free", "m2-free", "m3-free"], timeout=3.0)
    assert verdicts == {"m1-free": "alive", "m2-free": "throttled", "m3-free": "timeout"}

    from backend.search.pipeline import _filter_pool_by_liveness
    filtered = _filter_pool_by_liveness(v, ["m2-free", "m1-free"])
    assert filtered[0] == "m1-free" and filtered[-1] == "m2-free"


# ---------------------------------------------------------------------------
# agent-reach self-install. Everything here is offline: the pip step and the
# post-install check are both stubbed, because the point under test is what
# this app does with them (isolated target, safe-default flags, discovery
# order) rather than the upstream package itself.
# ---------------------------------------------------------------------------

def test_agent_install_url_points_at_upstream_archive():
    from backend.search.providers.agent_reach import AGENT_REACH_ZIP_URL
    assert AGENT_REACH_ZIP_URL.startswith("https://github.com/")
    assert AGENT_REACH_ZIP_URL.endswith(".zip")


def test_agent_install_never_passes_system(monkeypatch, tmp_path):
    """--system installs system packages and writes configuration. It must not
    appear in anything this app runs on its own: the confirmation dialog
    promises the safe default, and the code has to keep that promise even if
    someone later edits the happy path."""
    from backend.search.providers import agent_reach as ar
    _use_state(monkeypatch, tmp_path)
    calls = []

    class _Proc:
        returncode = 0
        stdout, stderr = "", ""

    def fake_run(argv, **kwargs):
        calls.append(list(argv))
        target = ar.install_root()
        (target / "bin" / "agent-reach.exe").parent.mkdir(parents=True, exist_ok=True)
        (target / "bin" / "agent-reach.exe").write_bytes(b"stub")
        return _Proc()

    monkeypatch.setattr(ar.subprocess, "run", fake_run)
    out = ar.install_agent_reach()
    assert out["launcher"].endswith("agent-reach.exe")
    assert out["check_ok"] is True
    flat = " ".join(" ".join(c) for c in calls)
    assert "--system" not in flat
    assert "--env=auto" in flat


def test_agent_install_skips_pip_when_launcher_present(monkeypatch, tmp_path):
    from backend.search.providers import agent_reach as ar
    state = _use_state(monkeypatch, tmp_path)
    target = ar.install_root(state)
    (target / "bin").mkdir(parents=True)
    (target / "bin" / "agent-reach.exe").write_bytes(b"stub")

    def no_network(*args, **kwargs):
        raise AssertionError("pip must not run when the launcher already exists")

    monkeypatch.setattr(ar.subprocess, "run", no_network)
    # The post-install safe check still runs through the stubbed runner below.
    import backend.search.providers.agent_reach as ar2

    real_run = ar2.subprocess.run

    class _Proc:
        returncode = 0
        stdout, stderr = "check", ""

    def fake_run(argv, **kwargs):
        if argv[:3] == [__import__("sys").executable, "-m", "pip"]:
            raise AssertionError("pip must not run when the launcher already exists")
        return _Proc()

    monkeypatch.setattr(ar2.subprocess, "run", fake_run)
    out = ar2.install_agent_reach()
    assert out["check_ok"] is True
    assert real_run is not None


def test_agent_install_pip_failure_reports(monkeypatch, tmp_path):
    from backend.search.providers import agent_reach as ar
    _use_state(monkeypatch, tmp_path)

    class _Proc:
        returncode = 1
        stdout, stderr = "", "network unreachable"

    monkeypatch.setattr(ar.subprocess, "run", lambda *a, **k: _Proc())
    with pytest.raises(RuntimeError, match="install failed"):
        ar.install_agent_reach()


def _use_state(monkeypatch, tmp_path):
    """Point state_dir() at a scratch folder without touching the real cache."""
    import backend.search.providers.agent_reach as ar
    state = tmp_path / ".grw"
    monkeypatch.setattr(ar, "state_dir", lambda *a, **k: state)
    for key in ("GRW_STATE_DIR", "AGENT_REACH_EXE"):
        monkeypatch.delenv(key, raising=False)
    return state


def test_agent_doctor_uses_bundled_exe_with_pythonpath(monkeypatch, tmp_path):
    """The isolated tree is not importable without PYTHONPATH (measured), so
    the bridge must set it when it runs the bundled copy."""
    import backend.search.providers.agent_reach as ar
    from backend.search.providers.agent_reach import AgentReachBridge
    state = _use_state(monkeypatch, tmp_path)
    target = state / "tools" / "agent-reach"
    (target / "bin").mkdir(parents=True)
    (target / "bin" / "agent-reach.exe").write_bytes(b"x")
    monkeypatch.setattr("shutil.which", lambda *a, **k: None)
    seen = {}

    def fake_run(argv, *, env, timeout):
        seen["argv0"] = argv[0]
        seen["pythonpath"] = env.get("PYTHONPATH", "")
        return 0, '{"channels": {"web": {}}}', ""

    monkeypatch.setattr(ar, "_default_runner", fake_run)
    out = AgentReachBridge().doctor()
    assert out["available"] is True
    assert seen["argv0"].endswith("agent-reach.exe")
    assert str(target) in seen["pythonpath"]


def test_agent_doctor_still_reports_missing(monkeypatch, tmp_path):
    import backend.search.providers.agent_reach as ar
    from backend.search.providers.agent_reach import AgentReachBridge
    _use_state(monkeypatch, tmp_path)
    monkeypatch.setattr("shutil.which", lambda *a, **k: None)
    out = AgentReachBridge().doctor()
    assert out == {"available": False, "reason": "agent-reach-unavailable", "channels": {}}


def test_agent_discovery_order_explicit_env_bundled_path(monkeypatch, tmp_path):
    import backend.search.providers.agent_reach as ar
    from backend.search.providers.agent_reach import resolve_executable
    state = _use_state(monkeypatch, tmp_path)
    (state / "tools" / "agent-reach" / "bin").mkdir(parents=True)
    (state / "tools" / "agent-reach" / "bin" / "agent-reach.exe").write_bytes(b"x")
    # Explicit choice always wins.
    assert resolve_executable("/custom/ar") == "/custom/ar"
    # Otherwise the bundled copy beats whatever is on PATH.
    bundled = resolve_executable(None)
    assert bundled.endswith("agent-reach.exe")
    # Environment override beats the bundled copy.
    monkeypatch.setenv("AGENT_REACH_EXE", "/env/ar")
    assert resolve_executable(None) == "/env/ar"



def test_pip_argv_never_returns_the_frozen_exe(monkeypatch):
    """Packaged builds must not try `GitRepoWorkbench.exe -m pip`: that
    re-launches the app (HTTP 400 in the real EXE) instead of installing."""
    import backend.search.providers.agent_reach as ar
    monkeypatch.setattr(ar.sys, "frozen", True, raising=False)
    monkeypatch.setattr(ar.sys, "executable", r"C:\\release\\GitRepoWorkbench_v1.0.0.exe")
    monkeypatch.setattr("shutil.which", lambda name: "C:\\Python314\\python.exe" if name == "py" else None)
    argv = ar.pip_argv()
    assert argv == ["py", "-3", "-m", "pip"]
    assert "GitRepoWorkbench.exe" not in " ".join(argv)


def test_pip_argv_is_none_without_any_python(monkeypatch):
    import backend.search.providers.agent_reach as ar
    monkeypatch.setattr(ar.sys, "frozen", True, raising=False)
    monkeypatch.setattr("shutil.which", lambda name: None)
    assert ar.pip_argv() is None


def test_install_argv_falls_back_to_uv(monkeypatch, tmp_path):
    import backend.search.providers.agent_reach as ar
    monkeypatch.setattr(ar.sys, "frozen", True, raising=False)
    monkeypatch.setattr("shutil.which", lambda name: None)
    fake_uv = tmp_path / "uv" / "uv.exe"
    fake_uv.parent.mkdir(parents=True)
    fake_uv.write_bytes(b"x")
    monkeypatch.setattr(ar, "_uv_argv", lambda state=None: [str(fake_uv)])
    argv = ar.install_argv(tmp_path / "target", tmp_path)
    assert argv == [str(fake_uv), "pip", "install", "--target", str(tmp_path / "target"),
                    "--quiet", "--disable-pip-version-check", ar.AGENT_REACH_ZIP_URL]


def test_uv_argv_reuses_an_existing_uv(monkeypatch, tmp_path):
    import backend.search.providers.agent_reach as ar
    reuse = tmp_path / "uv" / "uv.exe"
    reuse.parent.mkdir(parents=True)
    reuse.write_bytes(b"x")
    def boom(*a, **k):
        raise AssertionError("must not download when uv is already there")
    monkeypatch.setattr("backend.search.providers.browsercode._download", boom)
    assert ar._uv_argv(tmp_path) == [str(reuse)]


def test_uv_argv_downloads_when_missing(monkeypatch, tmp_path):
    import backend.search.providers.agent_reach as ar
    calls = {}

    def fake_download(url, dest, **kwargs):
        calls["url"] = url
        import zipfile
        with zipfile.ZipFile(dest, "w") as zf:
            zf.writestr("uv-x86_64-pc-windows-msvc/uv.exe", b"fake")

    monkeypatch.setattr("backend.search.providers.browsercode._download", fake_download)
    argv = ar._uv_argv(tmp_path)
    assert argv == [str(tmp_path / "uv" / "uv.exe")]
    assert "astral-sh/uv" in calls["url"]
    assert (tmp_path / "uv" / "uv.exe").read_bytes() == b"fake"
    assert not (tmp_path / "uv" / "uv.zip").exists()


def test_install_agent_reach_uses_resolved_argv(monkeypatch, tmp_path):
    """The install path must go through install_argv so the frozen-EXE fix is
    actually exercised, not just defined."""
    import backend.search.providers.agent_reach as ar
    _use_state(monkeypatch, tmp_path)
    seen = {}

    def fake_run(argv, **kwargs):
        seen.setdefault("argvs", []).append(list(argv))
        target = tmp_path / ".grw" / "tools" / "agent-reach"
        (target / "bin").mkdir(parents=True, exist_ok=True)
        (target / "bin" / "agent-reach.exe").write_bytes(b"x")
        class _P:
            returncode = 0
            stdout, stderr = "{}", ""
        return _P()

    monkeypatch.setattr(ar, "install_argv", lambda target, state=None: ["py", "-3", "-m", "pip", "install",
                                                                      "--target", str(target), ar.AGENT_REACH_ZIP_URL])
    monkeypatch.setattr(ar.subprocess, "run", fake_run)
    out = ar.install_agent_reach()
    install_call = seen["argvs"][0]
    assert "py" in install_call and "--target" in install_call
    assert out["launcher"].endswith("agent-reach.exe")



def test_doctor_default_timeout_is_not_inside_normal_variance(monkeypatch, tmp_path):
    """`doctor --json` measured 7.5 s warm; an 8 s cap turned a healthy
    install into "doctor-error:TimeoutExpired" and the UI then claimed
    agent-reach was not installed."""
    import backend.search.providers.agent_reach as ar
    from backend.search.providers.agent_reach import AgentReachBridge
    _use_state(monkeypatch, tmp_path)
    launcher = tmp_path / ".grw" / "tools" / "agent-reach" / "bin" / "agent-reach.exe"
    launcher.parent.mkdir(parents=True, exist_ok=True)
    launcher.write_bytes(b"x")
    monkeypatch.setattr("shutil.which", lambda *a, **k: None)
    seen = {}

    def fake_run(argv, *, env, timeout):
        seen["timeout"] = timeout
        return 0, '{"channels": {}}', ""

    monkeypatch.setattr(ar, "_default_runner", fake_run)
    AgentReachBridge().doctor()
    assert seen["timeout"] >= 45.0
    monkeypatch.setenv("GRW_AGENT_REACH_DOCTOR_TIMEOUT", "12")
    AgentReachBridge().doctor()
    assert seen["timeout"] == 12.0
    monkeypatch.setenv("GRW_AGENT_REACH_DOCTOR_TIMEOUT", "nonsense")
    AgentReachBridge().doctor()
    assert seen["timeout"] >= 45.0



def _install_app(tmp_path, pool):
    from backend.web import Application
    app = Application(settings_path=tmp_path / "settings.json")

    class _BC:
        executable = "bcode.exe"
        def __init__(self):
            self.pool = pool
        def pool_status(self):
            return dict(self.pool)

    app.browsercode = _BC()
    return app


def test_bcode_install_response_reports_the_real_pool(monkeypatch, tmp_path):
    """A successful install used to return only {"ok": true}, so the UI fell
    back to a canned "no model selected" line even when auto-discovery had
    just produced a live pool -- the user had just installed it successfully."""
    import backend.web as web
    pool = {"enabled": True, "reason": "verified-zero-cost",
            "model": "deepseek-v4-flash-free",
            "models": ["deepseek-v4-flash-free", "jev-1.13-free"]}
    app = _install_app(tmp_path, pool)
    monkeypatch.setattr(web, "install_bcode", lambda on_progress=None: {"version": "0.1.20"})
    monkeypatch.setattr(web, "_discover_executable", lambda: "bcode.exe")
    status, payload = app.dispatch("POST", "/api/browsercode/install", body={},
                                   host="127.0.0.1:4711", token=app.api_token)
    assert status == 200
    assert payload["enabled"] is True
    assert payload["model"] == "deepseek-v4-flash-free"
    assert payload["models"][0] == "deepseek-v4-flash-free"


def test_bcode_install_response_keeps_honest_failure(monkeypatch, tmp_path):
    """If the pool really is empty the response must not claim readiness."""
    import backend.web as web
    app = _install_app(tmp_path, {"enabled": False, "reason": "model-not-configured",
                                  "model": None, "models": []})
    monkeypatch.setattr(web, "install_bcode", lambda on_progress=None: {"version": "0.1.20"})
    monkeypatch.setattr(web, "_discover_executable", lambda: "bcode.exe")
    status, payload = app.dispatch("POST", "/api/browsercode/install", body={},
                                   host="127.0.0.1:4711", token=app.api_token)
    assert status == 200
    assert payload["enabled"] is False
    assert payload["reason"] == "model-not-configured"
    assert payload["models"] == []



def _frontend_js() -> str:
    from pathlib import Path
    return (Path(__file__).resolve().parents[1] / "frontend" / "app.js").read_text(encoding="utf-8")


def test_agent_reach_doctor_success_is_not_reported_as_missing():
    """Falling through to the generic branch printed "not installed" after a
    successful doctor call -- the exact opposite of what happened."""
    js = _frontend_js()
    assert "if (!isBrowserCode && data?.available) {" in js
    assert "Agent Reach is installed and its diagnostic check ran." in js
    # The misleading default must remain only for the genuinely-missing case.
    assert js.count("It is not installed, and the app does not need it.") == 1


def test_bcode_install_prefers_the_measured_pool_over_canned_text():
    js = _frontend_js()
    block = js.split('if (isBrowserCode && route.includes("/install")) {', 1)[1]
    block = block.split("\n  }", 1)[0]
    assert "data?.enabled" in block
    assert "BrowserCode is installed and ready." in block



# --- bcode local model registry filter -------------------------------
#
# The zen catalog and bcode's local models.dev cache are different lists. A
# model can be verified zero-cost on the catalog and still be absent from
# bcode's cache, in which case bcode fails before sending any request with
# ProviderModelNotFoundError -- a client-side error that looks exactly like an
# outage. Measured on this build: 6 of the 11 catalog models were missing, so
# most of the pool could never answer.

class _FakeBC:
    """Just enough of the verifier to exercise the filter."""

    def __init__(self, resolvable):
        self._resolvable = resolvable
        self.probed = 0

    def _bcode_resolvable_models(self, *, ttl_seconds=300.0):
        return self._resolvable


def test_keep_resolvable_drops_models_bcode_cannot_resolve():
    from backend.search.providers import browsercode as bc
    fake = _FakeBC({"space-bunny-free", "ling-3.0-flash-fin-free"})
    out = bc.BrowserCodeVerifier._keep_resolvable(fake, [
        "space-bunny-free", "deepseek-v4-flash-free", "ling-3.0-flash-fin-free",
    ])
    assert out == ["space-bunny-free", "ling-3.0-flash-fin-free"]


def test_keep_resolvable_preserves_order():
    from backend.search.providers import browsercode as bc
    fake = _FakeBC({"b-free", "a-free", "c-free"})
    out = bc.BrowserCodeVerifier._keep_resolvable(fake, ["c-free", "a-free", "b-free"])
    assert out == ["c-free", "a-free", "b-free"]


def test_keep_resolvable_returns_the_list_when_bcode_cannot_be_asked():
    """An empty answer must not empty the pool on a technicality."""
    from backend.search.providers import browsercode as bc
    fake = _FakeBC(None)
    original = ["space-bunny-free", "deepseek-v4-flash-free"]
    assert bc.BrowserCodeVerifier._keep_resolvable(fake, original) == original


def test_keep_resolvable_returns_the_list_when_the_cache_is_empty():
    from backend.search.providers import browsercode as bc
    fake = _FakeBC(set())
    original = ["space-bunny-free"]
    assert bc.BrowserCodeVerifier._keep_resolvable(fake, original) == original


def test_keep_resolvable_matches_case_insensitively():
    """bcode's output is lowercased by the probe, and catalog ids are lowercase,
    but the comparison must not depend on that being true."""
    from backend.search.providers import browsercode as bc
    fake = _FakeBC({"space-bunny-free"})
    assert bc.BrowserCodeVerifier._keep_resolvable(fake, ["Space-Bunny-Free"]) == ["Space-Bunny-Free"]


def test_list_verified_models_offers_only_resolvable_models(monkeypatch):
    """The dropdown must not offer a model that cannot answer.

    Offering one is worse than offering none: the user picks it, enhance walks
    past it, and the failure looks like an outage rather than a bad model id.
    """
    from backend.search.providers import browsercode as bc
    verifier = bc.BrowserCodeVerifier(executable="bcode.exe")
    monkeypatch.setattr(verifier, "_bcode_resolvable_models",
                        lambda *, ttl_seconds=300.0: {"space-bunny-free"})
    monkeypatch.setattr(verifier, "_load_catalog", lambda: (
        {"models": [
            {"id": "space-bunny-free", "name": "Space Bunny", "pricing": {"input": 0, "output": 0}},
            {"id": "deepseek-v4-flash-free", "name": "DeepSeek", "pricing": {"input": 0, "output": 0}},
        ]}, None))
    out = verifier.list_verified_models()
    assert out["ok"] is True
    assert out["models"] == ["space-bunny-free"]


def test_list_verified_models_does_not_filter_when_bcode_is_unavailable(monkeypatch):
    """If bcode cannot be asked, offer the catalog list rather than nothing."""
    from backend.search.providers import browsercode as bc
    verifier = bc.BrowserCodeVerifier(executable="bcode.exe")
    monkeypatch.setattr(verifier, "_bcode_resolvable_models",
                        lambda *, ttl_seconds=300.0: None)
    monkeypatch.setattr(verifier, "_load_catalog", lambda: (
        {"models": [{"id": "space-bunny-free", "pricing": {"input": 0, "output": 0}}]}, None))
    out = verifier.list_verified_models()
    assert out["models"] == ["space-bunny-free"]

