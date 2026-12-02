from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
import json
import re
import tomllib
from typing import Iterable

from .intent import SearchIntent


class EvidenceState(str, Enum):
    PASS = "PASS"
    FAIL = "FAIL"
    UNKNOWN = "UNKNOWN"


@dataclass(frozen=True)
class Evidence:
    state: EvidenceState
    reason: str
    sources: tuple[str, ...] = ()

    def to_dict(self) -> dict:
        return {"state": self.state.value, "reason": self.reason, "sources": list(self.sources)}


DEP_NORMALIZE = re.compile(r"[^a-z0-9_.+/-]+")


def _norm_dep(value: str) -> str:
    value = value.strip().lower()
    value = re.split(r"[<>=!~;\s\[\]'\"]", value, maxsplit=1)[0]
    return value.strip(" ,:\t")


def _generic_tokens(text: str) -> set[str]:
    tokens = set()
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        for token in re.findall(r"[A-Za-z0-9_.+/@-]{3,100}", line):
            low = token.lower().strip("'\",:[]{}()")
            if any(x in low for x in ("http://", "https://")):
                continue
            tokens.add(low)
    return tokens


def parse_manifest(name: str, text: str) -> set[str]:
    if not isinstance(text, str):
        return set()
    lower_name = name.lower()
    out: set[str] = set()
    try:
        if lower_name == "pyproject.toml":
            data = tomllib.loads(text)
            project = data.get("project", {}) if isinstance(data, dict) else {}
            for dep in project.get("dependencies", []) if isinstance(project, dict) else []:
                if isinstance(dep, str) and (d := _norm_dep(dep)):
                    out.add(d)
            poetry = (((data.get("tool") or {}).get("poetry") or {}).get("dependencies") or {}) if isinstance(data, dict) else {}
            if isinstance(poetry, dict):
                out.update(str(k).lower() for k in poetry if str(k).lower() != "python")
            return out
        if lower_name in {"package.json", "package-lock.json"}:
            data = json.loads(text)
            if lower_name == "package.json" and isinstance(data, dict):
                for key in ("dependencies", "devDependencies", "peerDependencies", "optionalDependencies"):
                    deps = data.get(key, {})
                    if isinstance(deps, dict):
                        out.update(str(k).lower() for k in deps)
            elif isinstance(data, dict):
                packages = data.get("packages", {})
                if isinstance(packages, dict):
                    for key in packages:
                        if key.startswith("node_modules/"):
                            out.add(key.split("node_modules/", 1)[1].lower())
                deps = data.get("dependencies", {})
                if isinstance(deps, dict):
                    out.update(str(k).lower() for k in deps)
            return out
        if lower_name == "cargo.toml":
            data = tomllib.loads(text)
            for key in ("dependencies", "dev-dependencies", "build-dependencies"):
                deps = data.get(key, {}) if isinstance(data, dict) else {}
                if isinstance(deps, dict):
                    out.update(str(k).lower() for k in deps)
            return out
        if lower_name == "composer.json":
            data = json.loads(text)
            if isinstance(data, dict):
                for key in ("require", "require-dev"):
                    deps = data.get(key, {})
                    if isinstance(deps, dict):
                        out.update(str(k).lower() for k in deps)
            return out
    except (ValueError, tomllib.TOMLDecodeError, json.JSONDecodeError, TypeError):
        return _generic_tokens(text)

    if lower_name.startswith("requirements") and lower_name.endswith(".txt"):
        for line in text.splitlines():
            line = line.split("#", 1)[0].strip()
            if line and not line.startswith(("-r", "--", "git+", "http")):
                if d := _norm_dep(line):
                    out.add(d)
        return out
    if lower_name == "setup.py":
        for match in re.findall(r"['\"]([A-Za-z0-9_.+-]+)(?:[^'\"]*)['\"]", text):
            if match.lower() not in {"setup", "name", "version", "description"}:
                out.add(match.lower())
        return out
    if lower_name in {"setup.cfg", "pipfile", "poetry.lock"}:
        return {x for x in _generic_tokens(text) if x not in {"install_requires", "requires", "version", "python_version"}}
    if lower_name in {"pnpm-lock.yaml", "yarn.lock", "bun.lockb"}:
        tokens = _generic_tokens(text)
        for token in list(tokens):
            clean = token.lstrip("/@").split("@", 1)[0] if token.count("@") > 1 else token.lstrip("/")
            if clean and clean not in {"version", "resolution", "dependencies"}:
                out.add(clean)
        return out or tokens
    if lower_name in {"cargo.lock"}:
        out.update(m.group(1).lower() for m in re.finditer(r'^name\s*=\s*["\']([^"\']+)', text, re.M))
        return out
    if lower_name in {"go.mod", "go.sum"}:
        for token in re.findall(r"(?:github\.com|golang\.org|go\.uber\.org)/[A-Za-z0-9_.+/-]+", text):
            out.add(token.lower())
        return out
    if lower_name == "pom.xml":
        for m in re.finditer(r"<dependency>.*?<groupId>(.*?)</groupId>.*?<artifactId>(.*?)</artifactId>.*?</dependency>", text, re.S | re.I):
            out.add(f"{m.group(1).strip().lower()}:{m.group(2).strip().lower()}")
        return out
    if lower_name.endswith((".gradle", ".gradle.kts")):
        for m in re.findall(r"['\"]([A-Za-z0-9_.-]+):([A-Za-z0-9_.-]+):[^'\"]+['\"]", text):
            out.add(f"{m[0].lower()}:{m[1].lower()}")
        return out
    if lower_name in {"gemfile", "gemfile.lock"}:
        for m in re.findall(r"\bgem\s+['\"]([^'\"]+)", text):
            out.add(m.lower())
        return out or _generic_tokens(text)
    if lower_name == "pubspec.yaml":
        return _generic_tokens(text)
    if lower_name == "mix.exs":
        for m in re.findall(r"\{\s*:\s*([a-zA-Z0-9_]+)\s*,", text):
            out.add(m.lower())
        return out
    if lower_name in {"dockerfile", "docker-compose.yml", "docker-compose.yaml", "compose.yml", "compose.yaml"}:
        out.add("docker")
        return out
    return _generic_tokens(text)


STACK_ALIASES = {
    "playwright": ("playwright", "microsoft/playwright"),
    "selenium": ("selenium",),
    "puppeteer": ("puppeteer",),
    "fastapi": ("fastapi",),
    "django": ("django",),
    "flask": ("flask",),
    "react": ("react",),
    "nextjs": ("next", "nextjs", "next.js"),
    "nodejs": ("node", "nodejs", "node.js"),
    "express": ("express",),
    "fiber": ("gofiber/fiber", "fiber"),
    "gin": ("gin-gonic/gin", "gin"),
    "cobra": ("spf13/cobra", "cobra"),
    "spring boot": ("spring-boot", "spring boot"),
    "spring": ("springframework", "spring framework"),
    "tokio": ("tokio",),
    "cloudflare workers": ("cloudflare workers", "workers"),
    "docker": ("docker",),
    "kubernetes": ("kubernetes", "k8s"),
    "graphql": ("graphql",),
}

MECH_ALIASES = {
    "network interception": ("network interception", "intercept network", "network response", "page.on response", "page.on(\"response", "network.enable", "cdpsession", "route("),
    "media url extraction": ("m3u8", "hls", "media url", "stream url", "extract media"),
    "offline mode": ("offline mode", "works offline", "offline-first"),
    "shell completion": ("shell completion", "completion script"),
    "session resumption": ("session resumption", "resume session", "reconnect session"),
    "openapi": ("openapi", "swagger"),
    "automatic docs": ("automatic docs", "auto-generated docs", "swagger ui", "redoc"),
    "source analysis": ("source analysis", "analyze source", "parse source", "ast"),
}


def _all_deps(candidate: dict) -> tuple[set[str], list[str]]:
    deps: set[str] = set()
    sources: list[str] = []
    for name, text in (candidate.get("manifests") or {}).items():
        if isinstance(text, str):
            parsed = parse_manifest(name, text)
            if parsed:
                deps.update(parsed)
                sources.append(name)
    return deps, sources


def _identity_text(candidate: dict) -> str:
    return " ".join([
        str(candidate.get("full_name", "")), str(candidate.get("name", "")), str(candidate.get("description", "")),
        " ".join(str(x) for x in candidate.get("topics", []) or []),
    ]).lower()


def _body_text(candidate: dict) -> str:
    snippets = " ".join(str(x) for x in candidate.get("source_snippets", []) or [])
    return (_identity_text(candidate) + " " + str(candidate.get("readme", "")) + " " + snippets).lower()


def _contains_any(items: Iterable[str], aliases: Iterable[str]) -> bool:
    joined = "\n".join(str(x).lower() for x in items)
    return any(a.lower() in joined for a in aliases)


def evaluate_candidate(intent: SearchIntent, candidate: dict) -> dict[str, Evidence]:
    out: dict[str, Evidence] = {}
    deps, dep_sources = _all_deps(candidate)
    identity = _identity_text(candidate)
    body = _body_text(candidate)

    if intent.language:
        languages = {str(k).lower() for k in (candidate.get("languages") or {}).keys()}
        primary = str(candidate.get("language") or "").lower()
        target = intent.language.lower()
        if target in languages or primary == target:
            out[f"language:{intent.language}"] = Evidence(EvidenceState.PASS, f"GitHub language evidence includes {intent.language}", ("languages",))
        elif languages or primary:
            out[f"language:{intent.language}"] = Evidence(EvidenceState.FAIL, f"Observed languages do not include {intent.language}", ("languages",))
        else:
            out[f"language:{intent.language}"] = Evidence(EvidenceState.UNKNOWN, "Language evidence unavailable")

    for stack in intent.stacks:
        aliases = STACK_ALIASES.get(stack, (stack,))
        in_deps = _contains_any(deps, aliases)
        identity_hit = any(a.lower() in identity for a in aliases)
        body_hit = any(a.lower() in body for a in aliases)
        key = f"stack:{stack}"
        if in_deps:
            out[key] = Evidence(EvidenceState.PASS, f"Dependency evidence supports {stack}", tuple(dep_sources))
        elif identity_hit:
            out[key] = Evidence(EvidenceState.PASS, f"Repository identity/topics support {stack}", ("metadata",))
        elif candidate.get("manifest_scan_complete") and deps:
            out[key] = Evidence(EvidenceState.FAIL, f"Complete declared manifest scan did not find {stack}", tuple(dep_sources))
        elif body_hit:
            out[key] = Evidence(EvidenceState.UNKNOWN, f"README/source mentions {stack} but dependency/identity proof is missing", ("README/source",))
        else:
            out[key] = Evidence(EvidenceState.UNKNOWN, f"No sufficient evidence for {stack}")

    for avoid in intent.avoid:
        aliases = STACK_ALIASES.get(avoid, (avoid,))
        key = f"avoid:{avoid}"
        if _contains_any(deps, aliases) or any(a.lower() in body for a in aliases):
            out[key] = Evidence(EvidenceState.FAIL, f"Avoided technology {avoid} is present", tuple(dep_sources or ["README/source"]))
        elif candidate.get("manifest_scan_complete") and deps:
            out[key] = Evidence(EvidenceState.PASS, f"Declared manifests do not contain {avoid}", tuple(dep_sources))
        else:
            out[key] = Evidence(EvidenceState.UNKNOWN, f"Absence of {avoid} is not proven")

    for mech in intent.must_have:
        aliases = MECH_ALIASES.get(mech, (mech,))
        key = f"must:{mech}"
        if any(a.lower() in body for a in aliases):
            out[key] = Evidence(EvidenceState.PASS, f"Repository evidence supports {mech}", ("metadata/README/source",))
        else:
            out[key] = Evidence(EvidenceState.UNKNOWN, f"No direct proof for {mech}")
    return out
