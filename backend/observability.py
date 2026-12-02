from __future__ import annotations

"""File logging for GitRepoWorkbench.

Stdlib-only rotating logs under `.grw/logs/`. Every message is redacted before
it reaches disk so GitHub tokens and URLs with embedded credentials can never
leak into a logfile. Console/desktop output is intentionally untouched.
"""

from logging import Formatter, Filter, LogRecord, getLogger
from logging.handlers import RotatingFileHandler
from pathlib import Path
import os
import re
import time

from backend.core.runtime import state_dir

LOG_DIR_NAME = "logs"
LOG_FILE_NAME = "grw.log"
MAX_BYTES = 512 * 1024
BACKUP_COUNT = 3

# Personal access tokens (classic ghp_/gho_/ghu_/ghs_/ghr_ and fine-grained
# github_pat_), Authorization bearer values, and URLs with user:password@.
_GH_TOKEN_RE = re.compile(r"\bgh[pousr]_[A-Za-z0-9]{16,}\b")
_GH_PAT_RE = re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b")
_BEARER_RE = re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{16,}")
# Case-insensitive on purpose, for the same reason the credential guard in
# core/safety.py is: git and HTTP both treat a URL scheme case-insensitively, so
# `HTTPS://user:pass@host` is an ordinary remote whose password was being
# written to grw.log in plain text.
_CRED_URL_RE = re.compile(r"\b(https?|ssh)://[^\s/@]+:[^\s/@]+@([^\s]*)", re.IGNORECASE)

# Provider key shapes seen in the wild. The app is a GitHub client, but it runs
# `gh`, `git` and a model provider as children and logs their stderr, so any of
# these can end up in a message. Every pattern needs a length floor: a redactor
# that fires on ordinary words turns a log into noise, and a log nobody reads
# protects nothing either.
_PROVIDER_RES = (
    re.compile(r"\bsk-ant-[A-Za-z0-9_-]{16,}"),          # Anthropic
    re.compile(r"\bsk-proj-[A-Za-z0-9_-]{16,}"),          # OpenAI project key
    re.compile(r"\bsk-[A-Za-z0-9]{32,}"),                 # OpenAI legacy
    re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}"),        # Slack
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),                  # AWS access key id
    re.compile(r"\bAIza[A-Za-z0-9_-]{30,}"),              # Google API key
    re.compile(r"\bglpat-[A-Za-z0-9_-]{16,}"),            # GitLab
    re.compile(r"\bhf_[A-Za-z0-9]{30,}"),                 # HuggingFace
    re.compile(r"\bnpm_[A-Za-z0-9]{30,}"),                # npm
    # A Slack incoming-webhook URL is itself the credential: anyone holding it
    # can post to the channel. It has no user:password@ for the URL pattern to
    # find, so it needs naming.
    re.compile(r"https://hooks\.slack\.com/services/[^\s]+"),
)

# `token=...`, `"api_key": "..."`, `password=...` and friends. Catches the long
# tail of keys that have no recognisable prefix, which is the majority of them.
#
# Every group is written so that it always participates. An earlier version used
# a backreference to the optional quote, which cannot match when the quote is
# absent -- so the pattern silently never fired on `token=value`, the single most
# common way a secret reaches a log.
_ASSIGNED_SECRET_RE = re.compile(
    r"(?i)\b([a-z0-9_.-]*(?:token|secret|password|passwd|api[_-]?key|apikey|"
    r"access[_-]?key|private[_-]?key|credential|auth)[a-z0-9_.-]*)"
    r"([\"']?)(\s*[:=]\s*)([\"']?)[^\s\"',;]{8,}"
)

# A private key is worth catching as a block rather than as tokens: its body is
# base64 with no recognisable shape, and one line of it is enough to matter.
_PRIVATE_KEY_RE = re.compile(
    r"(?s)-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?-----END [A-Z0-9 ]*PRIVATE KEY-----")
_PRIVATE_KEY_HEAD_RE = re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")


def redact(message: object) -> str:
    """Return `message` as text with secrets replaced. Never raises."""
    text = str(message)
    text = _CRED_URL_RE.sub(lambda m: f"{m.group(1)}://***:***@{m.group(2)}", text)
    for pattern in (_GH_TOKEN_RE, _GH_PAT_RE, _BEARER_RE, *_PROVIDER_RES):
        text = pattern.sub("***REDACTED***", text)
    text = _ASSIGNED_SECRET_RE.sub(
        lambda m: f"{m.group(1)}{m.group(2)}{m.group(3)}{m.group(4)}***REDACTED***",
        text)
    # An unterminated key (a traceback cut mid-block) still must not be printed
    # verbatim, so collapse the remainder of the line rather than leaking it.
    text = _PRIVATE_KEY_RE.sub("***REDACTED PRIVATE KEY***", text)
    text = _PRIVATE_KEY_HEAD_RE.sub("***REDACTED PRIVATE KEY***", text)
    return text


class RedactionFilter(Filter):
    """Redact the rendered message before any formatter sees it."""

    def filter(self, record: LogRecord) -> bool:
        record.msg = redact(record.getMessage())
        record.args = ()
        return True


class RedactingFormatter(Formatter):
    """UTC timestamps, and a final redaction pass that also covers tracebacks."""

    converter = time.gmtime  # type: ignore[assignment]

    def format(self, record: LogRecord) -> str:
        return redact(super().format(record))


def default_log_dir() -> Path:
    """Same portable location policy as web._settings_default_path: inside the app folder."""
    return state_dir() / LOG_DIR_NAME


def setup_logging(base_dir: Path | None = None, *, level: str | None = None, force: bool = False):
    """Attach one rotating redacting file handler to the `grw` logger.

    Idempotent (repeat calls are no-ops unless force=True). Reads GRW_LOG_LEVEL
    (DEBUG/INFO/WARNING/ERROR, default INFO). Never raises: on an unwritable
    location logging is silently skipped — the app must keep working.
    """
    logger = getLogger("grw")
    if getattr(logger, "_grw_configured", False) and not force:
        return logger
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        try:
            handler.close()
        except Exception:
            pass
    directory = Path(base_dir) if base_dir else default_log_dir()
    try:
        directory.mkdir(parents=True, exist_ok=True)
        handler = RotatingFileHandler(
            directory / LOG_FILE_NAME, maxBytes=MAX_BYTES, backupCount=BACKUP_COUNT, encoding="utf-8"
        )
    except Exception:
        return logger
    name = (level or os.environ.get("GRW_LOG_LEVEL") or "INFO").strip().upper()
    logger.setLevel(getattr(logging_levels, name, logging_levels.INFO))
    handler.setFormatter(RedactingFormatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
    logger.addHandler(handler)
    logger.propagate = False
    logger._grw_configured = True  # type: ignore[attr-defined]
    return logger


class logging_levels:
    """Indirection so `getattr(logging_levels, NAME, INFO)` cannot crash on odd env values."""

    DEBUG = 10
    INFO = 20
    WARNING = 30
    ERROR = 40
    CRITICAL = 50
