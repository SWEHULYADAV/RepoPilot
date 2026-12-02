from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable

from backend.core.env_safety import KEEP_ENV, SECRET_FRAGMENTS, safe_env as _safe_env  # noqa: F401
from backend.core.runtime import state_dir


# Installed with pip from the upstream repository archive, the same source
# their own docs point at. Pinned to nothing on purpose: upstream tells users
# to track main, and there are no versioned release assets for this tool.
AGENT_REACH_ZIP_URL = "https://github.com/Panniantong/agent-reach/archive/main.zip"


def install_root(state: Path | None = None) -> Path:
    """Where the isolated copy lives: inside the app folder, never system-wide.

    Sibling of uv's caches under .grw/tools, so deleting the app folder takes
    it along and it cannot disturb another project's environment.
    """
    base = Path(state) if state is not None else state_dir()
    return base / "tools" / "agent-reach"


def launcher_candidates(root: Path | None = None) -> list[Path]:
    """Possible locations of the installed entry point, in preference order.

    `pip install --target` lays scripts out differently per platform, so both
    shapes are probed rather than assumed. Measured on Windows: `bin/` holds a
    working `agent-reach.exe`.
    """
    base = install_root(root)
    return [base / "bin" / "agent-reach.exe", base / "Scripts" / "agent-reach.exe"]


def find_bundled_launcher(root: Path | None = None) -> str | None:
    for candidate in launcher_candidates(root):
        if candidate.is_file():
            return str(candidate)
    return None


def resolve_executable(explicit: str | None = None, root: Path | None = None) -> str:
    """Which binary `doctor` should run: explicit choice, then the bundled
    copy this app installed, then whatever is on PATH."""
    if explicit and explicit != "agent-reach":
        return explicit
    override = (os.environ.get("AGENT_REACH_EXE") or "").strip()
    if override:
        return override
    bundled = find_bundled_launcher(root)
    if bundled:
        return bundled
    return "agent-reach"


# `sys.executable -m pip` only works when this code runs under a real Python.
# In the frozen EXE it is the EXE itself, so `-m pip` would re-launch the app
# and fail with HTTP 400 -- that bug only shows up in a packaged build, which
# is exactly the case users get. So: find a real interpreter first, and keep
# uv as the no-Python-at-all fallback.
_SYSTEM_PYTHON_ARGV = (("py", "-3", "-m", "pip"), ("python", "-m", "pip"), ("python3", "-m", "pip"))


def pip_argv() -> list[str] | None:
    """A runnable `pip install` command, or None when no Python exists on this
    machine (uv then has to do the work)."""
    if not getattr(sys, "frozen", False):
        return [sys.executable, "-m", "pip"]
    for argv in _SYSTEM_PYTHON_ARGV:
        if shutil.which(argv[0]):
            return list(argv)
    return None


def _uv_argv(state: Path | None = None) -> list[str]:
    """uv, reusing the copy BrowserCode already downloaded when possible so the
    user does not fetch the same runtime twice."""
    from backend.search.providers.browsercode import _download, _extract_member

    base = Path(state) if state is not None else state_dir()
    for candidate in (base / "uv" / "uv.exe", base / "tools" / "uv" / "uv.exe"):
        if candidate.is_file():
            return [str(candidate)]
    from backend.search.providers.browsercode import UV_RELEASE_URL

    target_dir = base / "uv"
    target_dir.mkdir(parents=True, exist_ok=True)
    tmp = target_dir / "uv.zip"
    _download(UV_RELEASE_URL, tmp)
    _extract_member(tmp, "uv.exe", target_dir / "uv.exe")
    tmp.unlink(missing_ok=True)
    if not (target_dir / "uv.exe").is_file():
        raise RuntimeError("uv download finished but uv.exe was not found in the archive")
    return [str(target_dir / "uv.exe")]


def install_argv(target: Path, state: Path | None = None) -> list[str]:
    """Full command that installs the package isolated into `target`."""
    pip = pip_argv()
    base = [*(pip or [])]
    if pip is None:
        base = _uv_argv(state)
        return base + ["pip", "install", "--target", str(target),
                       "--quiet", "--disable-pip-version-check", AGENT_REACH_ZIP_URL]
    return base + ["install", "--target", str(target),
                   "--quiet", "--disable-pip-version-check", AGENT_REACH_ZIP_URL]


def install_agent_reach(root: Path | None = None, *,
                        on_progress: Callable[[str, int], None] | None = None,
                        pip_timeout: float = 600.0) -> dict[str, str]:
    """Install agent-reach isolated inside the app folder and run its safe check.

    Steps, each reported through `on_progress(phase, percent)` so the UI can
    draw a real bar instead of a spinner:
      1. `pip install --target` the upstream archive with this runtime's pip.
         Nothing touches the ambient Python: no --user, no system site-packages.
      2. Run `agent-reach install --env=auto` — upstream's own safe default,
         which only checks the machine and lists what is missing. `--system`
         is NEVER passed here: that flag installs system packages and writes
         configuration, and flipping it silently would break the promise the
         confirmation dialog makes.

    Raises on failure with the underlying message preserved. Already-installed
    copies skip straight to the safe check instead of re-downloading.
    """
    def report(phase: str, percent: int) -> None:
        if on_progress is not None:
            try:
                on_progress(phase, max(0, min(100, int(percent))))
            except Exception:
                pass

    target = install_root(root)
    launcher = find_bundled_launcher(root)
    if launcher is None:
        report("Downloading agent-reach package", 2)
        target.mkdir(parents=True, exist_ok=True)
        proc = subprocess.run(
            install_argv(target, Path(root) if root is not None else None),
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=pip_timeout,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if proc.returncode != 0:
            tail = (proc.stderr or proc.stdout or "pip install failed").strip()[-800:]
            raise RuntimeError(f"install failed: {tail}")
        launcher = find_bundled_launcher(root)
        if launcher is None:
            raise RuntimeError("pip install finished but no agent-reach launcher appeared")
    report("Running safe environment check", 70)
    env = _safe_env(dict(os.environ))
    env["PYTHONPATH"] = str(target) + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    proc = subprocess.run(
        [launcher, "install", "--env=auto"],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=300.0, env=env,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    report("Installed", 100)
    return {"launcher": launcher,
            "check": ((proc.stdout or "") + (proc.stderr or "")).strip()[-2000:],
            "check_ok": proc.returncode == 0}


def _default_runner(argv: list[str], *, env: dict[str, str], timeout: float) -> tuple[int, str, str]:
    # Explicit UTF-8: without it Python decodes with the system codepage, and
    # doctor output contains non-ASCII text, so the reader thread died with
    # UnicodeDecodeError on cp1252 machines. Latent until the installer made
    # the binary actually present.
    proc = subprocess.run(argv, text=True, encoding="utf-8", errors="replace",
                          capture_output=True, timeout=timeout, check=False, env=env)
    return proc.returncode, proc.stdout, proc.stderr


def _doctor_timeout() -> float:
    try:
        return max(5.0, float(os.environ.get("GRW_AGENT_REACH_DOCTOR_TIMEOUT") or 90.0))
    except (TypeError, ValueError):
        return 90.0


class AgentReachBridge:
    """Read-only capability probe. It intentionally does not install/configure or own GitHub access."""

    def __init__(self, runner: Callable[..., tuple[int, str, str]] | None = None, executable: str = "agent-reach"):
        self.runner = runner or _default_runner
        self.executable = executable

    def doctor(self, *, parent_env: dict[str, str] | None = None, timeout: float | None = None) -> dict[str, Any]:
        # `doctor --json` probes real channels (network + tool lookups), and it
        # measured 7.5 s on a warm machine. The old 8 s cap was inside the
        # normal variance, so a perfectly healthy install reported
        # "doctor-error:TimeoutExpired" and the user was told it was missing.
        if timeout is None:
            timeout = _doctor_timeout()
        parent = dict(parent_env if parent_env is not None else os.environ)
        exe = resolve_executable(self.executable if self.executable != "agent-reach" else None)
        if self.runner is _default_runner and shutil.which(exe) is None and not Path(exe).is_file():
            return {"available": False, "reason": "agent-reach-unavailable", "channels": {}}
        env = _safe_env(parent)
        # The bundled copy lives in an isolated --target tree, so its own
        # directory is not importable without help. Measured: without this the
        # launcher cannot find its package.
        try:
            if Path(exe).is_file() and Path(exe).parent.name in {"bin", "Scripts"}:
                root = str(Path(exe).parent.parent)
                env["PYTHONPATH"] = root + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
        except Exception:
            pass
        try:
            code, stdout, stderr = self.runner(
                [exe, "doctor", "--json"], env=env, timeout=timeout
            )
            if len(stdout) > 2_000_000:
                raise ValueError("doctor output too large")
            data = json.loads(stdout)
            channels = data.get("channels") if isinstance(data, dict) and isinstance(data.get("channels"), dict) else data
            if not isinstance(channels, dict):
                channels = {}
            return {
                "available": code == 0 or bool(channels),
                "reason": "doctor-ok" if (code == 0 or channels) else "doctor-failed",
                "channels": channels,
                "stderr": stderr[-1000:] if code else "",
            }
        except Exception as exc:
            return {"available": False, "reason": f"doctor-error:{exc.__class__.__name__}", "channels": {}}
