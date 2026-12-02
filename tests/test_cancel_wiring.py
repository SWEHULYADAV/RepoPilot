"""Cancel must actually cancel.

Before this, `run()` created an AbortController and handed the signal to its
callback, but `gitAction(operation, args, record)` and
`githubAction(operation, args)` had no signal parameter, so nothing reached
`fetch`. Pressing Cancel hid the button, wrote "cancelled" into the log and
left `state.busy` true while the request kept running - the user saw a cancel
that had not happened, and the next job was refused because the app still
thought the first one was going.

Measured after the fix, in a real browser: the signal fires, the call settles
in 122ms against a route held for 25s, and the next job starts in 283ms.

These are source-contract guards. They cannot replace the browser test - a
missing callback parameter is a ReferenceError at click time, which both
`node --check` and a text-matching test sail straight past - but they do stop
the wiring being quietly dropped again.
"""
from __future__ import annotations

import pathlib
import re
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
JS = (ROOT / "frontend" / "app.js").read_text(encoding="utf-8")


def _call_args(src: str, name: str, open_idx: int) -> list[str]:
    """Split the argument list of a call whose '(' sits at open_idx."""
    depth = 0
    parts, cur = [], ""
    in_str = None
    i = open_idx + 1
    while i < len(src):
        ch = src[i]
        if in_str:
            cur += ch
            if ch == "\\":
                cur += src[i + 1]
                i += 2
                continue
            if ch == in_str:
                in_str = None
        elif ch in "\"'`":
            in_str = ch
            cur += ch
        elif ch in "([{":
            depth += 1
            cur += ch
        elif ch in ")]}":
            if depth == 0:
                parts.append(cur)
                return parts
            depth -= 1
            cur += ch
        elif ch == "," and depth == 0:
            parts.append(cur)
            cur = ""
        else:
            cur += ch
        i += 1
    raise AssertionError(f"unterminated {name} call")


def _run_call_sites() -> list[str]:
    """Every argument text passed to run()."""
    sites = []
    for m in re.finditer(r"\brun\(", JS):
        depth = 0
        in_str = None
        i = m.end() - 1
        start = i
        while i < len(JS):
            ch = JS[i]
            if in_str:
                if ch == "\\":
                    i += 2
                    continue
                if ch == in_str:
                    in_str = None
            elif ch in "\"'`":
                in_str = ch
            elif ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0:
                    sites.append(JS[start + 1:i])
                    break
            i += 1
    return sites


class SignalReachesFetch(unittest.TestCase):
    def test_helpers_declare_a_signal_parameter(self):
        self.assertRegex(JS, r"async function gitAction\(operation, args = \{\}, record = true, signal = null\)")
        self.assertRegex(JS, r"async function githubAction\(operation, args = \{\}, signal = null\)")

    def test_both_helpers_put_the_signal_on_the_request(self):
        for url in ("/api/git/action", "/api/github/action"):
            with self.subTest(url=url):
                idx = JS.index(f'fetchJSON("{url}"')
                call = JS[idx:idx + 220]
                self.assertIn("signal", call,
                              f"the {url} request must carry the abort signal")


class EveryActionCallHasASignal(unittest.TestCase):
    """A grwSignal used outside a run() callback is a click-time ReferenceError.

    This is the bug the first transform shipped: it only renamed `async () =>`
    callbacks, so the many non-async `()=>gitAction(...)` handlers ended up
    referencing an identifier that does not exist. `node --check` passed and the
    suite passed; the feature was simply dead.
    """

    def test_no_grwsignal_use_without_a_matching_callback_parameter(self):
        offenders = []
        for site in _run_call_sites():
            uses = len(re.findall(r"\bgrwSignal\b", site))
            if not uses:
                continue
            declared = any("grwSignal" in p for p in
                           re.findall(r"\(([^()]*)\)\s*=>", site))
            if not declared:
                offenders.append(site.strip()[:90])
        self.assertEqual(offenders, [],
                         f"grwSignal used with no parameter in {len(offenders)} run() call(s)")

    def test_action_calls_inside_run_receive_the_signal(self):
        missing = []
        for site in _run_call_sites():
            if "grwSignal" not in site:
                continue
            for name, max_args in (("gitAction", 4), ("githubAction", 3)):
                for m in re.finditer(re.escape(name) + r"\(", site):
                    args = _call_args(site, name, m.end() - 1)
                    if any("grwSignal" in a for a in args):
                        continue
                    # A helper call, not a direct action call.
                    if max_args <= len(args):
                        continue
                    missing.append(site.strip()[:90])
                    break
        self.assertEqual(missing, [],
                         f"action call without a signal in {len(missing)} run() site(s)")

    def test_the_signal_parameter_is_actually_named_in_the_callback(self):
        declared = re.findall(r"\(([^()]*grwSignal[^()]*)\)\s*=>", JS)
        self.assertTrue(declared, "no callback declares the signal parameter")


class ConcurrencyIsNotDeadCode(unittest.TestCase):
    def test_read_only_operations_are_tagged_so_they_can_overlap(self):
        # CONCURRENT_SAFE is only consulted through options.operation. If no
        # call site passes one, the whole concurrent path can never fire.
        m = re.search(r"const CONCURRENT_SAFE = new Set\(\[(.*?)\]\);", JS, re.S)
        self.assertIsNotNone(m, "CONCURRENT_SAFE set not found")
        ops = set(re.findall(r'"([a-z_]+)"', m.group(1)))
        self.assertTrue(ops, "CONCURRENT_SAFE is empty")

        tagged = set()
        for site in _run_call_sites():
            tagged.update(re.findall(r'operation:\s*"([a-z_]+)"', site))
        self.assertTrue(tagged,
                        "no run() call site passes {operation: ...}, so "
                        "CONCURRENT_SAFE can never match and no read-only job "
                        "can run alongside another")
        overlap = ops & tagged
        self.assertTrue(overlap,
                        f"none of the {len(ops)} read-only operations are tagged; "
                        f"tagged so far: {sorted(tagged)}")
        # The read-only operations added for the terminal-free gaps must be in
        # both places: the safe set and at least one tagged call site. A set
        # entry with no call site (or vice versa) is the dead-code bug again.
        for op in ("submodule_status", "hooks_list", "hook_show", "replace_list",
                   "grafts_show", "filter_repo_available"):
            with self.subTest(op=op):
                self.assertIn(op, ops, f"{op} missing from CONCURRENT_SAFE")
                self.assertIn(op, tagged, f"{op} never passed as {{operation: ...}}")

    def test_cancel_token_reaches_the_request(self):
        # The token has to travel client -> server on the action request, or
        # /api/cancel has nothing to look up. Both helpers must attach it.
        for helper in ("async function gitAction", "async function githubAction"):
            with self.subTest(helper=helper):
                self.assertIn("client_token", JS.split(helper, 1)[1].split("async function", 1)[0])
        self.assertIn("/api/cancel", JS)
        self.assertIn("currentRunToken", JS)


if __name__ == "__main__":
    unittest.main(verbosity=2)


def test_cancel_before_spawn_stops_the_late_process():
    """Cancel can beat the spawn (measured at ~75 ms on the packaged build).
    The user's intent still wins: the process is killed the moment it claims
    the token, instead of running on to its full timeout behind an honest-
    sounding "nothing running" message."""
    import time as _time
    from backend.core import cancel as c

    class _Proc:
        def __init__(self):
            self.terminated = False
        def poll(self):
            return None
        def terminate(self):
            self.terminated = True
        def wait(self, timeout=None):
            return 0
        def kill(self):
            self.terminated = True

    token = "tombstone-token"
    out = c.cancel(token)
    assert out["ok"] is True and out["killed"] is False
    assert "before the command started" in out["reason"]

    proc = _Proc()
    c.register(token, proc)
    assert proc.terminated is True
    c.unregister(token)

    # A later unrelated token is unaffected, and the tombstone expires.
    other = _Proc()
    c.register("other-token", other)
    assert other.terminated is False
    c.unregister("other-token")


def test_tombstone_does_not_leak_into_a_finished_operation():
    """unregister clears the tombstone, so a token cannot kill an unrelated
    later process after its own command already ended."""
    from backend.core import cancel as c

    class _Proc:
        def __init__(self):
            self.terminated = False
        def poll(self):
            return 0
        def terminate(self):
            self.terminated = True
        def wait(self, timeout=None):
            return 0

    token = "finished-token"
    c.cancel(token)
    proc = _Proc()
    c.register(token, proc)
    c.unregister(token)
    again = _Proc()
    c.register(token, again)
    assert again.terminated is False
    c.unregister(token)


def test_prune_drops_stale_tombstones():
    from backend.core import cancel as c
    c.remember_cancel("ancient")
    with c._registry_lock:
        c._pending["ancient"] = c.time.monotonic() - (c._PENDING_TTL_SECONDS + 5)
        c._prune_pending(c.time.monotonic())
        assert "ancient" not in c._pending

