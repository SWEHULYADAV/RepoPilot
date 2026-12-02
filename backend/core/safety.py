from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import urlsplit


class ConfirmationError(ValueError):
    pass


_REF_BAD = re.compile(r"(?:\.\.|[~^:?*\[\\\s]|@\{|//)")

# A remote URL's scheme, matched case-insensitively.
#
# This has to be a regex rather than `value.startswith("https://")`. Git treats
# a remote's scheme case-insensitively, so `HTTPS://user:token@host/repo.git`
# is a perfectly ordinary remote that clones and pushes -- but a case-sensitive
# prefix test does not match it. That left `credentialed_remote()` reporting a
# credentialed remote as clean, which is the answer every remote-write guard in
# git/service.py trusts, and `redact_remote()` handing the token back
# unredacted to whatever logs the remote.
_SCHEME_URL = re.compile(r"^(?:https?|ssh)://", re.IGNORECASE)


def _split_url(value: str):
    """Parse a remote URL that is known to carry a supported scheme.

    `urlsplit` already lower-cases the scheme, so the parsed result is
    normalised even though the caller's text is not.
    """
    return urlsplit(value)


def normalize_project_path(raw: str) -> Path:
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError("project path is required")
    path = Path(raw).expanduser().resolve()
    if not path.exists() or not path.is_dir():
        raise ValueError(f"project path does not exist: {path}")
    return path


def credentialed_remote(url: str) -> bool:
    """True when a remote URL carries a username or password in the URL itself.

    These are refused rather than honoured: a token embedded in a remote is
    written to `.git/config` in plain text and then copied into logs, error
    messages and process output. SSH is included because `ssh://user@host`
    names an account, which is the same class of surprise.
    """
    if not isinstance(url, str):
        return False
    value = url.strip()
    if not value:
        return False
    if _SCHEME_URL.match(value):
        parsed = _split_url(value)
        if parsed.password:
            return True
        if parsed.username and parsed.scheme in {"http", "https"}:
            return True
        return False
    return False


def redact_remote(url: str) -> str:
    """Strip any embedded credentials from a remote URL for display.

    Returning the input unchanged when there is nothing to redact is the
    point: this is what log lines are built from, so it has to be safe to call
    on every remote the app touches.
    """
    if not isinstance(url, str):
        return ""
    if value := url.strip():
        if _SCHEME_URL.match(value):
            p = _split_url(value)
            if p.username or p.password:
                host = p.hostname or ""
                port = f":{p.port}" if p.port else ""
                return f"{p.scheme}://***@{host}{port}{p.path}"
    return url


def validate_ref(ref: str) -> str:
    if not isinstance(ref, str) or not ref.strip():
        raise ValueError("ref is required")
    value = ref.strip()
    leaf = value.rsplit("/", 1)[-1]
    if value.startswith("-") or leaf.startswith("-"):
        raise ValueError("ref must not start with '-'")
    if value.endswith((".", "/")) or value.startswith("/"):
        raise ValueError("invalid ref")
    if _REF_BAD.search(value) or ".." in value:
        raise ValueError("invalid ref")
    return value


def ensure_confirmation(action: str, token: str | None) -> None:
    if token != action:
        raise ConfirmationError(f"confirmation token must equal {action!r}")
