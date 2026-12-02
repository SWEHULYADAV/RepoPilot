# GitRepoWorkbench v0.1 implementation review

The main Finder + Git/GitHub GUI exists, but the current folder does not fully deliver the workflows described in the three conversation exports. Several defects are reproducible even though most existing tests pass. Fix destination safety, evidence correctness and recovery before expanding the feature set.

This was a review, not an implementation pass. No application source was changed. Git mutations and pushes used disposable local fixtures and local bare remotes only.

## Fresh verification

| Check | Observed result |
| --- | --- |
| Existing suite, using a fresh workspace-local pytest temporary directory | **134 passed, 1 failed**, 116.10 seconds |
| Failing test | `tests/test_git_service.py:217`, `test_remote_test_set_push_url_and_default_remote`; `KeyError: 'push'` |
| Initial test attempt | 86 passed, 49 setup errors from denied access to the shared Windows pytest temp directory. These were environmental errors, not 49 product defects. |
| JavaScript syntax | `node --check frontend/app.js` passed |
| App self-test | Passed; version `0.1.0`, Python `3.14.7`, Git and gh detected |
| Browser | Real headless Chromium, 1380x900 and 960x640; no horizontal overflow on the checked Home views |
| 10,000-file local Git exercise | Quick Push succeeded; exactly 10,000 files in the bare remote, clean worktree; 75.18 seconds for Quick Push, excluding fixture generation |
| External account changes / native desktop EXE | Not exercised |

The 10,000-file result verifies small source files against a local remote. It does not measure GitHub network throughput, large binary uploads, 50,000-file repositories or native pywebview stability.

The folder has no root `.git` metadata, so a commit/diff-based review was unavailable. The current `0.1.0` version agrees with the latest part of **Deep Hardening Fixes**; older v3/v4 test counts are historical. The opening SKick framework audit in that file concerns a different component and is not evidence that this app passed those checks.

## Reproduced defects

| Priority | Defect and proof | Responsible location and correction |
| --- | --- | --- |
| P1 | **Quick Push can write to a different destination from the URL supplied.** With origin fetch URL `../fetch.git` and push URL `../push.git`, Quick Push reported `../fetch.git`, while only `../push.git` received `main`. | `backend/git/service.py:495` validates the fetch URL; `:560` pushes by remote name, allowing Git to use the separate push URL. Resolve and validate all effective push destinations, and show the actual destination before committing/pushing. |
| P1 | **Cross-origin write requests are accepted by the local API.** An HTTP POST with an unrelated `Origin`, `Content-Type: text/plain`, and JSON body to `/api/git/init` returned 200 and created the disposable repository. | `backend/web.py:302` and `:318` check neither request origin nor JSON media type. Add a session-bound request token and same-origin validation for mutations. Host validation alone does not validate the initiating page. Browser exploitability depends on the browser's local-network policies; this probe establishes the missing server-side defense. |
| P1 | **Finder treats negative statements as positive evidence.** README text `Offline mode is not supported. This client does not use Selenium.` produced `must:offline mode = PASS` and `avoid:selenium = FAIL`. | `backend/search/evidence.py:253` and `:263` use substring matches without assertion/negation context. Separate affirmative, negative, comparative and unknown evidence; preserve exact supporting snippets. |
| P1 | **Stash conflicts hide their resolution controls.** A real conflicting `stash pop` produced an unmerged `UU` file and `operation = null`. Chromium displayed the conflict row but hid both the conflict buttons and recovery panel. | `backend/git/service.py:88` recognizes merge/rebase/cherry-pick/revert markers, while `frontend/app.js:96` hides all conflicts when no such operation exists. Render unresolved index conflicts independently from an active operation marker. |
| P2 | **Accounts refresh fails with the gh response shape.** A fixture matching `gh auth status --json hosts` produced `Failed: (accounts \|\| []) is not iterable` in Chromium. | `frontend/app.js:395` iterates the outer response instead of `data.hosts`. Normalize the response once; reuse it in the account and fork flows. The wrapper is confirmed in the [official gh auth status examples](https://cli.github.com/manual/gh_auth_status). |
| P2 | **Staged diffs disappear from the GUI.** After staging a modified file, clicking it showed `No textual diff available for this file.` The backend returned the correct diff when explicitly passed `staged=True`. | `frontend/app.js:180` always requests the default unstaged diff. Provide Staged / Unstaged selection, or request the correct version from the selected row. |
| P2 | **Quick Push checks the current branch instead of the selected existing branch.** Local `feature` equalled remote `feature`; while on older `main`, choosing existing `feature` still failed with `remote branch has commits not present locally`. | `backend/git/service.py:533` compares `HEAD...remote_ref` before switching. Determine the selected branch tip first and compare that tip, including the new/unborn branch cases. |
| P2 | **Large-file history protection checks only the HEAD tree.** A 101 MiB blob was committed and deleted in the next commit. The blob remained reachable in history, but `_push_preflight()` returned no warnings. | `backend/git/service.py:441` uses `ls-tree HEAD`. Scan objects reachable from the intended push and absent from the destination, not only files in the latest tree. This contradicts the historical-blob protection claim in the latest export. |
| P2 | **Local remote paths containing spaces are parsed incorrectly.** The existing suite reproduces the missing `push` value. A separate Quick Push fixture reported that origin pointed to an empty string. | `backend/git/service.py:355` splits `git remote -v` by whitespace. Use structured/config-based URL retrieval or parse its tab and suffix delimiters without splitting the URL. |
| P2 | **Finder hides the actual explanation.** A result containing `reason` and `sources` rendered `Evidence: See ranking evidence` in Chromium. | `frontend/app.js:280` reads `subject`, `source`, or `name`; the backend evidence contract uses `reason` and `sources`. Display those fields and add source paths/links to the evidence payload. |
| P2 | **First-time sign-in requires an unrelated repository field.** Clicking Sign in with browser on a fresh page failed with `Enter owner/repo first.` | `frontend/app.js:48` and `:378` derive the login host through `githubRepoRequired()`. Use a standalone host/account control with a github.com default. |

P1 means fix before relying on this behavior for regular team use. P2 means a significant workflow defect with a narrower trigger or a workaround. These priorities are review judgments, not a complete security certification.

## Implementation gaps and usability limitations

| Area | Current behavior | Required improvement |
| --- | --- | --- |
| Finder authentication | `backend/search/github.py:38` only reads a constructor token or `GH_TOKEN` / `GITHUB_TOKEN`. GUI `gh auth login` is not connected to this client; authenticated code search therefore remains unavailable when login is stored only in gh. | Reuse the authenticated gh session through an explicit backend integration, without persisting/exposing tokens in app settings. Show Finder authentication and quota status. |
| Finder request budget | Up to 36 candidates are enriched sequentially, with three base requests per candidate plus manifest reads. No cache or global time/request budget exists. Several enrichment failures are swallowed into incomplete evidence. | Add bounded enrichment, caching, a total deadline and explicit partial-result diagnostics. For context, unauthenticated REST requests have a [60/hour primary limit](https://docs.github.com/en/rest/using-the-rest-api/rate-limits-for-the-rest-api); 36 candidates alone can exceed that budget. |
| BrowserCode integration | `BrowserCodeVerifier.run()` exists, but the search pipeline never invokes it. The HTTP/UI integration exposes only a status check. | Either connect an optional bounded verifier to ranking with a reviewed execution boundary, or label it as diagnostics-only. A status button does not provide AI-assisted search. |
| Long operations | `frontend/app.js:36` sets a global busy flag; `backend/web.py` calls services directly; subprocess output is captured until completion. No job identifier, progress stream, cancellation or persistent operation journal exists. | Implement job lifecycle and per-repository operation serialization. Keep unrelated navigation usable, and report committed-but-not-pushed failures precisely. A threaded HTTP server alone does not implement the documented job workflow. |
| Browser login interaction | `backend/github/gh.py:19` buffers stdout/stderr until exit. No GUI display of the device code or intermediate login state exists. | Stream login instructions/status or provide a deliberate interactive login handoff. This is a code-level gap; a live sign-in was not attempted. The [official login flow](https://cli.github.com/manual/gh_auth_login) exposes a one-time device code. |
| GitHub controls | Backend methods exist for collaborator add/remove, secrets/variables, Actions run/cancel/rerun, PR reviews/update-branch, repository editing/listing and logout. These have no matching GUI flow in `frontend/app.js`. | Complete the documented flows selectively; group them under the relevant PR, Actions, Access or Settings view. |
| Project library | Recent projects work. Favorite/forget endpoints exist, but the UI only renders an Open button and a preexisting favorite marker. | Add Pin / Remove from recent, and show project/branch/remote context. |
| Git operations | No submodule service, hunk staging, working-tree discard/restore flow or reset workflow was found. Trash restoration and recovery branches are different operations. | Mark these explicitly deferred or implement the documented subset. Do not describe this release as full Git Bash replacement. |
| Everyday inputs | Remote, identity, branch and GitHub selector remain manual fields; opening a project does not populate them from that repository. PR/issue rows have no selection/detail action; View requires Advanced mode and entering a number. | Prefill repository defaults, use branch/remote selectors, and open details by clicking a row. Separate create and edit forms to avoid accidentally replacing existing text with a blank form. |
| Windows distribution | `START_WINDOWS.bat`, `start.sh` and an onedir build/smoke workflow described in exports are absent. The existing spec builds a onefile EXE; no built EXE was found or run. | Provide a verified launcher and documented build path. Keep Python-only browser setup simple; pin tested build dependencies separately from runtime dependencies. |
| Source packaging | `scripts/package_source.py:8` does not exclude `.grw`; the current personal settings file qualifies for inclusion. | Package an explicit source allowlist or exclude runtime state. Add a packaging check for local settings and other non-source files. |

## Simplification priorities

1. **Home:** two clear starting actions, Find a repository and Open/Create a project. Collapse the large empty Recent Projects panel and setup forms when they are not needed.
2. **Daily project flow:** show the active branch and actual push destination, separate Staged/Unstaged changes, and provide Review changes -> Commit -> Push. Prefill name/email/remote and retain a clear Commit & Push shortcut.
3. **GitHub:** use PR / Issues / Releases / Actions / Settings tabs with selectable rows. Reading a PR or issue should be available in Simple mode. Reserve Advanced mode for uncommon or high-impact operations.
4. **Finder:** show interpreted language/stack/constraints as editable chips, then results immediately. Move the large BrowserCode/Agent Reach diagnostic panel into Settings or a collapsed section. Show a concrete reason and source for each PASS/FAIL/UNKNOWN.
5. **Failures:** keep useful errors visible with the failed step, resulting repository state and a recovery action. A brief toast or raw JSON panel is insufficient for teammates who do not know Git commands.

The rendered UI has a consistent visual style and the checked Home widths did not overflow. The larger usability problem is form density, repeated manual inputs, hidden routine actions and incomplete state transitions.

## Recommended order of work

First fix the reproduced safety, ranking and recovery defects. Then connect authentication and job progress, followed by the daily workflow simplifications. Close or explicitly defer the remaining historical feature promises before adding more controls.

Use browser interaction regressions for the reproduced Accounts, staged-diff, Finder-explanation and stash-conflict failures. Existing `tests/test_frontend_contract.py` primarily checks strings and element presence, which did not detect those runtime failures. Keep the existing Git integration suite and add targeted destination/branch/history cases.

Evidence screenshots use synthetic repositories/account responses and are stored in `review-evidence-2026-09-09/`. They demonstrate the browser UI, not live GitHub account integration.
