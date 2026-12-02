from backend.search.intent import interpret_task
from backend.search.evidence import EvidenceState, parse_manifest, evaluate_candidate
from backend.search.scoring import rrf_fuse, rank_candidates
from backend.search.pipeline import SearchEngine


def repo(name, description, language="Python", stars=0, topics=None, readme="", manifests=None, archived=False):
    return {
        "full_name": name,
        "name": name.split("/")[-1],
        "html_url": f"https://github.com/{name}",
        "description": description,
        "language": language,
        "languages": {language: 1000} if language else {},
        "stargazers_count": stars,
        "fork": False,
        "archived": archived,
        "topics": topics or [],
        "updated_at": "2026-08-30T00:00:00Z",
        "license": {"spdx_id": "MIT"},
        "readme": readme,
        "manifests": manifests or {},
        "manifest_scan_complete": bool(manifests),
        "source_snippets": [],
    }


def test_rrf_caps_duplicate_lane_influence():
    lanes = [
        [repo("a/exact", "x"), repo("b/popular", "y")],
        [repo("a/exact", "x"), repo("b/popular", "y")],
        [repo("b/popular", "y"), repo("a/exact", "x")],
    ]
    fused = rrf_fuse(lanes)
    assert fused["a/exact"] > 0
    assert fused["b/popular"] > 0
    assert fused["a/exact"] / fused["b/popular"] < 2


def test_manifest_parsers_cover_cold_review_files():
    cases = {
        "pyproject.toml": '[project]\ndependencies=["playwright>=1", "fastapi"]',
        "requirements.txt": "playwright==1.2\nfastapi\n",
        "setup.py": 'install_requires=["playwright", "requests"]',
        "setup.cfg": "install_requires =\n    playwright\n    requests\n",
        "Pipfile": 'playwright = "*"\n',
        "package.json": '{"dependencies":{"playwright":"1","react":"19"}}',
        "package-lock.json": '{"packages":{"node_modules/playwright":{"version":"1"}}}',
        "pnpm-lock.yaml": "playwright:\n  version: 1.0.0\n",
        "yarn.lock": 'playwright@^1.0.0:\n  version "1.0.0"\n',
        "Cargo.toml": '[dependencies]\ntokio="1"\n',
        "Cargo.lock": 'name = "tokio"\nversion = "1"\n',
        "go.mod": 'module x\nrequire github.com/gin-gonic/gin v1.0.0\n',
        "go.sum": 'github.com/gin-gonic/gin v1.0.0 h1:abc\n',
        "pom.xml": '<project><dependencies><dependency><groupId>org.springframework.boot</groupId><artifactId>spring-boot-starter-web</artifactId></dependency></dependencies></project>',
        "build.gradle": "implementation 'org.springframework.boot:spring-boot-starter-web:3.0'",
        "docker-compose.yml": "services:\n  api:\n    image: python:3.13\n",
    }
    parsed = {name: parse_manifest(name, text) for name, text in cases.items()}
    assert "playwright" in parsed["setup.py"]
    assert "playwright" in parsed["setup.cfg"]
    assert "playwright" in parsed["Pipfile"]
    assert "playwright" in parsed["package-lock.json"]
    assert "playwright" in parsed["pnpm-lock.yaml"]
    assert "tokio" in parsed["Cargo.lock"]
    assert any("gin" in x for x in parsed["go.sum"])
    assert any("spring-boot" in x for x in parsed["pom.xml"])
    assert "docker" in parsed["docker-compose.yml"]


def test_stack_is_proven_by_manifest_dependency():
    intent = interpret_task("Python API using Playwright")
    c = repo("x/thing", "browser automation", manifests={"requirements.txt": "playwright\n"})
    ev = evaluate_candidate(intent, c)
    assert ev["language:Python"].state is EvidenceState.PASS
    assert ev["stack:playwright"].state is EvidenceState.PASS


def test_framework_repo_can_prove_itself_without_self_dependency():
    intent = interpret_task("Python API using FastAPI")
    c = repo("fastapi/fastapi", "FastAPI framework, high performance", topics=["fastapi", "python"], manifests={"pyproject.toml": "[project]\nname='fastapi'\n"})
    ev = evaluate_candidate(intent, c)
    assert ev["stack:fastapi"].state is EvidenceState.PASS


def test_missing_stack_evidence_is_unknown_not_fail_when_scan_incomplete():
    intent = interpret_task("Python API using Playwright")
    c = repo("x/ambiguous", "browser automation", manifests={})
    c["manifest_scan_complete"] = False
    ev = evaluate_candidate(intent, c)
    assert ev["stack:playwright"].state is EvidenceState.UNKNOWN


def test_avoid_presence_fails_constraint():
    intent = interpret_task("Python browser automation avoid Selenium; use Playwright")
    c = repo("x/bad", "uses playwright and selenium", readme="Powered by Playwright and Selenium", manifests={"requirements.txt":"playwright\nselenium\n"})
    ev = evaluate_candidate(intent, c)
    assert ev["avoid:selenium"].state is EvidenceState.FAIL


def test_relevance_beats_popularity_and_wrong_stack_is_excluded():
    intent = interpret_task("Python Playwright browser automation that intercepts network responses")
    exact = repo("small/exact", "Playwright network response interception browser automation", stars=50, readme="Playwright page.on response network interception", manifests={"requirements.txt":"playwright\n"})
    popular = repo("huge/generic", "generic Python automation", stars=100000, manifests={"requirements.txt":"selenium\n"})
    scored = rank_candidates(intent, [exact, popular], {"small/exact":0.05,"huge/generic":0.09})
    assert scored[0]["full_name"] == "small/exact"
    assert all(x["full_name"] != "huge/generic" for x in scored)


class FakeClient:
    def __init__(self, lanes, evidence):
        self.lanes = lanes
        self.evidence = evidence
    def search_repositories(self, query, *, sort=None, per_page=20):
        return self.lanes.pop(0) if self.lanes else []
    def enrich_repository(self, item, intent):
        merged = dict(item)
        merged.update(self.evidence.get(item["full_name"], {}))
        return merged


def test_search_engine_uses_same_production_ranking_pipeline():
    exact = repo("small/exact", "Playwright network response interception", stars=12)
    generic = repo("big/generic", "automation library", stars=50000)
    client = FakeClient(
        [[exact, generic], [generic, exact], [exact]],
        {
            "small/exact":{"readme":"Playwright network response interception", "manifests":{"requirements.txt":"playwright\n"}, "manifest_scan_complete":True},
            "big/generic":{"readme":"generic", "manifests":{"requirements.txt":"selenium\n"}, "manifest_scan_complete":True},
        },
    )
    engine = SearchEngine(client=client)
    out = engine.search("Python Playwright browser automation that intercepts network responses", limit=5)
    assert out["results"][0]["full_name"] == "small/exact"
    assert out["intent"]["language"] == "Python"
    assert out["queries"]

class StubVerifier:
    """Fakes BrowserCodeVerifier: always enabled, replies based on the prompt's own wording."""

    def __init__(self, *, enhance_reply=None, pick_reply=None, raise_on_pick=False, fail_error=None):
        self.enhance_reply = enhance_reply
        self.pick_reply = pick_reply
        self.raise_on_pick = raise_on_pick
        self.fail_error = fail_error
        self.prompts = []

    def status(self, *, configured_model=None, bcode_available=None):
        return {"enabled": True, "reason": "verified-zero-cost", "model": "free/model"}

    def run(self, prompt, *, configured_model, timeout=45.0):
        self.prompts.append(prompt)
        if self.fail_error is not None:
            return {"ok": False, "error": self.fail_error}
        if "Candidate repositories" in prompt:
            if self.raise_on_pick:
                raise RuntimeError("bcode timed out")
            return {"ok": True, "result": {"text": self.pick_reply}} if self.pick_reply else {"ok": False}
        return {"ok": True, "result": {"text": self.enhance_reply}} if self.enhance_reply else {"ok": False}


def test_ai_enhancement_adds_lexical_terms_but_never_touches_hard_gates():
    exact = repo("small/exact", "Playwright network response interception", stars=12)
    client = FakeClient(lanes=[[exact]] * 8, evidence={"small/exact": {}})
    verifier = StubVerifier(enhance_reply="A Python tool using Playwright to intercept HLS media manifests.")
    out = SearchEngine(client=client, browsercode=verifier).search("intercept stuff", limit=5)
    assert out["ai"]["enabled"] is True
    assert out["ai"]["prompt_enhanced"] is True
    assert "manifests" in out["intent"]["terms"] or "hls" in out["intent"]["terms"]
    # The task text itself is untouched by the enhancer for hard-gate purposes: no language was
    # named in the *original* text ("intercept stuff"), so language stays ungated (None), not
    # silently promoted to "Python" just because the AI happened to say it.
    assert out["intent"]["language"] is None


def test_ai_pick_is_accepted_when_it_names_a_real_candidate():
    exact = repo("small/exact", "Playwright network response interception", stars=12)
    generic = repo("big/generic", "automation library", stars=50000)
    client = FakeClient(lanes=[[exact, generic]], evidence={"small/exact": {}, "big/generic": {}})
    verifier = StubVerifier(pick_reply="small/exact\nBest evidence match for network interception.")
    out = SearchEngine(client=client, browsercode=verifier).search("Python Playwright network interception", limit=5)
    assert out["ai"]["pick"] == {"full_name": "small/exact", "reason": "Best evidence match for network interception."}


def test_ai_pick_hallucinating_an_unknown_repo_is_discarded():
    exact = repo("small/exact", "Playwright network response interception", stars=12)
    client = FakeClient(lanes=[[exact]], evidence={"small/exact": {}})
    verifier = StubVerifier(pick_reply="totally/madeup-repo\nSounds great.")
    out = SearchEngine(client=client, browsercode=verifier).search("Python Playwright network interception", limit=5)
    assert out["ai"]["pick"] is None


def test_ai_failure_degrades_to_pure_deterministic_search():
    exact = repo("small/exact", "Playwright network response interception", stars=12)
    client = FakeClient(lanes=[[exact]], evidence={"small/exact": {}})
    verifier = StubVerifier(raise_on_pick=True)
    out = SearchEngine(client=client, browsercode=verifier).search("Python Playwright network interception", limit=5)
    assert out["results"][0]["full_name"] == "small/exact"
    assert out["ai"]["pick"] is None


def test_enhancement_notes_flag_vague_tasks_without_rewriting_them():
    client = FakeClient(lanes=[[]], evidence={})
    out = SearchEngine(client=client).search("tool", limit=5)
    assert any("very short" in n for n in out["enhancement_notes"])
    assert any("No language or stack" in n for n in out["enhancement_notes"])


def test_enhancement_notes_are_empty_for_a_well_formed_task():
    exact = repo("small/exact", "Playwright network response interception", stars=12)
    client = FakeClient(lanes=[[exact]], evidence={"small/exact": {}})
    out = SearchEngine(client=client).search("Python Playwright tool that intercepts network responses", limit=5)
    assert out["enhancement_notes"] == []


class SourceProbeClient(FakeClient):
    def __init__(self, lanes, evidence):
        super().__init__(lanes, evidence)
        self.probed = []

    def probe_source(self, item, intent, max_files=3):
        self.probed.append(item["full_name"])
        merged = dict(item)
        merged["source_snippets"] = ['page.on("response", handler)']
        return merged


def test_search_engine_adaptively_probes_unknown_must_have_source_evidence():
    candidate = repo("small/exact", "Playwright browser automation", stars=12)
    client = SourceProbeClient(
        [[candidate], [candidate], [candidate]],
        {
            "small/exact": {
                "readme": "Playwright browser automation",
                "manifests": {"requirements.txt": "playwright\n"},
                "manifest_scan_complete": True,
            }
        },
    )
    out = SearchEngine(client=client).search(
        "Python Playwright browser automation that intercepts network responses",
        limit=5,
    )
    assert client.probed == ["small/exact"]
    assert out["coverage"]["source_probed"] == 1
    assert out["results"][0]["evidence"]["must:network interception"]["state"] == "PASS"


def test_github_client_source_probe_fetches_bounded_matching_files_without_mutating_input():
    from backend.search.github import GitHubClient

    class StubGitHubClient(GitHubClient):
        def __init__(self):
            super().__init__(token="test-token")
            self.queries = []

        def _get(self, path, *, accept="application/vnd.github+json"):
            self.queries.append(path)
            if path.startswith("/search/code?"):
                return {"items": [
                    {"path": "src/browser.py"},
                    {"path": "src/other.py"},
                    {"path": "src/ignored.py"},
                ]}
            raise AssertionError(path)

        def _read_file(self, owner_repo, path):
            return {
                "src/browser.py": 'page.on("response", handler)',
                "src/other.py": "Network.enable",
                "src/ignored.py": "third",
            }[path]

    original = repo("x/project", "Playwright browser automation")
    client = StubGitHubClient()
    intent = interpret_task("Python Playwright browser automation that intercepts network responses")
    probed = client.probe_source(original, intent, max_files=2)

    assert original["source_snippets"] == []
    assert probed["source_snippets"] == ['page.on("response", handler)', "Network.enable"]
    assert len(probed["source_snippets"]) == 2
    assert any(path.startswith("/search/code?") for path in client.queries)


class LangGatedClient:
    """First-round (language-qualified) lanes return only a stack-failing repo;
    broadened lanes return the real match. Proves the deep refine round."""

    def __init__(self, bad, good):
        self.bad = bad
        self.good = good
        self.seen_queries = []

    def search_repositories(self, query, *, sort=None, per_page=20):
        self.seen_queries.append(query)
        if "language:" in query:
            return [dict(self.bad)]
        return [dict(self.good)]

    def enrich_repository(self, item, intent):
        merged = dict(item)
        merged.setdefault("readme", "Playwright network response interception")
        merged.setdefault("manifests", {"requirements.txt": "playwright\n"} if item["full_name"].endswith("exact") else {"requirements.txt": "selenium\n"})
        merged.setdefault("manifest_scan_complete", True)
        return merged


def test_shallow_does_not_refine_when_first_pass_ranks_nothing():
    bad = repo("big/generic", "generic automation", manifests={"requirements.txt": "selenium\n"})
    good = repo("small/exact", "Playwright network response interception", manifests={"requirements.txt": "playwright\n"})
    out = SearchEngine(client=LangGatedClient(bad, good), browsercode=StubVerifier()).search(
        "Python Playwright browser automation that intercepts network responses", limit=5)
    assert out["depth"] == "shallow"
    assert out["refined"] is False
    assert out["results"] == []


def test_deep_refines_once_and_recovers_match_without_relaxing_gates():
    bad = repo("big/generic", "generic automation", manifests={"requirements.txt": "selenium\n"})
    good = repo("small/exact", "Playwright network response interception", manifests={"requirements.txt": "playwright\n"})
    client = LangGatedClient(bad, good)
    out = SearchEngine(client=client, browsercode=StubVerifier()).search(
        "Python Playwright browser automation that intercepts network responses", limit=5, depth="deep")
    assert out["depth"] == "deep"
    assert out["refined"] is True
    assert out["refine_reason"]
    assert out["results"] and out["results"][0]["full_name"] == "small/exact"
    assert any("language:" not in q for q in out["queries"][8:])
    # The recovered winner still passes the hard gates (no relaxation).
    assert out["results"][0]["evidence"]["language:Python"]["state"] == "PASS"


class RecordingVerifier(StubVerifier):
    def __init__(self, **kw):
        super().__init__(**kw)
        self.models_seen = []

    def run(self, prompt, *, configured_model, timeout=45.0):
        self.models_seen.append(configured_model)
        return super().run(prompt, configured_model=configured_model, timeout=timeout)


def test_per_request_models_override_is_used_for_prompts():
    exact = repo("small/exact", "Playwright network response interception", stars=12)
    client = FakeClient(lanes=[[exact]] * 10, evidence={"small/exact": {}})
    verifier = RecordingVerifier(pick_reply="small/exact\nBest match.")
    out = SearchEngine(client=client, browsercode=verifier).search(
        "Python Playwright network interception", limit=5, models=["m-req-a", "m-req-b"])
    assert out["ai"]["models"] == ["m-req-a", "m-req-b"]
    assert verifier.models_seen and all(m in ("m-req-a", "m-req-b") for m in verifier.models_seen)


def test_enhance_rewrites_task_and_reports_assumptions():
    client = FakeClient(lanes=[[]], evidence={})
    verifier = StubVerifier(enhance_reply="A Python tool using Playwright to intercept HLS media manifests.")
    out = SearchEngine(client=client, browsercode=verifier).enhance("intercept stuff", models=["m-a"])
    assert out["enhanced"] == "A Python tool using Playwright to intercept HLS media manifests."
    assert any("hls" in a or "manifests" in a for a in out["assumptions"])
    assert any("short" in q for q in out["questions"])
    assert out["ai"]["enabled"] is True


def test_enhance_degrades_to_questions_only_when_ai_fails():
    client = FakeClient(lanes=[[]], evidence={})
    out = SearchEngine(client=client, browsercode=StubVerifier()).enhance("tool")
    assert out["enhanced"] is None
    assert out["assumptions"] == []
    assert out["questions"]


def test_quota_passthrough_and_stub_degrade():
    class QuotaClient:
        def rate_limit(self):
            return {"ok": True, "core": {"limit": 5000, "remaining": 1, "reset": 0}, "authenticated": True}

    out = SearchEngine(client=QuotaClient(), browsercode=StubVerifier()).quota()
    assert out["ok"] is True and out["core"]["remaining"] == 1
    out2 = SearchEngine(client=FakeClient(lanes=[], evidence={}), browsercode=StubVerifier()).quota()
    assert out2 == {"ok": False, "reason": "quota-unavailable"}


def test_enhance_surfaces_model_call_error():
    client = FakeClient(lanes=[[]], evidence={})
    verifier = StubVerifier(fail_error="Error: unknown model 'm1-free'")
    out = SearchEngine(client=client, browsercode=verifier).enhance("tool", models=["m1-free"])
    assert out["enhanced"] is None
    assert out["error"] and "unknown model" in out["error"]
    assert out["ai"]["enabled"] is True
