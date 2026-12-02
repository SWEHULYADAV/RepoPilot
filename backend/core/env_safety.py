from __future__ import annotations

import os

# Allowlisted child-process environment with secret-looking names stripped.
#
# APPDATA / LOCALAPPDATA are on the list because GitHub CLI resolves its
# credential store through them on Windows: `gh auth login` writes the token to
# %APPDATA%\GitHub CLI\hosts.yml. Without them gh could not find or persist a
# session, which is why sign-in had only ever been exercised against test
# doubles and never against the real binary.
#
# COMSPEC and PATHEXT are included because Windows resolves a bare executable
# name (gh, git) through them; a child process launched without them can fail
# to start at all.
KEEP_ENV = {
    "PATH", "HOME", "USERPROFILE", "SYSTEMROOT", "WINDIR",
    "TEMP", "TMP", "TMPDIR",
    "LANG", "LC_ALL",
    "APPDATA", "LOCALAPPDATA", "COMSPEC", "PATHEXT",
    "SYSTEMDRIVE", "PROGRAMDATA", "HOMEDRIVE", "HOMEPATH",
    # GitHub Enterprise Server installs gh into a versioned directory and reads
    # its own config location from these.
    "GH_CONFIG_DIR", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME",
    "NO_COLOR", "GH_PROMPT_DISABLED", "GH_PAGER", "PAGER",
}
SECRET_FRAGMENTS = ("TOKEN", "PASSWORD", "SECRET", "COOKIE", "AUTH", "KEY")


def safe_env(parent: dict[str, str]) -> dict[str, str]:
    """Allowlisted child-process environment with secret-looking names stripped.

    Matching is case-insensitive because Windows environment names are.
    """
    keep = {name.upper() for name in KEEP_ENV}
    fragments = tuple(part.upper() for part in SECRET_FRAGMENTS)
    out: dict[str, str] = {}
    for name, value in parent.items():
        upper = name.upper()
        if upper not in keep:
            continue
        # A keep-listed name that also looks like a secret is dropped rather
        # than passed on, so widening the allowlist can never leak one.
        if any(part in upper for part in fragments):
            continue
        out[name] = value
    # Windows tools still need a usable temp directory even if the parent had
    # none, and gh writes its credential file under a real APPDATA.
    for required, fallback in (("APPDATA", os.path.join(os.environ.get("USERPROFILE", ""), "AppData", "Roaming")),
                               ("LOCALAPPDATA", os.path.join(os.environ.get("USERPROFILE", ""), "AppData", "Local"))):
        if required not in out and os.name == "nt" and fallback.strip():
            out[required] = fallback
    return out
