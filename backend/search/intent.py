from __future__ import annotations

from dataclasses import dataclass, asdict
import re
from typing import Any


@dataclass(frozen=True)
class SearchIntent:
    task: str
    language: str | None
    stacks: tuple[str, ...]
    must_have: tuple[str, ...]
    avoid: tuple[str, ...]
    terms: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


LANGUAGES = {
    "Python": [r"\bPython\b"],
    "TypeScript": [r"\bTypeScript\b", r"\bTS\b(?=\s+(?:app|api|library|cli|project|code))"],
    "JavaScript": [r"\bJavaScript\b", r"\bJS\b(?=\s+(?:app|api|library|cli|project|code))"],
    "Rust": [r"\bRust\b"],
    "Java": [r"\bJava\b"],
    "Kotlin": [r"\bKotlin\b"],
    "C#": [r"\bC#\b", r"\bCSharp\b"],
    "C++": [r"\bC\+\+\b", r"\bCPP\b"],
    "Ruby": [r"\bRuby\b"],
    "PHP": [r"\bPHP\b"],
    "Swift": [r"\bSwift\b"],
    "Dart": [r"\bDart\b"],
}

# Language names that are not also everyday English words, so a lowercase
# mention is unambiguous evidence of the language.
CASE_INSENSITIVE_LANGUAGES = {"Python", "TypeScript", "JavaScript", "Kotlin", "C#", "C++", "PHP", "Java"}

STACK_RULES: list[tuple[str, list[str]]] = [
    ("playwright", [r"\bPlaywright\b"]),
    ("selenium", [r"\bSelenium\b"]),
    ("puppeteer", [r"\bPuppeteer\b"]),
    ("fastapi", [r"\bFastAPI\b"]),
    ("django", [r"\bDjango\b"]),
    ("flask", [r"\bFlask\b"]),
    ("react", [
        r"\bReact(?:\.js)?\s+(?:app|application|frontend|component|components|web|library|framework|project|code)\b",
        r"\b(?:using|with|built\s+with)\s+React(?:\.js)?\b",
    ]),
    ("nextjs", [r"\bNext\.js\b", r"\bNextJS\b"]),
    ("nodejs", [r"\bNode\.js\b", r"\bNodeJS\b", r"\busing\s+Node\b"]),
    ("express", [r"\bExpress\.js\b", r"\busing\s+Express\b", r"\bExpress\s+framework\b"]),
    ("fiber", [r"\busing\s+Fiber\b", r"\bFiber\s+(?:web|HTTP|API|framework)\b"]),
    ("gin", [r"\busing\s+Gin\b", r"\bGin\s+(?:web|HTTP|API|framework)\b"]),
    ("cobra", [r"\bCobra\b(?=\s+(?:CLI|command|framework)\b)", r"\b(?:using|with)\s+Cobra\b"]),
    ("spring boot", [r"\bSpring\s+Boot\b"]),
    ("spring", [r"\bSpring\s+(?:Framework|MVC|WebFlux)\b"]),
    ("tokio", [r"\bTokio\b"]),
    ("cloudflare workers", [r"\bCloudflare\s+Workers\b"]),
    ("docker", [r"\bDocker\b", r"\bDocker\s+Compose\b"]),
    ("kubernetes", [r"\bKubernetes\b", r"\bK8s\b"]),
    ("graphql", [r"\bGraphQL\b"]),
]

MECHANISM_RULES: list[tuple[str, list[str]]] = [
    ("network interception", [r"\bintercept(?:s|ing|ion)?\b.{0,30}\bnetwork\b", r"\bnetwork\b.{0,30}\b(?:request|response|traffic|intercept)\w*\b", r"\bCDP\b"]),
    ("media url extraction", [r"\b(?:m3u8|hls|media)\b.{0,40}\b(?:url|link|extract|capture|stream)\w*\b", r"\bextract\w*\b.{0,30}\b(?:m3u8|media|stream)\b"]),
    ("offline mode", [r"\boffline\s+mode\b", r"\bwork(?:s|ing)?\s+offline\b"]),
    ("shell completion", [r"\bshell\s+completion\b", r"\bcompletion\s+(?:scripts?|support)\b"]),
    ("session resumption", [r"\bsession\s+resum(?:e|ption|ing)\b", r"\breconnect\w*\b.{0,30}\bsession\b"]),
    ("openapi", [r"\bOpenAPI\b", r"\bSwagger\b"]),
    ("automatic docs", [r"\bautomatic\s+(?:api\s+)?docs?\b", r"\bauto-generated\s+docs?\b"]),
    ("source analysis", [r"\b(?:analy[sz]e|parse|inspect)\w*\b.{0,30}\bsource\s+code\b"]),
]

STOPWORDS = {
    "a", "an", "the", "and", "or", "for", "to", "of", "in", "on", "with", "using", "use", "build", "make", "find",
    "need", "needs", "that", "this", "it", "from", "my", "our", "your", "best", "repo", "repository", "project", "code",
    "must", "should", "support", "supports", "without", "avoid", "no", "only", "results", "as", "into", "app", "tool",
}


def _stack_aliases() -> dict[str, list[str]]:
    return {
        "nodejs": ["node.js", "nodejs", "node"],
        "nextjs": ["next.js", "nextjs"],
        "spring boot": ["spring boot"],
        "cloudflare workers": ["cloudflare workers"],
    }


def _negated_names(text: str) -> set[str]:
    names = {name for name, _ in STACK_RULES}
    aliases = _stack_aliases()
    found: set[str] = set()
    lower = text.lower()
    negative = re.compile(
        r"\b(?:avoid(?:\s+using)?|without(?:\s+using)?|exclude|not\s+using|alternative\s+to|"
        r"no\s+need\s+for|do\s+not\s+use|don't\s+use)\b",
        re.I,
    )
    for clause in re.split(r"[;.!?]", lower):
        match = negative.search(clause)
        if not match:
            continue
        tail = clause[match.end():]
        # Stop when the user pivots back to a positive preference.
        tail = re.split(r",\s*(?:use|prefer|choose)\b|\b(?:but|instead|rather)\b", tail, maxsplit=1)[0]
        for name in names:
            variants = aliases.get(name, [name])
            if any(re.search(rf"(?<![a-z0-9]){re.escape(v)}(?![a-z0-9])", tail, re.I) for v in variants):
                found.add(name)
    for name in names:
        variants = aliases.get(name, [name])
        for variant in variants:
            v = re.escape(variant)
            patterns = [
                rf"\bno\s+{v}\b",
            ]
            if any(re.search(p, lower, re.I) for p in patterns):
                found.add(name)
    return found


def _language(text: str) -> str | None:
    # Explicit target clauses win over incidental language names in the object being processed.
    for name in LANGUAGES:
        if re.search(rf"\b(?:in|using|with|written\s+in)\s+{re.escape(name)}\b", text, re.I):
            return name
        if re.search(rf"\b{re.escape(name)}\s+only\b", text, re.I):
            return name
    # Go needs case/context handling because lowercase 'go' is ordinary English.
    if re.search(r"\bGo\s+(?:API|CLI|service|server|library|tool|app|project|code|module|package|backend|client)\b", text):
        return "Go"
    if re.search(r"\bGo\s+(?:Cobra|Gin|Fiber)\b", text):
        return "Go"
    if re.search(r"\bGo\s+[A-Za-z0-9_.+#-]+\s+(?:API|CLI|service|server|library|tool|app|project|code|module|package|backend|client)\b", text):
        return "Go"
    if re.search(r"\b(?:in|using|with|written\s+in)\s+Go\b", text):
        return "Go"
    # Shell is only a language when explicitly named as a target, not because shell completion is requested.
    if re.search(r"\b(?:Bash|Shell)\s+(?:script|CLI|tool|project)\b", text) or re.search(r"\b(?:in|using)\s+(?:Bash|Shell)\b", text):
        return "Shell"
    for name, patterns in LANGUAGES.items():
        # Case matters only for names that are also ordinary English. Nobody
        # writes "Python" with a capital when typing a search box, so a
        # case-sensitive match here missed the language on most real tasks
        # ("python tool to download instagram photos"). "Rust", "Swift", "Dart"
        # and "Go" stay case-sensitive: lowercased, they are just words.
        flags = re.I if name in CASE_INSENSITIVE_LANGUAGES else 0
        if any(re.search(p, text, flags) for p in patterns):
            return name
    return None


def _terms(text: str, *, excluded_stacks: set[str] | None = None) -> tuple[str, ...]:
    tokens = re.findall(r"[A-Za-z0-9][A-Za-z0-9_.+#-]{1,40}", text.lower())
    excluded: set[str] = set()
    aliases = _stack_aliases()
    for name in excluded_stacks or set():
        for variant in aliases.get(name, [name]):
            excluded.update(re.findall(r"[a-z0-9][a-z0-9_.+#-]*", variant.lower()))
    clean = []
    for token in tokens:
        t = token.strip("._-+")
        if len(t) < 3 or t in STOPWORDS or t.isdigit() or t in excluded:
            continue
        if t not in clean:
            clean.append(t)
    return tuple(clean[:18])


def normalize_language(value: str | None) -> str | None:
    """Map what a person types to the name GitHub's `language:` qualifier uses.

    "py", "python3" and "PYTHON" all mean `language:Python`; an unrecognised
    name is passed through with its own capitalisation rather than dropped,
    because GitHub knows far more languages than the table above.
    """
    text = str(value or "").strip()
    if not text:
        return None
    lowered = text.lower()
    synonyms = {
        "py": "Python", "python3": "Python", "node": "JavaScript", "node.js": "JavaScript",
        "nodejs": "JavaScript", "js": "JavaScript", "ts": "TypeScript", "golang": "Go",
        "c#": "C#", "csharp": "C#", "cpp": "C++", "c++": "C++", "objc": "Objective-C",
        "bash": "Shell", "sh": "Shell", "shell": "Shell", "rs": "Rust", "rb": "Ruby",
    }
    if lowered in synonyms:
        return synonyms[lowered]
    for name in LANGUAGES:
        if name.lower() == lowered:
            return name
    if lowered == "go":
        return "Go"
    return text


def normalize_stacks(value) -> tuple[str, ...]:
    """Accept a list, or one comma/slash separated string, of framework names."""
    if value is None:
        return ()
    items = value if isinstance(value, (list, tuple)) else re.split(r"[,/|+]", str(value))
    out: list[str] = []
    for item in items:
        name = " ".join(str(item).strip().lower().split())
        if name and name not in out:
            out.append(name)
    return tuple(out[:6])


def interpret_task(task: str, *, language: str | None = None, stacks=None) -> SearchIntent:
    """Read a task into constraints, with the user's own answers taking priority.

    `language` and `stacks` come from the form fields next to the task box.
    Naming a stack is the single most useful thing a person can tell this
    search — it is what separates "some automation repo" from "the Playwright
    one" — and reading it out of prose is guesswork, so when it is given
    explicitly it overrides (language) or extends (stacks) what the text
    scanner inferred. Both then become ordinary evidence constraints.
    """
    if not isinstance(task, str) or not task.strip():
        raise ValueError("task must be a non-empty string")
    text = task.strip()
    avoid = _negated_names(text)
    detected: list[str] = []
    for name, patterns in STACK_RULES:
        if name in avoid:
            continue
        if any(re.search(p, text, re.I) for p in patterns):
            detected.append(name)
    chosen = [name for name in normalize_stacks(stacks) if name not in avoid]
    must: list[str] = []
    for name, patterns in MECHANISM_RULES:
        if any(re.search(p, text, re.I | re.S) for p in patterns):
            must.append(name)
    return SearchIntent(
        task=text,
        language=normalize_language(language) or _language(text),
        stacks=tuple(dict.fromkeys(chosen + detected)),
        must_have=tuple(dict.fromkeys(must)),
        avoid=tuple(sorted(avoid)),
        terms=_terms(text, excluded_stacks=avoid),
    )
