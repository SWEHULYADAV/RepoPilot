from __future__ import annotations

"""Killing a child process together with everything it spawned.

`Popen.kill()` signals exactly one process. That is enough for `git`, but not
for a tool that is itself a launcher: `bcode.exe` starts `uv`, which starts a
Python interpreter, and each of those inherits the stdout pipe. Killing only
the launcher leaves the descendants alive holding that pipe open, so a reader
looping over `proc.stdout` never sees end-of-file and blocks long past its own
timeout. The command looks hung, the timeout looks broken, and the real work
keeps running.

So killing has to mean the whole tree. The two platforms need different tools
for that and neither is available from `subprocess` alone:

* Windows: `taskkill /T /F`, which walks the child tree itself.
* POSIX: a signal to the whole process group, which only works if the child was
  started in a new session -- see `start_new_session` below.

Both paths end in a best-effort `proc.kill()`, because a tree walk can fail for
reasons that have nothing to do with the process (no `taskkill` on a stripped
image, a permission error on one grandchild) and leaving the direct child
running is the worst outcome of all.
"""

import os
import signal
import subprocess
import sys
from typing import Any

# Windows-only, but named here so callers do not have to import subprocess.
CREATE_NEW_PROCESS_GROUP = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)


def _taskkill_tree(pid: int) -> bool:
    """Windows: ask taskkill to terminate `pid` and every descendant.

    Returns whether it reported success. `/T` is the tree walk and `/F` is the
    "do not ask nicely" flag -- a launcher mid-write does not get a chance to
    clean up, and waiting for it is what this whole helper exists to avoid.
    """
    try:
        result = subprocess.run(
            ["taskkill", "/PID", str(int(pid)), "/T", "/F"],
            capture_output=True, timeout=20, check=False,
            creationflags=CREATE_NEW_PROCESS_GROUP,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return result.returncode == 0


def _killpg_tree(pid: int) -> bool:
    """POSIX: signal the child's whole process group."""
    try:
        group = os.getpgid(int(pid))
    except (OSError, AttributeError):
        return False
    # A group id equal to our own would signal this process too, which is the
    # one outcome worth being careful about: it happens when the child was not
    # actually started in a new session.
    if group == os.getpgid(0):
        return False
    try:
        os.killpg(group, signal.SIGKILL)
    except OSError:
        return False
    return True


def kill_tree(proc: Any, *, timeout: float = 20.0) -> bool:
    """Kill `proc` and its descendants. Returns whether the tree walk worked.

    Never raises: this runs on timeout and cancellation paths, where an
    exception would replace the real problem (a stuck command) with a confusing
    one. A dead process counts as success -- the goal is that nothing is left
    running.
    """
    if proc is None:
        return False
    pid = getattr(proc, "pid", None)
    if not pid:
        return False

    if getattr(proc, "poll", None) is not None:
        # Already exited. Its own children may still live, so still try.
        tree = _taskkill_tree(pid) if sys.platform == "win32" else _killpg_tree(pid)
        return tree

    walked = _taskkill_tree(pid) if sys.platform == "win32" else _killpg_tree(pid)

    # Always make sure the direct child itself is gone, whatever the walk said.
    for killer in ("kill", "terminate"):
        method = getattr(proc, killer, None)
        if callable(method):
            try:
                method()
                break
            except (OSError, ValueError, AttributeError):
                continue
    return walked


def reap(proc: Any, *, timeout: float = 5.0) -> None:
    """Wait for `proc` so it stops being a zombie. Never raises."""
    if proc is None:
        return
    waiter = getattr(proc, "wait", None)
    if not callable(waiter):
        return
    try:
        waiter(timeout=timeout)
    except (subprocess.TimeoutExpired, OSError, ValueError):
        pass