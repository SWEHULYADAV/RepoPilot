# Contributing to GitRepoWorkbench

Thanks for helping improve GitRepoWorkbench! This project has a few strong
principles — keeping them intact is the main review criterion.

## Ground rules

1. **Stdlib-only runtime.** Browser-mode features must work with Python 3.11+
   standard library only. New dependencies require a discussion first; the only
   sanctioned extras are the optional desktop shell (`pywebview`) and build/test
   tools in `requirements.txt`.
2. **Safety before convenience.** Destructive operations need exact
   confirmation text, mutations run preflight checks first, and plain
   `git push --force` is never used. If your change adds a destructive path,
   add a confirmation + test for it.
3. **Evidence, not invention.** The Repo Finder treats AI as discovery +
   opinion, never truth. Hard language/stack evidence gates must never be
   relaxed by AI output, and missing evidence stays UNKNOWN instead of FAIL.
4. **Portable state.** Anything the app writes stays inside the application
   folder (`.grw/`). Nothing goes to `%LOCALAPPDATA%` or `~/.config`.
5. **Secrets never at rest.** Tokens go to `gh` via stdin; the app never stores
   or logs them. Log lines pass through the redaction filter — extend
   `backend/observability.py` if a new secret shape appears.

## Development workflow

```bash
python -m pytest -q          # all tests must pass
python app.py --self-test    # capability check
python app.py --browser      # run the UI
```

## Submitting changes

- Keep PRs focused: one behavior per PR.
- Add tests for every behavior change; bug fixes need a regression test.
- Update `CHANGELOG.md` under an "Unreleased" heading.
- Match existing code style (type hints, docstrings explaining *why*, no logs
  of user content beyond what error handling already shows).

## Reporting security issues

Please do not open public issues for security problems. This is a local
loopback tool — describe the attack path (endpoint + precondition) in a private
message to the maintainer, or open an issue titled "security" with minimal
detail and follow up privately.
