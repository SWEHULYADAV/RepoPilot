# GitRepoWorkbench — Bug Report

**Date:** 2026-10-02
**Scope:** full repo — `app.py`, `backend/` (all 22 modules), `frontend/`, `scripts/`, `tests/`, build config
**Method:** line-by-line static audit of every module + runtime/dynamic verification against a live server, a real git binary, and the **shipped release EXE**
**Baseline:** `665 passed, 2 skipped, 181 subtests, 0 failed` in 6m51s — the suite is green, which is exactly why these survived.

Legend for evidence:
**[V]** = verified by me in this session with a runtime repro
**[A]** = verified by a dedicated audit sub-agent with a runtime repro

---

## CRITICAL

### 1. The MCP server process dies on any non-ASCII response **[V]**
`backend/mcp_server.py:353`

```python
sys.stdout.write(json.dumps(message, ensure_ascii=False) + "\n")
```

`sys.stdout` is never reconfigured to UTF-8, so on Windows it is `cp1252`. The `try/except` at lines 343–346 wraps only `self.handle(message)` — **not** the `self._write(response)` on line 348. Any response containing a non-Latin character raises `UnicodeEncodeError` and kills the whole server process.

Verified against the real shipped binary `release\GitRepoWorkbench_v1.0.0.exe`:

```
$ GitRepoWorkbench_v1.0.0.exe --mcp   # tools/call search_repos {"task":"日本語のタスク"}
returncode: 1
  File "backend\mcp_server.py", line 353, in _write
    sys.stdout.write(json.dumps(message, ensure_ascii=False) + "\n")
UnicodeEncodeError: 'charmap' codec can't encode characters in position 113-119
```

This is a GitHub **repo searcher** — non-ASCII search terms are normal input. One CJK query ends the session.

**Fix:** `sys.stdin.reconfigure(encoding="utf-8"); sys.stdout.reconfigure(encoding="utf-8")` at the top of `serve()`, and move `self._write(response)` inside the `try`.

---

### 2. The "Enhance prompt" feature is completely dead — `NameError` on every event **[V]**
`backend/search/providers/browsercode.py:1167` and `:1171`

```python
thought = _event_text(event)   # line 1167
chunk   = _event_text(event)   # line 1171
```

`_event_text` is **not defined and not imported** in this module. It only exists at `backend/search/pipeline.py:296`, and `pipeline` imports `browsercode`, so it can never resolve here.

```
>>> hasattr(browsercode, "_event_text")
False
>>> hasattr(pipeline, "_event_text")
True
```

Every `reasoning` / `text` / `assistant` / `message` event raises `NameError`, which is swallowed by the broad `except Exception` at line 1194. `collected` is therefore always empty and `run_streaming` always returns a failure. Since `enhance_streaming()` (pipeline.py:823/866) depends on it, `POST /api/search/enhance/stream` always terminates in failure and the Enhance button (app.js:1141) can never work.

Line 1161 `part = event.get("part")` is a dead local, confirming the helper was moved out from under this loop.

**Fix:** move `_event_text` to a shared module and import it in `browsercode.py`. **Do not** import `pipeline` here — that is a circular import.

---

### 3. `--host ::1` crashes the app on startup **[V]**
`backend/web.py:667-669, 826-831` + `app.py:39`

`start_server()` accepts `::1` and the CLI advertises it (`choices=["127.0.0.1","localhost","::1"]`, README documents it), but `_Server` inherits `socketserver.TCPServer.address_family = AF_INET` and never overrides it.

```
>>> ThreadingHTTPServer(('::1', 0), H)
gaierror: [Errno 11001] getaddrinfo failed
```

The user passes the documented flag and the app dies before printing anything.

**Fix:** set `address_family = socket.AF_INET6` on a subclass when `host == "::1"`, or drop `::1` from the accepted set.

---

### 4. Even with an IPv6-capable server, every POST would 403 **[V]**
`backend/web.py:790` vs `backend/web.py:151`

`_allowed_host()` accepts `[::1]`, but the CSRF Origin allowlist is hardcoded to two IPv4 origins:

```python
allowed = {f"http://127.0.0.1:{port}", f"http://localhost:{port}"}   # no [::1]
```

```
http://127.0.0.1:5000   allowed=True
http://localhost:5000   allowed=True
http://[::1]:5000       allowed=False    <-- the app's own window
```

So the `::1` support is broken twice over: once at bind, once at the CSRF gate.

**Fix:** add `f"http://[::1]:{port}"` to the allowlist.

---

### 5. A destructive GitHub operation is reachable over MCP **[V]**
`backend/mcp_server.py:52-67`

`MCP_BLOCKED_GITHUB` lists every sibling delete — `ruleset_delete`, `pages_delete`, `secret_delete`, `codespace_delete` — but **omits `branch_protection_delete` and `branch_protection_set`**. `gh.py:889-896` makes this a `DELETE` on `repos/OWNER/REPO/branches/main/protection`, gated only by a `confirmation` string that an AI client can trivially compose itself — the exact attack the blocklist exists to stop (`mcp_server.py:45-51`).

**Fix:** add `branch_protection_delete` and `branch_protection_set` to `MCP_BLOCKED_GITHUB`.

---

## HIGH

### 6. A genuine internal error is masked, and the user's filters are silently dropped **[V]**
`backend/web.py:402-407` and `:415-418`

```python
try:
    result = self.search_engine.search(task or "", **kwargs)
except TypeError:
    result = self.search_engine.search(task or "", limit=limit)
```

`TypeError` is used as a "the double has a narrow signature" signal. But a real `TypeError` raised *inside* `SearchEngine.search` is caught too, and the request is silently retried with fewer arguments. Proven:

```
POST /api/search {"task":"hello","limit":7,"depth":"deep","stack":"fastapi"}
-> HTTP 200  {"ok": true, "note": "narrow-args path ran"}
-> engine actually saw: ('hello', 7)     # depth and stack never arrived
```

The user gets unfiltered results and no error. `/api/search/enhance` (line 417) has the identical defect and returns **200** on a real failure.

**Fix:** probe the signature once (`inspect.signature(self.search_engine.search).parameters`) instead of catching `TypeError` from execution.

---

### 7. The only credential guard on remote URLs is case-sensitive **[V]**
`backend/core/safety.py:30, 44` + `backend/observability.py:29`

```python
if value.startswith(("http://", "https://", "ssh://")):
```

```
https://user:ghp_SECRET@github.com/o/r.git   credentialed=True    redacted=https://***@github.com/o/r.git
HTTPS://user:ghp_SECRET@github.com/o/r.git   credentialed=False   redacted=HTTPS://user:ghp_SECRET@github.com/o/r.git
ssh://user:pass@host/o/r.git                 credentialed=True    redacted=ssh://***@host/o/r.git
SSH://user:pass@host/o/r.git                 credentialed=False   redacted=SSH://user:pass@host/o/r.git
```

The log redactor is equally case-sensitive, so the token also survives into `grw.log`:

```
redact("see HTTPS://user:ghp_SECRET@github.com/o/r.git")  -> unchanged
redact("see https://user:ghp_SECRET@github.com/o/r.git")  -> see https://***:***@github.com/o/r.git
```

Every remote-writing path is bypassed by the same input: `clone` (:128), `remote_add` (:691), `remote_set_url` (:696), `remote_set_push_url` (:707), `quick_push` (:808), `submodule_add` (:1719) — and `remotes()` (:679) hands the credential back to the UI.

**Fix:** casefold the URL before the prefix/credential checks in `safety.py`; add `(?i)` to the credential-URL regex in `observability.py`.

---

### 8. Bisect state can never survive a request **[A]**
`backend/git/service.py:114-115, 1144, 1163`

Bisect state lives on the `GitService` instance, but `web.py:260` builds a **fresh** `GitService` per request. Reproduced on a 6-commit repo:

```
bisect_mark("good", <oldest>)  -> test=60f3f86d ("c2")      correct
bisect_state()                 -> test='', sha=HEAD ("c5")  the commit already marked bad
```

`culprit` is likewise always `''`, and `bisect_start` never parses git's own output, so even the first `test` is empty. The `getattr(self, "_bisect_test", "")` default hides that the field is never populated.

**Fix:** derive both from `git bisect log` on every call.

---

### 9. `rebase_todo_apply` collapses the whole plan into one commit **[A]**
`backend/git/service.py:1386-1403`

`fold` is non-empty if *one* commit is marked squash/fixup, and the code then does `reset --soft kept[0][0]^` plus a single `commit()`. Plan `[pick A, pick B, squash C]` yields **one** commit containing A+B+C — B's separate commit is destroyed even though the user marked it "pick". `git rebase -i` on the same plan yields two. A recovery branch is created (:1378), so it is recoverable, but the reshape exceeds what was requested, and the returned note "Folded the marked commits into one." misdescribes it.

**Fix:** fold only the contiguous run of squash/fixup entries into the preceding pick; cherry-pick the rest separately.

---

### 10. A window that never opened is reported as a successful launch **[V]**
`backend/desktop.py:437-443`

```python
for attempt in (options, {...}, {...}):
    try:
        webview_module.start(**attempt)
        break
    except TypeError:
        continue
return 0          # <-- reached when all three attempts raise
```

If every `start()` raises `TypeError` the loop falls through and `return 0` executes. `app.py:125` only falls back on `-1`/`-2`, so the process exits cleanly with nothing on screen and no message. Any `TypeError` from *inside* `start()` — not just an unsupported keyword — takes the same path, because the retry re-runs the whole call.

**Fix:** keep the last exception and re-raise after the loop.

---

### 11. Cancelling a search does not cancel it **[A]**
`frontend/app.js:1008`

`runSearch` calls `run(label, () => fetchJSON("/api/search", ...))` — the callback takes no parameter, so `grwSignal` is never forwarded and `fetchJSON` never sets `request.signal`. Meanwhile `POST /api/cancel` looks up a token the search never registered: `_cancel_scope` is used only on `/api/git/action` (`web.py:511`) and `/api/github/action` (`web.py:529`), and `/api/search` does not even accept `client_token`.

Pressing Cancel aborts a controller nothing consumes, while the UI toasts "Searching repositories cancelled." and discards the results. The search keeps running server-side.

**Fix:** accept `grwSignal` in the callback and pass it as `{signal: grwSignal}`; add `client_token` to `/api/search`.

---

### 12. The MCP blocklists are hand-written and miss most gated operations **[A]**
`backend/mcp_server.py:52-76`

The module's own stated policy is that a confirmation is worthless over MCP. Introspection of every method with a `confirmation` parameter shows 12 of 23 remain reachable with a self-supplied token: `branch_protection_set` (can strip all reviews), `branch_protection_delete`, `ruleset_create`, `ruleset_update`, `repo_rename`, `pages_create`, `pages_update`, `pages_build_request`, `environment_update`, plus git-side `filter_repo_strip_paths`, `filter_repo_strip_blobs` (history rewrite that deletes blobs) and `replace_delete`. Unconfirmed destructive git ops also open: `prune`, `worktree_prune`, `lfs_prune`, `notes_remove`, `remote_prune`, `hook_disable`.

**Fix:** build both sets by introspection (`inspect.signature` for a `confirmation` parameter, plus a name denylist) rather than by hand.

---

### 13. The streaming watchdog cannot bound the call **[A]**
`backend/search/providers/browsercode.py:1134-1142`

`for line in proc.stdout` blocks until EOF, and `_kill` terminates only the direct child. `bcode` drives `uv`, which drives a Python runtime — those descendants inherit the stdout pipe and keep the read blocked past the deadline. Measured with a two-level process tree and `timeout=5.0`: the call returned after **15.3 s**. Line 1189's `proc.wait(timeout=...)` is never reached until the descendant exits, so `enhance_streaming`'s 25 s/60 s budgets do not hold and a stuck model holds the HTTP request open.

**Fix:** put the child in its own process group / Windows Job Object and kill the tree, or read the pipe on a worker thread with a deadline.

---

## MEDIUM

| # | File:line | Defect |
|---|---|---|
| 14 | `browsercode.py:1190` | `if proc.returncode is None: timed_out = True` is unreachable after `wait()`. A 5 s timeout reports `"no answer"` instead of a timeout, so `_friendly_ai_error` never fires and a model that always hangs is retried forever. **[A]** |
| 15 | `pipeline.py:909-912` | `search()` merges the AI rewrite into `intent.terms` with **no** `_looks_like_refusal` guard, although that guard exists and is applied in `enhance()` and `enhance_streaming()`. A refusal produces terms like `('python','instagram','downloader','sorry','but','cannot','help')`, every lane matches nothing, and the user gets "No evidence-backed matches". **[A]** |
| 16 | `browsercode.py:290` | `_extract_member` writes straight to the destination with no temp+replace, while `install_bcode` gates on `is_file()` (:330, :336). An interrupted install leaves a truncated `bcode.exe` that every later install treats as complete — the app then fails every model call and never self-heals. **[A]** |
| 17 | `browsercode.py:763` | `verify_models(..., max_workers=4)` accepts the argument and hardcodes `workers = 1` at :785, so the parameter silently lies about the work done. **[A]** |
| 18 | `pipeline.py:595` | `enhance()` reports `"error": null` when the model call actually failed, because the verifier's failure shape carries no `error` key. The response is indistinguishable from a no-op. **[A]** |
| 19 | `gh.py:576` | `pr_merge(delete_branch=True)` appends `--delete-branch` — a remote branch delete with **no** confirmation token, and `pr_merge` is not in the MCP blocklist. **[A]** |
| 20 | `gh.py:1253` | `deployment_status_create` writes its `environment_url` argument into the `log_url` field (`("log_url", environment_url)`), so GitHub's `environment_url` stays null and the app page renders under "Log". **[V]** |
| 21 | `gh.py:727-735` | `setup_git_credentials(protocol=...)` validates `protocol` and never uses it — only `["auth","setup-git","--hostname",host]` runs, so a caller asking for ssh silently gets https. **[A]** |
| 22 | `gh.py:352` | The device-login wait loop tests `state.get("done")`, a flag nothing can set while the loop runs, so the early-exit branch is dead and the request blocks for the full 20 s. **[A]** |
| 23 | `gh.py:28` | The un-tokened runner path lets `subprocess.TimeoutExpired` escape `_run()`, so a slow `gh` becomes a 500 "internal error: TimeoutExpired" instead of a readable message. **[A]** |
| 24 | `git/service.py:557` | `clean_untracked` returns a preview taken **after** the clean, so the UI always toasts "Removed 0 untracked item(s)" right after deleting the user's files. **[A]** |
| 25 | `git/service.py:1231` | `gc` builds `git gc --prune <value>` as two argv elements, which git rejects. Verified: exit **129** usage error, swallowed by `check=False` → silent no-op. `prune="--aggressive"` is also consumed as a real option. **[V]** |
| 26 | `git/service.py:1664` | `restore_trash` lets `FileNotFoundError` escape instead of reporting an unknown entry, so a hand-typed typo surfaces as "internal error: FileNotFoundError". **[A]** |
| 27 | `observability.py:26-38` | `redact()` covers only classic GitHub tokens, `github_pat_`, `Bearer` and `user:pass@`. Verified unredacted against 19 shapes: Slack `xoxb-`/`xoxp-`, OpenAI `sk-`, Google `AIza`, AWS `AKIA`/`ASIA`, and `-----BEGIN … PRIVATE KEY-----`. Every handled exception routes through it into `grw.log`. **[A]** |
| 28 | `mcp_server.py:281, 331-348` | `serve()` is strictly serial with no timeout, so one long tool call blocks every other message including `ping`; `notifications/cancelled` returns `None` for every notification, so client cancellation is silently discarded. **[A]** |
| 29 | `frontend/app.js:619` | Reads `state.projectStatus?.remotes`, but `GitService.status()` returns no `remotes` key (verified — keys are branch/ahead/behind/files/total_files/clean/offset/limit/truncated/next_offset/prev_offset/operation). Optional chaining hides the TypeError, so the strip permanently reads "no remote configured yet" even when one exists. **[V]** |
| 30 | `frontend/app.js:1147` | `finderWorkingStage(...)` is called but **never defined** — only `finderWorkingShow` (:359) and `finderWorkingHide` (:374) exist. Every `status` event from the enhance stream throws `ReferenceError`, silently discarded by the stream's own try/catch at :1042. **[V]** |
| 31 | `frontend/app.js:775` | "Load more" re-binds click handlers across the **whole** list, not just the appended rows. Three clicks on a 30-row page leave the first rows with four listeners each; clicking Details then spawns four redundant `show_commit` git subprocesses. **[A]** |
| 32 | `frontend/app.js:967` | `renderFinder` dereferences a null argument that `run()` legitimately returns on four paths (busy guard, cancel, AbortError, needsInput). Pressing Cancel during a search throws `TypeError` and reveals the panel with empty content. **[A]** |
| 33 | `frontend/app.js:432` | View navigation fires `loadProjects()` / `refreshHubStep()` as floating promises with no `.catch()`, so when the backend dies but the tab stays open every nav click fails silently — no toast, no banner, no log entry. **[A]** |
| 34 | `frontend/app.js:1163` | A model refusal is rendered as a deliberate neutral note at :1111-1113, then re-thrown at :1159-1163 as a hard failure, so the user sees a red "failed" banner and an error toast for the same event. **[A]** |
| 35 | `core/projects.py:39-42` | The `cleaned.sort(...)` result is discarded — `favorites` and `recent` are both re-derived afterwards, and `add()`/`forget()` persist `self.list()`, which truncates to `max_recent=40`. A 41st project is **deleted from disk** when a 42nd is added, and `forget()` on an already-aged project is a silent no-op. The sort's only surviving effect is ordering favourites oldest-first. **[V]** |

---

## LOW

| # | File:line | Defect |
|---|---|---|
| 36 | `scoring.py:96` | `risks` can never contain `"archived"` — line 74 already `continue`s on it, so the branch is dead. **[A]** |
| 37 | `pipeline.py:271` | `_enhance_task` measures length with `len(task.split())`, so a 116-character Chinese task (1 whitespace token) is told "Task is very short". **[A]** |
| 38 | `browsercode.py:448` | `add_dead_model` does an unsynchronised read-modify-write of `dead_models.json`; two concurrent requests each marking a different model dead lose one record, resurrecting a known-bad model. **[A]** |
| 39 | `browsercode.py` / `agent_reach.py:96` | Downloaded archives are unlinked only on the success path, at a fixed shared name with no lock — a failed extract leaves ~20 MB behind, and two concurrent installers can extract each other's truncated download. **[A]** |
| 40 | `lexicon.py:196` | `words` is truncated `[:3]` but only the first two are ever read. **[A]** |
| 41 | `git/service.py:155` | The `.git` guard in `_relative` is a case-sensitive component test, and `Path.resolve()` only canonicalises **existing** components — so `create_file(".GIT/newdir/pre-commit")` passes the guard and creates the real `.git\newdir`. **[A]** |
| 42 | `git/service.py:1219` | `fsck()` returns only stdout, discarding the stderr where git writes the actual diagnosis (`error: object corrupt or missing`). **[A]** |
| 43 | `git/service.py:1270` | `switch_detach` validates with `_validate_revision`, which permits `..`, so `main..HEAD` passes validation then fails inside git. Sibling single-revision callers already use the correct helper. **[A]** |
| 44 | `git/service.py:899` | `stash_save` slices `message[:200]` without an `isinstance` check, so a non-string message raises `TypeError` → "internal error". Sibling methods guard. **[A]** |
| 45 | `mcp_server.py:94-101` | `_default_project` swallows every failure from `app.projects.list()` and returns `""`, which the caller reports as "no project open" — a corrupt settings file tells the user to open a project that is already open. **[A]** |
| 46 | `mcp_server.py:292-293` | `resources/list`, `prompts/list` and `resources/templates/list` return a bare `{}` instead of the required `{"resources": []}` / `{"prompts": []}` / `{"resourceTemplates": []}`. **[A]** |
| 47 | `gh.py:775` | `variable_set` passes the value with `--body <value>`, putting it in the child process command line where any local process can read it. `secret_set` at :764 correctly uses stdin. **[A]** |
| 48 | `gh.py:305` | `_device_page` tests the cleaned host against a set that includes `""` — a value `_name()` raises `ValueError` on three lines earlier, so the entry is unreachable. **[A]** |
| 49 | `dialogs.py:212-218` | The subprocess picker never inspects the exit status, so any child failure is reported to the UI as "the user cancelled". A concrete trigger: `initial` starting with `-` is parsed by argparse as an option, the child exits 2, and the picker silently reports cancel. **[A]** |
| 50 | `desktop.py:201-207` | The Win32 window probe calls `user32` with no `argtypes`, so HWNDs convert as 32-bit ints. Latent — every handle observed here was 17–24 bits. **[A]** |
| 51 | `frontend/app.js:565` | `renderOperationRecovery` fires an un-aborted, unguarded `conflicts` lookup on every status refresh, so a late response can repaint stale conflict state over a newer one. **[A]** |
| 52 | `frontend/app.js:637` | The project list renders a favourite star, but the frontend never calls `/api/projects/favorite` or `/api/projects/forget` — both implemented in the backend. The star is permanently empty and a folder opened by mistake can never be removed. **[A]** |
| 53 | `web.py:127-138` | `_settings_default_path`'s docstring claims `state_dir()` "falls back to the per-user directory for read-only installs". `runtime.py:84-100` explicitly documents the opposite — there is no fallback. The doc contradicts the code. **[V]** |
| 54 | `web.py:704-709` | The streamed NDJSON response sends no `Content-Security-Policy`, unlike every other response path (:730, :810). **[V]** |
| 55 | `web.py:513` vs `app.js:642` | The backend read-only set and the frontend `NO_REFRESH_OPS` set have drifted: the frontend omits `submodule_status`, `hooks_list`, `hook_show`, `replace_list`, `grafts_show`, `filter_repo_available`, so those trigger a needless project refresh. **[V]** |
| 56 | `index.html:28` | The brand version badge is hardcoded `v1.0` while `backend/version.py` is the single source of truth (`1.0.0`); the backend injects the API token into this file but not the version, so the badge silently drifts on every release. **[V]** |
| 57 | `scripts/build_exe.py:83` | `run_tests()` has no timeout, so a hung test hangs the release build forever. **[V]** |

---

## Checked and found correct (false leads worth recording)

- **Path traversal** in `static_file()` — probed `/../secret.txt`, `/..%2fsecret.txt`, `/..\\secret.txt`, `/%2e%2e/secret.txt`, `/./../secret.txt`. All correctly 404. The `resolve()` + `relative_to()` guard holds.
- **API token exposure** — injected into `index.html` only; `app.js` and every other static file are clean. Both `fetch()` call sites send `X-GRW-Token`; the token is never a query param.
- **CSP inline-script hash** — recomputed `sha256` of the anti-flash theme snippet: `fuEGMawDxBjF1lBtQh2vF8mGVcTPSkpu2t3eN1IL8Ho=`, an exact match to `_CSP`. The app is not blank.
- **Dead UI wiring** — `tests/audit_dead_wiring.py` reports 0 `bind()` calls without an element and 0 reached-for ids that do not exist (542 html ids, 264 binds, 512 referenced).
- **XSS** — every `innerHTML` sink interpolates through `escapeHTML`; the unescaped values found are loop indices and constant flags.
- **Operation allowlists** — all 123 git and 93 GitHub operations the frontend sends exist in `GIT_ACTIONS` / `GITHUB_ACTIONS`; all ~200 `args` keys are real parameters; no call omits a required one. Validated with a negative control.
- **Dispatch integrity** — all 125 `GIT_ACTIONS` names exist on `GitService`; no missing dispatch target.
- **Subprocess safety** — no shell-string interpolation anywhere; every user string reaches git as a separate argv element; all `--` separators verified against git 2.55.0.
- **CSRF/auth gates** — verified 401 without token, 401 with a wrong token, 403 on foreign `Host`, 403 on `Sec-Fetch-Site: cross-site`, 415 on non-JSON `Content-Type`, 403 on foreign `Origin`, 400 on a 3 MB body.
- **Streaming error path** — a `ValueError` raised lazily inside the NDJSON generator is correctly caught and emitted as a `{"type":"failed"}` event.
- **Windowed-EXE stdout capture** — `GitRepoWorkbench_v1.0.0.exe --self-test` with captured pipes returns parseable JSON, so `build_exe.py:verify()` works despite `console=False`. A plausible-looking failure here was disproved by direct test.
- **MCP stdio on the packaged EXE** — a real `initialize` handshake succeeds end to end. (A related theory that `sys.stdin`/`sys.stdout` are `None` in the windowed build was **disproved**; only the encoding defect is real.)
- **Repo hygiene** — no build output, `__pycache__`, or `.venv` content is tracked; `.gitignore` covers `.grw/`, `build/`, `dist/`, `release/`, `BCODE/`.
- **Test suite skips** — both are environment-conditional (`git-lfs` and `git-filter-repo` not installed), not masking defects.
