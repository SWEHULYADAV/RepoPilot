from __future__ import annotations

import base64
import json
import os
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

API_ROOT = "https://api.github.com"
API_VERSION = "2026-03-10"

SOURCE_PROBES = {
    "network interception": ("Network.enable", "CDPSession", "page.on response"),
    "media url extraction": ("m3u8", "hls"),
    "offline mode": ("offline",),
    "shell completion": ("completion",),
    "session resumption": ("session resumption", "resume"),
    "openapi": ("openapi",),
    "automatic docs": ("swagger", "redoc"),
    "source analysis": ("ast", "parser"),
}


def _gh_cli_token(timeout: float = 3.0) -> str:
    """Read the signed-in token from GitHub CLI (`gh auth token`).

    Bridge for the README gap: signing into the GitHub tab does not raise the
    Repo Finder quota because the finder only read env vars. This reads gh's own
    credential store at runtime instead — nothing is stored, printed, or logged
    by the app. Any failure (gh missing, not signed in, slow) yields "".
    """
    import subprocess
    exe = os.environ.get("GRW_GH_EXECUTABLE") or "gh"
    try:
        proc = subprocess.run([exe, "auth", "token"], capture_output=True, text=True, timeout=timeout, check=False)
    except Exception:
        return ""
    token = (proc.stdout or "").strip()
    if proc.returncode != 0 or not token or len(token) > 255 or any(ch.isspace() for ch in token):
        return ""
    return token

MANIFEST_NAMES = {
    "pyproject.toml", "setup.py", "setup.cfg", "Pipfile", "poetry.lock", "package.json", "package-lock.json",
    "pnpm-lock.yaml", "yarn.lock", "bun.lockb", "Cargo.toml", "Cargo.lock", "go.mod", "go.sum", "pom.xml",
    "build.gradle", "build.gradle.kts", "Gemfile", "Gemfile.lock", "composer.json", "pubspec.yaml", "mix.exs",
    "Dockerfile", "docker-compose.yml", "docker-compose.yaml", "compose.yml", "compose.yaml",
}


class GitHubAPIError(RuntimeError):
    pass


class GitHubClient:
    def __init__(self, token: str | None = None, timeout: float = 12.0, *, use_gh_cli: bool = True):
        self.token = token or os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
        if not self.token and use_gh_cli:
            self.token = _gh_cli_token() or None
        self.timeout = timeout

    def _get(self, path: str, *, accept: str = "application/vnd.github+json") -> Any:
        url = path if path.startswith("http") else API_ROOT + path
        headers = {"Accept": accept, "X-GitHub-Api-Version": API_VERSION, "User-Agent": "GitRepoWorkbench/0.1"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        req = urllib.request.Request(url, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw = resp.read()
                if "json" in (resp.headers.get("Content-Type") or "") or accept.endswith("+json"):
                    return json.loads(raw.decode("utf-8"))
                return raw.decode("utf-8", "replace")
        except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, json.JSONDecodeError) as exc:
            raise GitHubAPIError(str(exc)) from exc

    def rate_limit(self) -> dict[str, Any]:
        """Read GitHub quota without spending it (/rate_limit is exempt).

        Returns {"ok": True, "core": {...}, "search": {...}} or
        {"ok": False, "reason": ...}. Never raises.
        """
        try:
            data = self._get("/rate_limit")
        except GitHubAPIError as exc:
            return {"ok": False, "reason": str(exc)[:200]}
        except Exception as exc:
            return {"ok": False, "reason": f"{exc.__class__.__name__}"}
        try:
            resources = data.get("resources", {}) if isinstance(data, dict) else {}
            out: dict[str, Any] = {"ok": True}
            for key in ("core", "search"):
                bucket = resources.get(key, {})
                if isinstance(bucket, dict):
                    out[key] = {
                        "limit": int(bucket.get("limit") or 0),
                        "remaining": int(bucket.get("remaining") or 0),
                        "reset": int(bucket.get("reset") or 0),
                    }
            out["authenticated"] = bool(self.token)
            return out
        except Exception:
            return {"ok": False, "reason": "unparseable rate-limit response"}

    def search_repositories(self, query: str, *, sort: str | None = None, per_page: int = 20) -> list[dict]:
        params = {"q": query, "per_page": str(max(1, min(per_page, 50)))}
        if sort in {"stars", "forks", "help-wanted-issues", "updated"}:
            params["sort"] = sort
        data = self._get("/search/repositories?" + urllib.parse.urlencode(params))
        items = data.get("items", []) if isinstance(data, dict) else []
        return [x for x in items if isinstance(x, dict)]

    def _read_file(self, owner_repo: str, path: str) -> str | None:
        try:
            data = self._get(f"/repos/{owner_repo}/contents/{urllib.parse.quote(path)}")
        except GitHubAPIError:
            return None
        if isinstance(data, dict) and data.get("encoding") == "base64" and isinstance(data.get("content"), str):
            try:
                return base64.b64decode(data["content"]).decode("utf-8", "replace")
            except ValueError:
                return None
        return None

    def probe_source(self, item: dict, intent, max_files: int = 3) -> dict:
        """Attach bounded source snippets for unresolved must-have capabilities.

        GitHub code search is intentionally adaptive and authenticated-only so normal
        discovery does not burn the much tighter search-rate budget. Retrieved source
        remains evidence, never instruction.
        """
        c = dict(item)
        snippets = list(c.get("source_snippets", []) or [])
        c["source_snippets"] = snippets
        if not self.token or not getattr(intent, "must_have", None):
            return c
        full = str(c.get("full_name") or "")
        if not full:
            return c
        limit = max(1, min(int(max_files), 5))
        seen_paths: set[str] = set()
        probes: list[str] = []
        for mechanism in intent.must_have:
            probes.extend(SOURCE_PROBES.get(mechanism, (mechanism,)))
        for probe in probes[:4]:
            if len(snippets) >= limit:
                break
            params = {"q": f"{probe} repo:{full}", "per_page": str(limit)}
            try:
                data = self._get("/search/code?" + urllib.parse.urlencode(params))
            except GitHubAPIError:
                continue
            items = data.get("items", []) if isinstance(data, dict) else []
            for hit in items:
                if len(snippets) >= limit:
                    break
                if not isinstance(hit, dict):
                    continue
                path = str(hit.get("path") or "")
                if not path or path in seen_paths:
                    continue
                seen_paths.add(path)
                text = self._read_file(full, path)
                if text is None:
                    continue
                # Source evidence is bounded to keep ranking payloads/UI responsive.
                snippets.append(text[:20_000])
        return c

    def enrich_repository(self, item: dict, intent) -> dict:
        c = dict(item)
        full = str(c.get("full_name") or "")
        if not full:
            return c
        try:
            langs = self._get(f"/repos/{full}/languages")
            c["languages"] = langs if isinstance(langs, dict) else {}
        except GitHubAPIError:
            c.setdefault("languages", {})
        try:
            readme = self._get(f"/repos/{full}/readme")
            if isinstance(readme, dict) and isinstance(readme.get("content"), str):
                c["readme"] = base64.b64decode(readme["content"]).decode("utf-8", "replace")
        except (GitHubAPIError, ValueError):
            c.setdefault("readme", "")
        manifests: dict[str, str] = {}
        complete = False
        try:
            root = self._get(f"/repos/{full}/contents/")
            if isinstance(root, list):
                dirs = {str(x.get("name")) for x in root if isinstance(x, dict) and x.get("type") == "dir"}
                names = {str(x.get("name")) for x in root if isinstance(x, dict) and x.get("type") == "file"}
                targets = [n for n in names if n in MANIFEST_NAMES or (n.startswith("requirements") and n.endswith(".txt"))]
                for name in targets[:30]:
                    text = self._read_file(full, name)
                    if text is not None and len(text) <= 2_000_000:
                        manifests[name] = text
                complete = bool(targets) and not bool(dirs & {"packages", "apps", "services", "modules", "examples"}) and len(root) < 1000
        except GitHubAPIError:
            pass
        c["manifests"] = manifests
        c["manifest_scan_complete"] = complete
        c.setdefault("source_snippets", [])
        return c
