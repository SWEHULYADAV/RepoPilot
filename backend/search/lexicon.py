from __future__ import annotations

"""Lateral vocabulary: the other words a repository could have been named.

GitHub's repository search is lexical. It matches the words in a name,
description, README and topic list — so a search for "instagram downloader"
never reaches `instaloader`, `gallery-dl` or `ig-scraper`, which are exactly
the repositories a person wanted. Authors compress ("dl", "yt", "ig"), invent
portmanteaus ("instaloader"), and reach for a more fashionable synonym
("harvester", "sniper", "forge") — and the more popular a project is, the more
likely its name is a coinage rather than a description.

Three lateral channels close most of that gap, in rough order of value:

1. **Topics.** Maintainers tag `instagram`, `downloader`, `scraper` even when
   the name is a pun, and GitHub normalises topics to lowercase slugs. A
   `topic:` lane is the single most reliable way past a clever name.
2. **Synonyms.** The groups below map a concept to the words authors actually
   use for it, gathered from how popular repositories in each category are
   named, so "downloader" also reaches "grabber", "fetcher" and "ripper".
3. **Name shapes.** Repository names concatenate and abbreviate their subject
   ("instaloader", "yt-dlp", "gallery-dl"), which plain multi-word search will
   not match. `name_variants` rebuilds those shapes.

This is retrieval only. Everything here widens which repositories are *looked
at*; nothing here can make one pass an evidence gate — language, stack and
must-have checks still run on the user's own words in `evidence.py`.
"""

import re

# Concept -> the other words authors use for it. Bidirectional: matching any
# member of a group suggests the rest. Kept to terms that really appear in
# repository names; a loose thesaurus would just add noise lanes.
SYNONYM_GROUPS: tuple[tuple[str, ...], ...] = (
    ("downloader", "download", "dl", "grabber", "fetcher", "ripper", "saver", "getter"),
    ("uploader", "upload", "publisher", "pusher", "sync"),
    ("scraper", "scrape", "crawler", "spider", "harvester", "extractor", "miner"),
    ("parser", "parse", "lexer", "tokenizer", "reader"),
    ("converter", "convert", "transcoder", "transformer", "conv", "translator"),
    ("generator", "gen", "builder", "creator", "factory", "forge", "maker"),
    ("manager", "mgr", "manage", "organizer", "admin", "controller"),
    ("monitor", "watcher", "watch", "tracker", "observer", "sentry", "probe"),
    ("dashboard", "panel", "console", "ui", "frontend", "board"),
    ("wrapper", "sdk", "client", "binding", "bindings", "lib", "library"),
    ("cli", "terminal", "tui", "shell", "console", "command-line", "cmd"),
    ("bot", "automation", "automate", "robot", "agent", "worker"),
    ("proxy", "tunnel", "relay", "gateway", "bridge", "forwarder"),
    ("search", "finder", "find", "lookup", "query", "seek", "discovery"),
    ("editor", "edit", "ide", "studio", "workbench", "composer"),
    ("viewer", "view", "preview", "reader", "browser", "inspector"),
    ("player", "play", "playback", "stream", "streamer"),
    ("recorder", "record", "capture", "grabber", "logger"),
    ("template", "boilerplate", "starter", "scaffold", "skeleton", "seed", "kit"),
    ("example", "examples", "demo", "sample", "playground", "showcase"),
    ("tester", "test", "testing", "spec", "check", "qa", "assert"),
    ("benchmark", "bench", "perf", "performance", "profiler"),
    ("formatter", "format", "beautifier", "prettier", "linter"),
    ("notes", "note", "memo", "journal", "notebook", "wiki"),
    ("password", "passwd", "credential", "vault", "secret", "keyring"),
    ("chat", "messenger", "im", "talk", "messaging"),
    ("summarizer", "summary", "summarize", "tldr", "digest"),
    ("translator", "translate", "i18n", "localization", "l10n"),
    ("scheduler", "schedule", "cron", "timer", "queue"),
    ("installer", "install", "setup", "bootstrap", "provisioner"),
    ("updater", "update", "upgrade", "patcher"),
    ("backup", "snapshot", "archive", "mirror", "clone"),
    ("analyzer", "analysis", "analytics", "inspector", "audit", "scanner"),
    ("visualizer", "visualization", "chart", "graph", "plot", "diagram"),
    ("recommender", "recommendation", "suggest", "suggester"),
    ("classifier", "classification", "detector", "detection", "recognizer"),
    ("compressor", "compress", "zip", "packer", "minifier"),
    ("encryption", "encrypt", "crypto", "cipher", "secure"),
    ("authentication", "auth", "login", "oauth", "sso", "identity"),
    ("database", "db", "store", "storage", "datastore"),
    ("api", "rest", "endpoint", "service", "server", "backend"),
    ("llm", "ai", "gpt", "genai", "copilot", "assistant", "chatbot"),
    ("game", "gaming", "engine", "gamedev"),
    ("wallpaper", "background", "theme", "skin"),
)

# Brands and products whose repositories are usually named with the short form.
ABBREVIATIONS: dict[str, tuple[str, ...]] = {
    "instagram": ("insta", "ig", "gram", "instagrapi"),
    "youtube": ("yt", "ytdl", "ytdlp"),
    "twitter": ("tweet", "tweets", "x"),
    "facebook": ("fb", "meta"),
    "tiktok": ("tt", "douyin"),
    "whatsapp": ("wa", "wapp"),
    "telegram": ("tg", "tgram"),
    "linkedin": ("li", "lnkd"),
    "reddit": ("praw", "subreddit"),
    "spotify": ("spotdl", "spotipy"),
    "discord": ("dc", "discordjs", "discordpy"),
    "kubernetes": ("k8s", "kube"),
    "javascript": ("js",),
    "typescript": ("ts",),
    "python": ("py", "python3"),
    "documentation": ("docs", "doc"),
    "configuration": ("config", "conf", "cfg"),
    "repository": ("repo",),
    "screenshot": ("shot", "screencap", "capture"),
    "image": ("img", "picture", "photo"),
    "video": ("vid", "movie", "clip"),
    "audio": ("sound", "music", "mp3"),
    "subtitle": ("sub", "subs", "srt"),
    "translation": ("i18n", "translate"),
    "authentication": ("auth",),
    "application": ("app",),
    "management": ("mgmt", "manager"),
    "windows": ("win", "win32"),
    "android": ("droid",),
    "message": ("msg",),
    "notification": ("notify", "push"),
}

# Suffix pairs that are the same concept in different word shapes, so
# "download" also reaches "downloader" and "downloading".
_SUFFIX_PAIRS = (("er", ""), ("or", ""), ("ing", ""), ("s", ""), ("", "er"), ("", "ing"), ("", "s"))

_WORD_RE = re.compile(r"[a-z0-9][a-z0-9+#]*")


def _index() -> dict[str, tuple[str, ...]]:
    """word -> every other word that means roughly the same thing."""
    table: dict[str, set[str]] = {}
    for group in SYNONYM_GROUPS:
        for word in group:
            table.setdefault(word, set()).update(x for x in group if x != word)
    for word, shorts in ABBREVIATIONS.items():
        table.setdefault(word, set()).update(shorts)
        for short in shorts:
            table.setdefault(short, set()).add(word)
    return {key: tuple(sorted(value)) for key, value in table.items()}


SYNONYM_INDEX = _index()


def _morphological(word: str) -> list[str]:
    """"download" <-> "downloader" <-> "downloading", without a stemmer."""
    out: list[str] = []
    for have, want in _SUFFIX_PAIRS:
        if have and not word.endswith(have):
            continue
        base = word[: len(word) - len(have)] if have else word
        if len(base) < 3:
            continue
        candidate = base + want
        if candidate != word and len(candidate) >= 3:
            out.append(candidate)
    return out


def aliases_for(term: str) -> list[str]:
    """Other names for one term, best first. Empty when nothing is known."""
    word = str(term or "").strip().lower()
    if len(word) < 3:
        return []
    known = list(SYNONYM_INDEX.get(word, ()))
    seen = {word}
    out: list[str] = []
    for candidate in known + _morphological(word):
        if candidate not in seen:
            seen.add(candidate)
            out.append(candidate)
    return out


def expand_terms(terms, *, per_term: int = 3, limit: int = 12) -> list[str]:
    """Alternative vocabulary for a whole term list, ordered by source term.

    Bounded twice over — per term and overall — because each extra word only
    earns its place if it can change which repositories come back, and a long
    tail of near-synonyms mostly dilutes a query.
    """
    out: list[str] = []
    have = {str(t).strip().lower() for t in terms if str(t).strip()}
    for term in terms:
        for alias in aliases_for(term)[:per_term]:
            if alias not in have and alias not in out:
                out.append(alias)
            if len(out) >= limit:
                return out
    return out


def name_variants(terms, *, limit: int = 6) -> list[str]:
    """The shapes a repository name would take for these terms.

    `instagram downloader` is rarely the name; `instagram-downloader`,
    `instagramdownloader`, `insta-dl` and `instaloader` are. Two-word joins
    cover the overwhelming majority of real names, so only the first two
    meaningful terms are combined.
    """
    words = [w for w in (str(t).strip().lower() for t in terms) if len(w) >= 3][:3]
    if not words:
        return []
    out: list[str] = []

    def add(value: str) -> None:
        if value and value not in out and 3 <= len(value) <= 40:
            out.append(value)

    if len(words) >= 2:
        first, second = words[0], words[1]
        shorts_first = [first] + [a for a in ABBREVIATIONS.get(first, ()) if len(a) >= 2][:1]
        shorts_second = [second] + [a for a in SYNONYM_INDEX.get(second, ()) if 2 <= len(a) <= 6][:1]
        for a in shorts_first:
            for b in shorts_second:
                add(f"{a}-{b}")
                add(f"{a}{b}")
    for word in words[:2]:
        for alias in aliases_for(word)[:2]:
            add(alias)
    return out[:limit]


def topics_for(intent, *, limit: int = 6) -> list[str]:
    """GitHub topic slugs worth querying for this intent.

    Topics survive a clever name: maintainers still tag `instagram` and
    `downloader` on a repository called `instaloader`. Slugs are lowercase,
    hyphenated and carry no dots, so `Next.js` has to become `nextjs`.
    """
    out: list[str] = []

    def add(value: str) -> None:
        slug = re.sub(r"[^a-z0-9-]+", "-", str(value or "").strip().lower().replace(".", "")).strip("-")
        if slug and len(slug) >= 2 and slug not in out:
            out.append(slug)

    for stack in getattr(intent, "stacks", ()) or ():
        add(stack)
    for term in (getattr(intent, "terms", ()) or ())[:6]:
        if len(term) >= 3 and _WORD_RE.fullmatch(term):
            add(term)
    language = getattr(intent, "language", None)
    if language:
        add(language)
    return out[:limit]
