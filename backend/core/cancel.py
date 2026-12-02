from __future__ import annotations

"""Server-side cancellation for long-running child processes.

The UI Cancel button used to abort only the browser fetch. The git or gh
process on this side kept running to completion, so a cancelled push still
pushed and the operation slot stayed busy until the 60s timeout. That made
Cancel a label rather than an action.

The mechanism: every action request may carry a client-generated token. While
that request runs, the child process is registered under the token; a later
`/api/cancel` call with the same token terminates it. The token travels in the
request body (never in the URL, which would leak it into logs), and the mapping
lives only in memory for as long as a process is actually running.

Threading model: the server is a ThreadingHTTPServer, so one thread handles
one request. The token is therefore kept in a `threading.local`, set by the
web layer around each action call — no service signature has to change, and a
test double that never sets a token simply gets the old blocking behaviour.
The process registry itself is process-wide (any thread can cancel any token),
guarded by a lock.
"""

import contextlib
import subprocess
import threading
import time
from typing import Any, Iterator


_state = threading.local()

_registry: dict[str, "subprocess.Popen[str]"] = {}
_registry_lock = threading.Lock()

# Cancel can arrive before the process exists. Measured: pressing Cancel ~75 ms
# after Fetch routinely beat the spawn, and the server honestly reported
# "nothing running under that token" while the git command carried on for its
# full timeout -- Cancel was a lie in that window. A short-lived tombstone
# closes it: the next process to claim that token is killed on arrival.
_pending: dict[str, float] = {}
_PENDING_TTL_SECONDS = 30.0


def current_token() -> str | None:
    """The cancel token for the request running on this thread, if any."""
    try:
        return _state.token
    except AttributeError:
        return None


def _prune_pending(now: float) -> None:
    for token, when in list(_pending.items()):
        if now - when > _PENDING_TTL_SECONDS:
            _pending.pop(token, None)


def remember_cancel(token: str) -> None:
    """Note that `token` was cancelled, in case it has not spawned yet."""
    key = token.strip()
    if not key:
        return
    now = time.monotonic()
    with _registry_lock:
        _prune_pending(now)
        _pending[key] = now


@contextlib.contextmanager
def cancel_scope(token: str | None) -> Iterator[None]:
    """Run the wrapped block under `token`, restoring the previous value after.

    Nesting is safe: an inner scope restores the outer token instead of
    clearing it, so a helper called inside another operation does not steal or
    drop the registration.

    One constraint, stated plainly because a test tripped on it: the token is
    thread-local, so the scope must wrap the thread that executes the command.
    The web layer sets it around the request handler's own synchronous call,
    which is that thread. Spawning a worker inside the scope and expecting the
    token to follow it will silently register nothing.
    """
    previous = current_token()
    _state.token = token
    try:
        yield
    finally:
        _state.token = previous


def register(token: str, proc: "subprocess.Popen[str]") -> None:
    """Remember a live process. Overwrites a stale entry for the same token.

    If the user already pressed Cancel for this token, the process is stopped
    immediately instead of being allowed to run: the cancel arrived first, and
    the user's intent wins regardless of who won the spawn race.
    """
    key = token.strip()
    kill_now = False
    with _registry_lock:
        _registry[key] = proc
        kill_now = _pending.pop(key, None) is not None
    if kill_now:
        try:
            proc.terminate()
        except (OSError, ValueError, AttributeError):
            pass


def unregister(token: str) -> None:
    with _registry_lock:
        _registry.pop(token, None)
        _pending.pop(token, None)


def cancel(token: str) -> dict[str, Any]:
    """Terminate the process registered under `token`, if it is still running.

    Never raises. Returns what happened so the UI can say it plainly instead
    of guessing: killing a push after the bytes left does not un-push them,
    and the message must not claim otherwise.
    """
    if not isinstance(token, str) or not token.strip():
        return {"ok": False, "killed": False, "reason": "a cancel token is required"}
    with _registry_lock:
        proc = _registry.get(token.strip())
    if proc is None:
        remember_cancel(token)
        return {"ok": True, "killed": False,
                "reason": "cancelled before the command started; it will not run"}
    poll = getattr(proc, "poll", None)
    try:
        # A finished process is not an error: the user pressed Cancel at the
        # same moment the command completed. Popen has .poll(); a completed
        # result object only has .returncode, and anything else is treated as
        # already done rather than guessed about.
        if callable(poll):
            if proc.poll() is not None:
                return {"ok": True, "killed": False, "reason": "the command had already finished"}
        elif getattr(proc, "returncode", None) is not None:
            return {"ok": True, "killed": False, "reason": "the command had already finished"}
        else:
            return {"ok": True, "killed": False, "reason": "nothing running under that token"}
        terminate = getattr(proc, "terminate", None)
        if not callable(terminate):
            return {"ok": False, "killed": False, "reason": "that entry is not a live process"}
        terminate()
        try:
            proc.wait(timeout=5.0)
        except subprocess.TimeoutExpired:
            proc.kill()
            try:
                proc.wait(timeout=5.0)
            except subprocess.TimeoutExpired:
                return {"ok": False, "killed": False,
                        "reason": "the process would not stop; it will end on its own timeout"}
        return {"ok": True, "killed": True,
                "reason": ("the running command was stopped. If it was mid-write, "
                           "use operation recovery to inspect the repository.")}
    except (OSError, ValueError) as exc:
        return {"ok": False, "killed": False, "reason": f"could not stop it: {exc}"}
    finally:
        unregister(token.strip())
