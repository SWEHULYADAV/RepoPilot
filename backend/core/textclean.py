from __future__ import annotations

"""Text helpers for output that came from a child process.

`gh` and `bcode` both colour their terminal output with ANSI escapes. That text
is parsed and shown to the user, so the escapes have to go: a message reading
"build · model Error" was reaching the screen as

    build [0m Â· model [91m[1mError: [0m[1mError from provider

which is unreadable and looks like the app is broken.
"""

import re

# CSI sequences (colours, cursor moves), OSC sequences (window titles, hyperlinks)
# and the two-character escapes, plus a bare carriage return used for redraw.
_ANSI = re.compile(
    r"\x1b\[[0-?]*[ -/]*[@-~]"           # CSI ... final byte
    r"|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)"  # OSC ... BEL or ST
    r"|\x1b[@-Z\\-_]"                     # two-character escapes
)
# The escapes can also survive as literal "ESC[" if something already mangled
# them, e.g. "[0m" or "[91m" glued to the next word. No \b here: the "m" is
# followed by a letter, which is exactly the case that has to be caught.
_ANSI_LITERAL = re.compile(r"(?:^|(?<=\s))\[(?:[0-9]{1,3})[A-Za-z]")
# bcode prefixes each line with its stage and target, then whitespace:
#   "> build · muse-spark-1.3-contributor-free  Error: ... "
# The model id itself can contain spaces and hyphens, so the separator that
# matters is the run of whitespace before the real message. An optional stray
# "Â" is tolerated so already-mojibake'd text still matches.
_STAGE_PREFIX = re.compile(r"^\s*[>\-*]\s+[a-z][a-z0-9 _-]{0,24}?\s*[Â]?\s*[·|]\s*\S[^\n]*?[ \t]{2,}")


def strip_ansi(text: str) -> str:
    """Remove ANSI escape sequences and tidy the whitespace they leave behind."""
    if not text:
        return ""
    cleaned = _ANSI.sub("", text)
    cleaned = _ANSI_LITERAL.sub("", cleaned)
    # A CLI redraws a status line with \r, leaving several copies of it behind.
    cleaned = re.sub(r"\r", "\n", cleaned)
    cleaned = re.sub(r"[ \t]+\n", "\n", cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return cleaned.strip()


def event_text(event: dict) -> str:
    """Pull the text payload out of one raw bcode JSON event.

    The shape differs per event type, so every plausible field is checked
    rather than assuming one. Returns "" when the event carries no text.

    This lives here, not in the search pipeline, because two modules need it:
    the pipeline's streaming enhancer and the BrowserCode provider that reads
    the provider's event stream. The provider cannot import the pipeline
    (the pipeline already imports the provider), so the shared helper has to
    sit below both.
    """
    if not isinstance(event, dict):
        return ""
    for key in ("text", "content", "message"):
        value = event.get(key)
        if isinstance(value, str) and value.strip():
            return value
    part = event.get("part") or event.get("parts")
    if isinstance(part, dict):
        for key in ("text", "content"):
            value = part.get(key)
            if isinstance(value, str) and value.strip():
                return value
    if isinstance(part, list):
        chunks = []
        for item in part:
            if isinstance(item, dict):
                value = item.get("text")
                if isinstance(value, str):
                    chunks.append(value)
        if chunks:
            return "".join(chunks)
    for key in ("info", "delta"):
        node = event.get(key)
        if isinstance(node, dict):
            value = node.get("text")
            if isinstance(value, str):
                return value
    return ""


def one_line(text: str, *, limit: int = 300) -> str:
    """Collapse a multi-line, colourised process error into one sentence.

    Two things are removed beyond the escapes: a carriage-return redraw (so
    "10%\r50%\r100%" becomes one line, not three), and a leading stage banner
    such as "> build - some-model", which is noise around the actual reason.
    """
    cleaned = strip_ansi(text)
    if not cleaned:
        return ""
    lines = [line.strip() for line in cleaned.splitlines() if line.strip()]
    if not lines:
        return ""
    # The useful part of a CLI error is its last non-empty line.
    chosen = _STAGE_PREFIX.sub("", lines[-1]).strip()
    # Some CLIs put the stage banner on its own line and the reason after it.
    if len(chosen) < 12 and len(lines) > 1:
        chosen = (_STAGE_PREFIX.sub("", lines[-2]).strip() + " " + chosen).strip()
    if chosen.startswith((">", "-", "*")) and " · " in chosen:
        tail = chosen.split(" · ", 1)[1].strip()
        if tail:
            chosen = tail
    if len(chosen) > limit:
        chosen = chosen[: limit - 1].rstrip() + "…"
    return chosen

