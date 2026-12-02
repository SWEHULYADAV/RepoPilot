"""Live end-to-end smoke test against a real booted server. Exits 1 on any failure."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

BASE = "http://127.0.0.1:8961"
PASSED: list[str] = []
FAILED: list[str] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    (PASSED if condition else FAILED).append(f"{name}{' — ' + detail if detail and not condition else ''}")
    print(("PASS  " if condition else "FAIL  ") + name + (f"  [{detail}]" if detail and not condition else ""))


def req(path: str, *, method: str = "GET", body: dict | None = None, headers: dict | None = None, raw_body: bytes | None = None, host: str | None = None):
    h = dict(headers or {})
    if host:
        h["Host"] = host
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        h.setdefault("Content-Type", "application/json")
    if raw_body is not None:
        data = raw_body
        h.setdefault("Content-Type", "text/plain")
    r = urllib.request.Request(BASE + path, data=data, headers=h, method=method)
    timeout = 90 if path == "/api/search" else 15
    try:
        resp = urllib.request.urlopen(r, timeout=timeout)
        return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()
    except TimeoutError:
        return 599, b"{}"


print("== Boot & static UI ==")
for _ in range(50):
    try:
        status, _b = req("/api/health")
        if status == 200:
            break
    except Exception:
        time.sleep(0.3)
status, body = req("/api/health")
check("health 200 with version", status == 200 and json.loads(body)["version"] == "0.2.0")
status, body = req("/")
check("GET / serves index.html", status == 200 and b"<!doctype html>" in body.lower() and len(body) > 10000)
status, body = req("/app.js")
check("GET /app.js serves JS", status == 200 and len(body) > 10000)
status, body = req("/styles.css")
check("GET /styles.css serves CSS", status == 200 and len(body) > 1000)
status, body = req("/../../etc/passwd")
check("path traversal blocked", status == 404)
status, body = req("/nope.js")
check("unknown static 404", status == 404)

print("== Host defense ==")
status, body = req("/api/health", host="evil.example")
check("hostile Host rejected 403", status == 403)

print("== CSRF gates ==")
status, body = req("/api/search/quota", method="POST", raw_body=b"{}", headers={"Origin": f"{BASE}"})
check("text/plain POST -> 415", status == 415, f"got {status}")
status, body = req("/api/search/quota", method="POST", body={}, headers={"Origin": "http://evil.example"})
check("foreign Origin POST -> 403", status == 403, f"got {status}")
status, body = req("/api/search/quota", method="POST", body={})
check("JSON POST no Origin -> 200", status == 200 and json.loads(body).get("ok") is True)
status, body = req("/api/search/quota", method="POST", body={}, headers={"Origin": BASE})
check("JSON POST matching Origin -> 200", status == 200)

print("== Strict validation ==")
status, body = req("/api/search", method="POST", body={"task": ""})
check("empty task -> 400", status == 400)
status, body = req("/api/search", method="POST", body={"task": "x", "limit": 999})
check("limit out of range -> 400", status == 400)
status, body = req("/api/search", method="POST", body={"task": "x", "unknown_field": 1})
check("unknown field -> 400", status == 400)
status, body = req("/api/git/action", method="POST", body={"path": "C:/nonexistent-xyz", "operation": "__class__"})
check("bad git op -> 400", status in (400, 404))
status, body = req("/api/github/action", method="POST", body={"operation": "repo_delete", "args": {"repo": "a/b", "confirmation": "wrong"}})
check("wrong delete confirmation -> 400", status == 400)

print("== Live Git workflow ==")
tmp = tempfile.mkdtemp(prefix="grw_smoke_")
repo = Path(tmp) / "proj"
repo.mkdir()
subprocess.run(["git", "init", "-b", "main"], cwd=repo, capture_output=True, check=True)
subprocess.run(["git", "config", "user.name", "Smoke"], cwd=repo, capture_output=True, check=True)
subprocess.run(["git", "config", "user.email", "smoke@example.invalid"], cwd=repo, capture_output=True, check=True)
(repo / "hello.txt").write_text("smoke hello\n", encoding="utf-8")

status, body = req("/api/projects/add", method="POST", body={"path": str(repo)})
check("project add", status == 200)
status, body = req("/api/git/action", method="POST", body={"path": str(repo), "operation": "status", "args": {}})
body_json = json.loads(body) if status == 200 else {}
files_text = json.dumps(body_json.get("files", []))
check("git status shows untracked hello.txt", status == 200 and body_json.get("branch") == "main" and "hello.txt" in files_text, files_text[:120] or str(status))
status, body = req("/api/git/action", method="POST", body={"path": str(repo), "operation": "stage", "args": {"paths": ["hello.txt"]}})
check("git stage", status == 200)
status, body = req("/api/git/action", method="POST", body={"path": str(repo), "operation": "commit", "args": {"message": "smoke commit"}})
commit_sha = json.loads(body)["result"] if status == 200 else ""
check("git commit returns sha", status == 200 and len(commit_sha) == 40)
status, body = req("/api/git/action", method="POST", body={"path": str(repo), "operation": "branch_create", "args": {"name": "feature/smoke"}})
check("branch create", status == 200)
status, body = req("/api/git/action", method="POST", body={"path": str(repo), "operation": "switch", "args": {"name": "feature/smoke"}})
check("switch to feature/smoke", status == 200)
status, body = req("/api/git/action", method="POST", body={"path": str(repo), "operation": "branches", "args": {}})
branches_text = json.dumps(json.loads(body)) if status == 200 else ""
check("branches lists feature/smoke", "feature/smoke" in branches_text, branches_text[:120])
status, body = req("/api/git/action", method="POST", body={"path": str(repo), "operation": "log", "args": {"limit": 5}})
check("git log", status == 200)

bare = Path(tmp) / "remote.git"
subprocess.run(["git", "init", "--bare", "-b", "main", str(bare)], capture_output=True, check=True)
status, body = req("/api/git/quick-push", method="POST", body={
    "path": str(repo), "remote_url": str(bare), "name": "Smoke", "email": "smoke@example.invalid",
    "branch_mode": "current", "commit_message": "smoke push",
})
check("quick-push to bare remote", status == 200 and json.loads(body).get("pushed") is True, body[:150] if status != 200 else "")
ref = subprocess.run(["git", "show-ref"], cwd=bare, capture_output=True, text=True).stdout
check("remote actually received commit", "refs/heads/" in ref)

print("== Repo Finder (live GitHub, unauthenticated budget) ==")
status, body = req("/api/search", method="POST", body={"task": "Python Playwright browser automation intercept network responses", "limit": 3})
data = json.loads(body) if status == 200 else {}
results = data.get("results", [])
check("search 200 with ranked results", status == 200 and len(results) >= 1 and all("score" in r and "evidence" in r for r in results), f"status={status}")
if results:
    top = results[0]
    print(f"      top: {top['full_name']} score={top['score']} evidence_keys={len(top['evidence'])}")
# The quota call right after a deep search can hit a slow GitHub; one retry
# keeps the smoke run from failing on network jitter rather than on a bug.
quota: dict = {}
for attempt in range(2):
    status, body = req("/api/search/quota", method="POST", body={})
    try:
        quota = json.loads(body)
    except ValueError:
        quota = {}
    if status == 200 and quota.get("ok") is True:
        break
    time.sleep(2)
check("quota endpoint live", status == 200 and quota.get("ok") is True and "core" in quota)
print(f"      quota: core {quota.get('core', {}).get('remaining')}/{quota.get('core', {}).get('limit')} authenticated={quota.get('authenticated')}")

print("== Logging & redaction ==")
log_file = Path(".grw/logs/grw.log")
check("log file exists", log_file.is_file())
if log_file.is_file():
    content = log_file.read_text(encoding="utf-8", errors="replace")
    check("log captured the 403/415 events", "403" in content or "415" in content)
    check("log contains no token-shaped strings", "ghp_" not in content and "github_pat_" not in content)

print("== Version consistency ==")
index_text = req("/")[1].decode("utf-8")
check("UI shows 0.2", "GitRepoWorkbench" in index_text and "0.2" in index_text)

print()
print(f"RESULT: {len(PASSED)} passed, {len(FAILED)} failed")
if FAILED:
    print("FAILED:")
    for f in FAILED:
        print("  -", f)
sys.exit(1 if FAILED else 0)
