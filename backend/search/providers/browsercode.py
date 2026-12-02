from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import zipfile
from datetime import datetime, timezone
from pathlib import Path

from backend.core.cancel import current_token as _current_token
from backend.core.cancel import register as _register
from backend.core.cancel import unregister as _unregister
from backend.core.procs import CREATE_NEW_PROCESS_GROUP, kill_tree, reap
from backend.core.textclean import event_text, one_line, strip_ansi


def _explain_model_error(message: str) -> str:
    """Turn a provider error into something a person can act on.

    The bundled bcode reports that most of its free tier needs a newer
    OpenCode. That is a per-model failure, not a blanket one - verified
    against the live catalog, every other verified-free model returned this
    while space-bunny-free still answered - so the wording must not claim
    that no free model can work. It also must not tell the user to go and
    pick a different model, because that is exactly the action that was
    already tried and failed.
    """
    text = one_line(message, limit=400)
    if re.search(r"OpenCode\s+\d+\.\d+\.?\d*\s+or newer is required", text, re.IGNORECASE):
        return (
            "This BrowserCode build cannot use most free models - its free "
            "tier needs a newer OpenCode. A few free models still answer and "
            "the app keeps trying them, so this may succeed on a retry. Search "
            "works without AI either way: type the language and stack yourself "
            "and press Search directly, or wait for a BrowserCode update that "
            "ships a newer OpenCode. (Nothing you chose caused this.)"
        )
    return text
from typing import Any, Callable

from backend.core.runtime import app_dir, data_dir, portable_child_env, state_dir

ZEN_MODELS_URL = "https://opencode.ai/zen/v1/models"
ZEN_CHAT_URL = "https://opencode.ai/zen/v1/chat/completions"
UV_RELEASE_URL = "https://github.com/astral-sh/uv/releases/latest/download/uv-x86_64-pc-windows-msvc.zip"
BCODE_RELEASE_URLS = (
    "https://github.com/browser-use/browsercode/releases/latest/download/bcode-windows-x64-baseline.zip",
    "https://github.com/browser-use/browsercode/releases/download/v0.1.16/bcode-windows-x64-baseline.zip",
)


def _discover_executable(root: Path | None = None) -> str:
    """Resolve the bcode binary: explicit override, then a project-local portable install
    (e.g. BCODE/.bcode/bin/bcode.exe, the layout BrowserCode's own portable launcher uses so its
    entire footprint stays inside the project folder), then the system PATH."""
    override = os.environ.get("BCODE_BIN")
    if override:
        return override
    name = "bcode.exe" if os.name == "nt" else "bcode"
    # app_dir(), not this file's parents: inside the packaged EXE the source
    # tree lives in a temp folder that is deleted on exit, so a runtime the
    # user installed would "disappear" between launches.
    project_root = root or app_dir()
    for candidate in (project_root / "BCODE" / ".bcode" / "bin" / name, project_root / ".bcode" / "bin" / name):
        if candidate.is_file():
            return str(candidate)
    return shutil.which("bcode") or "bcode"


def _number_zero(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and float(value) == 0.0


def is_zero_cost_model(model: dict[str, Any]) -> bool:
    pricing = model.get("pricing") if isinstance(model.get("pricing"), dict) else model.get("cost")
    if not isinstance(pricing, dict):
        return False
    return _number_zero(pricing.get("input")) and _number_zero(pricing.get("output"))


def _is_free_candidate(model: dict[str, Any]) -> bool:
    """StreamCode parity: the live Zen catalog carries no pricing fields
    (only id/object/created/owned_by, confirmed live), so a strict zero-price
    check would reject every real model including the free tier.

    Rule: explicit pricing wins when present (both must be zero); otherwise
    only ids ending in `-free` qualify — Zen's free-tier convention, the same
    set StreamCode auto-selects. Paid-looking ids without pricing are never
    admitted, so this cannot silently start spending money.
    """
    if not isinstance(model, dict):
        return False
    pricing = model.get("pricing") if isinstance(model.get("pricing"), dict) else model.get("cost")
    if isinstance(pricing, dict):
        return is_zero_cost_model(model)
    mid = str(model.get("id") or model.get("model") or model.get("name") or "").strip()
    return bool(mid) and mid.lower().endswith("-free")


def _models_from_catalog(data: Any) -> list[dict[str, Any]]:
    if isinstance(data, list):
        return [x for x in data if isinstance(x, dict)]
    if isinstance(data, dict):
        for key in ("data", "models"):
            value = data.get(key)
            if isinstance(value, list):
                return [x for x in value if isinstance(x, dict)]
        # Some catalogs are keyed by model id.
        if all(isinstance(v, dict) for v in data.values()):
            out = []
            for key, value in data.items():
                item = dict(value)
                item.setdefault("id", str(key))
                out.append(item)
            return out
    return []


def _parse_pool_from_env() -> list[str]:
    """Configured model pool: BCODE_MODELS (comma-separated) then BCODE_MODEL fallback.

    Preserves order, dedupes case-insensitively. Mirrors StreamCode's
    worker_model + worker_model_fallbacks chain, but stays a plain env list so
    the stdlib-only, no-mandatory-AI contract is unchanged.
    """
    raw: list[str] = []
    plural = os.environ.get("BCODE_MODELS", "")
    if plural:
        raw.extend(part.strip() for part in plural.split(","))
    single = os.environ.get("BCODE_MODEL", "")
    if single and single.strip():
        raw.append(single.strip())
    out: list[str] = []
    seen: set[str] = set()
    for item in raw:
        if not item:
            continue
        key = item.lower()
        if key not in seen:
            seen.add(key)
            out.append(item)
    return out


def _dead_cooldown_hours() -> float:
    raw = (os.environ.get("BCODE_DEAD_COOLDOWN_HOURS") or "").strip()
    if not raw:
        return 24.0
    try:
        value = float(raw)
    except ValueError:
        return 24.0
    if value <= 0:
        return 24.0
    return min(value, 24 * 30)


def _default_dead_models_path() -> Path:
    override = (os.environ.get("BCODE_DEAD_MODELS_PATH") or "").strip()
    if override:
        return Path(override)
    return state_dir() / "dead_models.json"


def _default_last_good_path() -> Path:
    """Where the last model that actually produced an answer is remembered."""
    override = (os.environ.get("BCODE_LAST_GOOD_PATH") or "").strip()
    if override:
        return Path(override)
    return state_dir() / "last_good_model.txt"


def _default_model_cache_path() -> Path:
    override = (os.environ.get("BCODE_MODEL_CACHE_PATH") or "").strip()
    if override:
        return Path(override)
    return state_dir() / "model_cache.json"


def _model_cache_ttl_minutes() -> float:
    raw = (os.environ.get("BCODE_MODEL_CACHE_MINUTES") or "").strip()
    if not raw:
        return 15.0
    try:
        value = float(raw)
    except ValueError:
        return 15.0
    if value <= 0:
        return 15.0
    return min(value, 24 * 60)


def _is_bcode_available(executable: str) -> bool:
    """Portable installs resolve to an absolute path shutil.which() may miss."""
    try:
        if shutil.which(executable) is not None:
            return True
    except Exception:
        pass
    try:
        return Path(executable).is_file()
    except Exception:
        return False


_DEAD_RE = re.compile(r"model not found|unknown model|invalid model|no endpoints found", re.I)
# Free models confirmed to return a real answer with the bundled bcode build.
# Discovery tries these first, then falls back to catalog order. This is a
# preference list, not an allow-list: if none of these are present the rest of
# the verified-zero-cost catalog is still tried.
_KNOWN_GOOD_ORDER = ("space-bunny-free",)
# "OpenCode 1.18.0 or newer is required to use the free tier" - reported per
# model at run time. Kept separate from _DEAD_RE because that pattern also
# drives liveness verdicts, where this text never appears.
_OPENCODE_TIER_RE = re.compile(
    r"OpenCode\s+\d+\.\d+\.?\d*\s+or newer is required", re.I)
_THROTTLE_RE = re.compile(r"rate.?limit|quota|usage.?limit|billing|insufficient credit", re.I)


def classify_verdict(status_code: int | None, body: str, exc: Exception | None = None) -> str:
    """Map a liveness probe outcome to alive/dead/throttled/timeout/unavailable/unknown.

    Same verdict vocabulary as StreamCode's Test-ModelsAlive so rotation policy
    stays comparable. Never raises.
    """
    try:
        if exc is not None:
            name = type(exc).__name__.lower()
            text = f"{name} {exc}".lower()
            if isinstance(exc, TimeoutError) or "timeout" in name or "timed out" in text:
                return "timeout"
            return "unknown"
        text = body or ""
        if status_code is not None and 200 <= status_code < 300:
            return "alive"
        if _DEAD_RE.search(text):
            return "dead"
        if status_code == 404:
            return "dead"
        if status_code == 429 or _THROTTLE_RE.search(text):
            return "throttled"
        if status_code is not None and status_code >= 500:
            return "unavailable"
        return "unknown"
    except Exception:
        return "unknown"


def _download(url: str, dest: Path, *, timeout: float = 120.0,
              on_progress: Callable[[int, int], None] | None = None) -> None:
    """Fetch `url` to `dest`, reporting (bytes_done, bytes_total) as it goes.

    Streamed in chunks rather than read in one gulp so the UI can show real
    progress: these archives are tens of megabytes and a silent multi-minute
    wait is indistinguishable from a hang. `bytes_total` is 0 when the server
    sends no Content-Length.
    """
    req = urllib.request.Request(url, headers={"User-Agent": "GitRepoWorkbench/0.1"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        try:
            total = int(resp.headers.get("Content-Length") or 0)
        except (TypeError, ValueError):
            total = 0
        done = 0
        dest.parent.mkdir(parents=True, exist_ok=True)
        with dest.open("wb") as out:
            while True:
                chunk = resp.read(262_144)
                if not chunk:
                    break
                out.write(chunk)
                done += len(chunk)
                if on_progress is not None:
                    try:
                        on_progress(done, total)
                    except Exception:
                        pass  # a progress sink must never fail the download
    if dest.stat().st_size < 100_000:
        raise ValueError(f"downloaded file from {url} looks incomplete")


def _extract_member(zip_path: Path, member_name: str, dest: Path) -> None:
    with zipfile.ZipFile(zip_path) as zf:
        matches = [n for n in zf.namelist() if n.rsplit("/", 1)[-1].lower() == member_name.lower()]
        if not matches:
            raise ValueError(f"{member_name} was not found inside {zip_path.name}")
        dest.parent.mkdir(parents=True, exist_ok=True)
        with zf.open(matches[0]) as src, dest.open("wb") as out:
            shutil.copyfileobj(src, out)


def install_bcode(root: Path | None = None, *,
                  on_progress: Callable[[str, int], None] | None = None) -> dict[str, str]:
    """Download a portable uv + bcode into <root>/BCODE, the same layout BrowserCode's own
    portable launcher (START_BCODE.bat) uses, so no separate manual setup step is required and
    everything stays inside the project folder. Stdlib-only (urllib + zipfile), no curl/tar.

    `on_progress(phase, percent)` is called as the work advances so the UI can
    draw a real progress bar; the two downloads own 0-45% and 50-95% of the
    bar. Scratch files go to `.grw/tmp` rather than the system temp folder, so
    a ~40 MB download never lands outside the app folder.

    ponytail: Windows-only for now (matches the reference launcher's own scope and the release
    asset names below); add other platforms' asset URLs when a non-Windows user needs this.
    """
    if os.name != "nt":
        raise ValueError("Automatic BrowserCode install is only implemented for Windows right now.")
    project_root = root or app_dir()
    base = project_root / "BCODE"
    uv_bin = base / ".uv" / "bin" / "uv.exe"
    bcode_bin = base / ".bcode" / "bin" / "bcode.exe"

    def report(phase: str, percent: int) -> None:
        if on_progress is not None:
            try:
                on_progress(phase, max(0, min(100, int(percent))))
            except Exception:
                pass

    def span(phase: str, start: int, width: int) -> Callable[[int, int], None]:
        def _sink(done: int, total: int) -> None:
            report(phase, start + (width * done // total if total > 0 else 0))
        return _sink

    report("Starting install", 1)
    with tempfile.TemporaryDirectory(dir=str(data_dir("tmp"))) as td:
        tmp = Path(td)
        if not uv_bin.is_file():
            report("Downloading uv runtime", 2)
            _download(UV_RELEASE_URL, tmp / "uv.zip", on_progress=span("Downloading uv runtime", 2, 43))
            report("Unpacking uv runtime", 46)
            _extract_member(tmp / "uv.zip", "uv.exe", uv_bin)
        report("uv runtime ready", 50)
        if not bcode_bin.is_file():
            last_error: Exception | None = None
            for url in BCODE_RELEASE_URLS:
                try:
                    report("Downloading BrowserCode", 51)
                    _download(url, tmp / "bcode.zip", on_progress=span("Downloading BrowserCode", 51, 44))
                    report("Unpacking BrowserCode", 96)
                    _extract_member(tmp / "bcode.zip", "bcode.exe", bcode_bin)
                    last_error = None
                    break
                except Exception as exc:
                    last_error = exc
            if last_error is not None:
                raise last_error
    report("Installed", 100)
    return {"uv": str(uv_bin), "bcode": str(bcode_bin)}


def load_zen_catalog(timeout: float = 8.0) -> Any:
    req = urllib.request.Request(ZEN_MODELS_URL, headers={"Accept":"application/json", "User-Agent":"GitRepoWorkbench/0.1"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read(2_000_000)
    return json.loads(raw.decode("utf-8"))


class BrowserCodeVerifier:
    def __init__(
        self,
        catalog_loader: Callable[[], Any] | None = None,
        executable: str | None = None,
        dead_models_path: Path | str | None = None,
        verify_post: Callable[[str, float], tuple[int | None, str, Exception | None]] | None = None,
        model_cache_path: Path | str | None = None,
    ):
        self.catalog_loader = catalog_loader or load_zen_catalog
        self.executable = executable or _discover_executable()
        self._dead_models_path = Path(dead_models_path) if dead_models_path else None
        self._verify_post = verify_post
        self._model_cache_path = Path(model_cache_path) if model_cache_path else None
        self._last_good: str | None = None
        self._catalog_cache: Any | None = None
        self._catalog_at: float = 0.0
        self._catalog_ttl: float = 60.0
        # Bare Zen ids ("mimo-v2.5-free") need the provider prefix when handed
        # to bcode ("opencode/mimo-v2.5-free", the form StreamCode dispatches).
        # Remembered per process once a prefixed retry succeeds.
        self._prefix_fix: dict[str, str] = {}

    # -- dead-model cooldown (StreamCode dead_models.json pattern) --

    def _dead_path(self) -> Path:
        if self._dead_models_path is not None:
            return self._dead_models_path
        return _default_dead_models_path()

    def _load_dead_records(self) -> list[dict[str, str]]:
        try:
            path = self._dead_path()
            if not path.is_file():
                return []
            raw = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return []
        records: list[dict[str, str]] = []
        try:
            if isinstance(raw, dict):
                items = [{"model": str(k), "dead_at": str(v)} for k, v in raw.items()]
            elif isinstance(raw, list):
                items = raw
            else:
                return []
            for item in items:
                if isinstance(item, str) and item.strip():
                    records.append({"model": item.strip(), "dead_at": datetime.now(timezone.utc).isoformat()})
                elif isinstance(item, dict) and str(item.get("model") or "").strip():
                    records.append({"model": str(item["model"]).strip(), "dead_at": str(item.get("dead_at") or "")})
        except Exception:
            return []
        return records

    def get_dead_models(self) -> list[str]:
        try:
            cooldown = _dead_cooldown_hours()
            cutoff_ts = datetime.now(timezone.utc).timestamp() - cooldown * 3600.0
            out: list[str] = []
            for rec in self._load_dead_records():
                try:
                    stamp = datetime.fromisoformat(str(rec["dead_at"]).replace("Z", "+00:00"))
                    if stamp.tzinfo is None:
                        stamp = stamp.replace(tzinfo=timezone.utc)
                    if stamp.timestamp() > cutoff_ts:
                        out.append(rec["model"])
                except Exception:
                    # Unparseable timestamp: treat as still dead rather than
                    # silently resurrecting a known-bad id.
                    out.append(rec["model"])
            return out
        except Exception:
            return []

    def _is_dead(self, model: str) -> bool:
        try:
            wanted = (model or "").lower()
            return any(d.lower() == wanted for d in self.get_dead_models())
        except Exception:
            return False

    def add_dead_model(self, model: str) -> None:
        if not model or not str(model).strip():
            return
        try:
            name = str(model).strip()
            records = [r for r in self._load_dead_records() if r["model"].lower() != name.lower()]
            records.append({"model": name, "dead_at": datetime.now(timezone.utc).isoformat()})
            path = self._dead_path()
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_name(path.name + ".tmp-" + str(os.getpid()))
            tmp.write_text(json.dumps(records, ensure_ascii=False), encoding="utf-8")
            tmp.replace(path)
        except Exception:
            # Portable install may be read-only; dead-list is best-effort only.
            pass

    # -- pool resolution --

    def configured_pool(self) -> list[str]:
        try:
            return _parse_pool_from_env()
        except Exception:
            return []

    def _match_in_catalog(self, configured: str, models: list[dict[str, Any]]) -> tuple[str | None, dict[str, Any] | None]:
        target = configured.split("/", 1)[-1].lower()
        for entry in models:
            mid = str(entry.get("id") or entry.get("model") or entry.get("name") or "")
            candidates = {mid.lower(), mid.split("/", 1)[-1].lower(), str(entry.get("name") or "").lower()}
            if target in candidates or configured.lower() in candidates:
                return (mid or configured), entry
        return None, None

    def _cache_path(self) -> Path:
        if self._model_cache_path is not None:
            return self._model_cache_path
        return _default_model_cache_path()

    def last_good_model(self) -> str:
        """The model that most recently produced a real answer, if remembered.

        Rotation order matters a lot on this build: most verified-free models
        answer with a "needs a newer OpenCode" error after roughly fifteen
        seconds each, so an alphabetical pool made the very first prompt
        enhancement take 138s before reaching the one working model. Remembering
        the winner turns every later call into a single fast attempt.
        """
        if self._last_good is not None:
            return self._last_good
        try:
            path = _default_last_good_path()
            if path.is_file():
                value = path.read_text(encoding="utf-8").strip()
                self._last_good = value if value else None
        except Exception:
            self._last_good = None
        return self._last_good or ""

    def note_good_model(self, model: str) -> None:
        model = str(model or "").strip()
        if not model or model == self.last_good_model():
            return
        self._last_good = model
        try:
            _default_last_good_path().write_text(model, encoding="utf-8")
        except Exception:
            pass

    def _read_persistent_catalog(self) -> Any | None:
        """Fresh persistent cache as seed/fallback (StreamCode prepare-models pattern)."""
        try:
            path = self._cache_path()
            if not path.is_file():
                return None
            doc = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(doc, dict) or "catalog" not in doc:
                return None
            fetched_raw = str(doc.get("fetched_at") or "")
            try:
                fetched = datetime.fromisoformat(fetched_raw.replace("Z", "+00:00"))
                if fetched.tzinfo is None:
                    fetched = fetched.replace(tzinfo=timezone.utc)
            except Exception:
                return None
            age_min = (datetime.now(timezone.utc) - fetched).total_seconds() / 60.0
            if age_min > _model_cache_ttl_minutes():
                return None
            return doc["catalog"]
        except Exception:
            return None

    def _write_persistent_catalog(self, catalog: Any) -> None:
        try:
            path = self._cache_path()
            path.parent.mkdir(parents=True, exist_ok=True)
            doc = {"fetched_at": datetime.now(timezone.utc).isoformat(), "catalog": catalog}
            tmp = path.with_name(path.name + ".tmp-" + str(os.getpid()))
            tmp.write_text(json.dumps(doc, ensure_ascii=False)[:2_000_000], encoding="utf-8")
            tmp.replace(path)
        except Exception:
            pass

    def _load_catalog(self) -> tuple[Any | None, Exception | None]:
        import time as _time

        try:
            now = _time.monotonic()
            if self._catalog_cache is not None and (now - self._catalog_at) < self._catalog_ttl:
                return self._catalog_cache, None
        except Exception:
            pass
        try:
            data = self.catalog_loader()
        except Exception as exc:
            # Offline/degraded: fresh persistent cache keeps the pool usable
            # instead of disabling AI for one transient network blip.
            cached = self._read_persistent_catalog()
            if cached is not None:
                try:
                    self._catalog_cache = cached
                    self._catalog_at = _time.monotonic()
                except Exception:
                    pass
                return cached, None
            return None, exc
        try:
            self._catalog_cache = data
            self._catalog_at = _time.monotonic()
        except Exception:
            pass
        try:
            self._write_persistent_catalog(data)
        except Exception:
            pass
        return data, None

    def build_pool(self, *, catalog: Any | None = None, catalog_error: Exception | None = None,
                   candidates: list[str] | None = None) -> list[str]:
        """Verified-zero-cost pool in configured order, excluding dead ids.

        Never falls back to name guessing: catalog failure yields an empty pool
        (callers degrade to the deterministic path). Opt-in auto-discovery via
        BCODE_AUTO_DISCOVER=1 appends other verified-zero-cost ids, never paid.
        Pass `candidates` for a per-request override (user picks at search start);
        None means the BCODE_MODELS/BCODE_MODEL env pool.
        """
        data = catalog
        if data is None and catalog_error is None:
            data, catalog_error = self._load_catalog()
        if catalog_error is not None or data is None:
            return []
        try:
            models = _models_from_catalog(data)
            dead = {d.lower() for d in self.get_dead_models()}
            pool: list[str] = []
            seen: set[str] = set()
            src = list(candidates) if candidates is not None else self.configured_pool()
            for configured in src:
                if not str(configured).strip():
                    continue
                mid, entry = self._match_in_catalog(str(configured).strip(), models)
                if mid is None or entry is None:
                    continue
                if not _is_free_candidate(entry):
                    continue
                if mid.lower() in dead:
                    continue
                if mid.lower() not in seen:
                    seen.add(mid.lower())
                    pool.append(mid)
            auto = (os.environ.get("BCODE_AUTO_DISCOVER") or "").strip().lower()
            # Default ON when the user has not configured a pool. A fresh
            # install otherwise ships with BCODE_MODELS unset, which made
            # pool_status() answer "model-not-configured" and left the
            # prompt enhancer completely dead on first run - the one feature
            # the finder is built around. Discovery only ever adds ids that
            # are verified zero-cost by the catalog, so it cannot start
            # spending money. Set BCODE_AUTO_DISCOVER=0 to opt out.
            if candidates is None and auto not in {"0", "false", "no", "off", "disabled"}:
                rest: list[str] = []
                for entry in models:
                    mid = str(entry.get("id") or entry.get("model") or entry.get("name") or "")
                    if not mid or mid.lower() in seen or mid.lower() in dead:
                        continue
                    if _is_free_candidate(entry):
                        rest.append(mid)
                rest.sort(key=str.lower)
                # Order by what is known to answer on the bundled build first.
                # Sorting purely alphabetically put space-bunny-free eleventh on
                # a pool of eleven, so a cold machine spent 162-207s walking
                # past ten broken models before reaching the one that works.
                rank = {mid: i for i, mid in enumerate(_KNOWN_GOOD_ORDER)}
                rest.sort(key=lambda mid: (rank.get(mid.lower(), len(rank)), mid.lower()))
                # The old hard cap of 8 truncated the list alphabetically,
                # which cut off space-bunny-free - the one verified-free model
                # that still answers on this build. Rotation marks failures
                # dead, so a longer list self-limits after the first call.
                try:
                    cap = int((os.environ.get("BCODE_AUTO_DISCOVER_LIMIT") or "").strip() or 24)
                except ValueError:
                    cap = 24
                cap = min(max(cap, 1), 200)
                for mid in rest:
                    if len(pool) >= cap:
                        break
                    seen.add(mid.lower())
                    pool.append(mid)
            # Put the model that last answered at the front of the discovered
            # tail so rotation spends its first attempt on a known winner.
            good = self.last_good_model()
            if good:
                target = good.lower()
                for i, mid in enumerate(pool):
                    if mid.lower() == target:
                        if i:
                            pool.insert(0, pool.pop(i))
                        break
            return self._keep_resolvable(pool)
        except Exception:
            return []

    # -- bcode's local model registry ------------------------------------
    #
    # The zen catalog and bcode's local models.dev cache are two different lists
    # and they drift apart. A model can be verified zero-cost on the catalog
    # while being absent from bcode's cache, and bcode then fails before sending
    # any request with ProviderModelNotFoundError -- a client-side error that
    # looks exactly like an outage. Measured on this build: 6 of the 11 catalog
    # models were missing from the cache, so most of the pool could never answer
    # and enhance burned its whole budget walking past them.

    def _probe_bcode_resolvable_models(self, *, timeout: float = 30.0) -> set[str] | None:
        """Model ids bcode can actually resolve, from its own local registry.

        Returns None when bcode cannot be asked, meaning "no filtering" -- an
        empty answer must not empty the pool on a technicality.
        """
        try:
            proc = subprocess.run([self.executable, "models"], capture_output=True,
                                  text=True, encoding="utf-8", errors="replace",
                                  timeout=timeout, check=False,
                                  creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except Exception:
            return None
        if proc.returncode != 0:
            return None
        out: set[str] = set()
        for line in (proc.stdout or "").splitlines():
            name = line.strip()
            if name:
                out.add(name.split("/", 1)[-1].lower())
        return out or None

    def _bcode_resolvable_models(self, *, ttl_seconds: float = 300.0) -> set[str] | None:
        """Cached view of `_probe_bcode_resolvable_models`.

        `bcode models` spawns a process, so it is not free to call on every
        dropdown render. Five minutes keeps it stable within a session and still
        picks up a cache refresh.
        """
        now = time.monotonic()
        cached = getattr(self, "_resolvable_cache", None)
        if cached is not None and now - cached[0] < ttl_seconds:
            return cached[1]
        value = self._probe_bcode_resolvable_models()
        self._resolvable_cache = (now, value)
        return value

    def _keep_resolvable(self, models: list[str]) -> list[str]:
        """Drop models bcode cannot resolve, preserving order."""
        resolvable = self._bcode_resolvable_models()
        if not resolvable:
            return models
        return [m for m in models if m.lower() in resolvable]

    def _health_path(self) -> Path:
        override = (os.environ.get("BCODE_HEALTH_PATH") or "").strip()
        if override:
            return Path(override)
        return state_dir() / "model_health.json"

    def model_health(self) -> dict[str, Any]:
        """Last known live/dead verdict per model, from a real prompt.

        Distinct from the dead-cooldown file. The cooldown only records models
        the user happened to exercise; on a fresh install it is empty, so the
        picker offered all eleven catalog ids when eight of them could not
        answer at all. This is populated by verify_models(), which actually runs
        each candidate once.
        """
        try:
            path = self._health_path()
            if not path.is_file():
                return {"checked_at": "", "live": [], "dead": []}
            doc = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(doc, dict):
                return {"checked_at": "", "live": [], "dead": []}
            return {
                "checked_at": str(doc.get("checked_at") or ""),
                "live": [str(x) for x in (doc.get("live") or [])],
                "dead": [str(x) for x in (doc.get("dead") or [])],
            }
        except Exception:
            return {"checked_at": "", "live": [], "dead": []}

    def _save_model_health(self, live: list[str], dead: list[str]) -> None:
        try:
            path = self._health_path()
            path.parent.mkdir(parents=True, exist_ok=True)
            doc = {
                "checked_at": datetime.now(timezone.utc).isoformat(),
                "live": sorted(set(live), key=str.lower),
                "dead": sorted(set(dead), key=str.lower),
            }
            tmp = path.with_name(path.name + f".tmp-{os.getpid()}")
            tmp.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
            tmp.replace(path)
        except Exception:
            pass

    def verify_models(self, *, timeout: float = 45.0, max_workers: int = 4) -> dict[str, Any]:
        """Report which models answer, without ever recording a verdict.

        Kept as a read-only diagnostic only. The previous version ran the
        candidates in parallel and wrote the failures into the dead-cooldown
        list, which is how an entire healthy pool got marked dead and the model
        picker emptied itself. Probing several bcode processes at once makes the
        free tier throttle, so the failures it observes are largely self-inflicted
        and must not be treated as evidence about the models.

        Run with max_workers=1 if a genuinely slow sequential check is wanted;
        even then, treat the result as a hint rather than proof.
        """
        from concurrent.futures import ThreadPoolExecutor, as_completed

        pool = self.build_pool()
        if not pool:
            return {"ok": False, "reason": "no-candidates", "live": [], "dead": [],
                    "probed": 0, "recorded": False}
        probe_prompt = "Reply with the single word: ok"
        live: list[str] = []
        dead: list[str] = []
        workers = 1  # parallel probing is what produced the false verdict
        try:
            with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="grw-verify") as ex:
                futures = {
                    ex.submit(self.run, probe_prompt, configured_model=m, timeout=timeout): m
                    for m in pool
                }
                for fut in as_completed(futures):
                    model = futures[fut]
                    try:
                        outcome = fut.result()
                    except Exception:
                        outcome = {"ok": False}
                    if isinstance(outcome, dict) and outcome.get("ok"):
                        live.append(model)
                    else:
                        dead.append(model)
        except Exception:
            return {"ok": False, "reason": "verify-failed", "live": live, "dead": dead,
                    "probed": len(live) + len(dead), "recorded": False}
        if live:
            self.note_good_model(live[0])
        return {
            "ok": True, "reason": "verified", "live": sorted(live, key=str.lower),
            "dead": sorted(dead, key=str.lower), "recorded": False,
            "probed": len(live) + len(dead),
        }

    def live_models(self, *, limit: int = 100) -> dict[str, Any]:
        """Models worth offering: verified zero-cost and not in dead-cooldown.

        There is deliberately no bulk "test every model" pass. It was tried and
        removed: running several bcode processes at once made the free tier
        throttle, so eight working models and the one genuinely working model
        all failed together and the whole pool was marked dead - which emptied
        the picker entirely. The dead-cooldown list is only ever appended to
        from a failure a real request already produced, so it stays trustworthy.

        The last model that answered is promoted to the front, because that is
        the one most likely to work on this machine right now.
        """
        result = self.list_verified_models(limit=limit)
        if not result.get("ok"):
            return {**result, "checked": False}
        models = list(result.get("models") or [])
        good = self.last_good_model()
        if good:
            low = good.lower()
            for i, m in enumerate(models):
                if m.lower() == low:
                    if i:
                        models.insert(0, models.pop(i))
                    break
        return {"ok": True, "reason": "verified-zero-cost", "models": models,
                "checked": True, "recommended": good or None}

    def list_verified_models(self, *, limit: int = 100) -> dict[str, Any]:
        """All catalog models verified as zero-cost, excluding dead-cooldown ids.

        Powers the finder dropdown so the user picks from actually-available
        models at search start. Never raises; never includes paid ids.
        """
        try:
            cap = max(1, min(int(limit), 200))
        except Exception:
            cap = 100
        data, error = self._load_catalog()
        if error is not None or data is None:
            name = error.__class__.__name__ if error is not None else "OSError"
            return {"ok": False, "reason": f"catalog-unavailable:{name}", "models": []}
        try:
            dead = {d.lower() for d in self.get_dead_models()}
            seen: set[str] = set()
            out: list[str] = []
            for entry in _models_from_catalog(data):
                mid = str(entry.get("id") or entry.get("model") or entry.get("name") or "").strip()
                if not mid or mid.lower() in seen or mid.lower() in dead:
                    continue
                if _is_free_candidate(entry):
                    seen.add(mid.lower())
                    out.append(mid)
            out.sort(key=str.lower)
            out = self._keep_resolvable(out)
            return {"ok": True, "reason": "verified-zero-cost", "models": out[:cap]}
        except Exception:
            return {"ok": False, "reason": "catalog-unavailable:ValueError", "models": []}

    def pool_status(self, *, bcode_available: bool | None = None, candidates: list[str] | None = None) -> dict[str, Any]:
        if bcode_available is None:
            bcode_available = _is_bcode_available(self.executable)
        if not bcode_available:
            return {"enabled": False, "reason": "bcode-unavailable", "model": None, "models": []}
        src = list(candidates) if candidates is not None else self.configured_pool()
        if not [c for c in src if str(c).strip()]:
            # Nothing configured. That is not necessarily the end: with
            # auto-discovery on (the default) build_pool() below can still
            # assemble a verified zero-cost pool from the catalog. Only give up
            # early when discovery is switched off, or when the caller
            # explicitly asked for no models.
            auto = (os.environ.get("BCODE_AUTO_DISCOVER") or "").strip().lower()
            discovery_off = auto in {"0", "false", "no", "off", "disabled"}
            if candidates is not None or discovery_off:
                return {"enabled": False, "reason": "model-not-configured", "model": None, "models": []}
        data, error = self._load_catalog()
        if error is not None:
            return {"enabled": False, "reason": f"catalog-unavailable:{error.__class__.__name__}", "model": None, "models": []}
        pool = self.build_pool(catalog=data, candidates=src or None)
        if not pool:
            # Distinguish "all configured ids are in dead-cooldown" from
            # "none verified free" so the UI can say retry-later vs configure.
            try:
                models = _models_from_catalog(data)
                dead = {d.lower() for d in self.get_dead_models()}
                for configured in src:
                    if not str(configured).strip():
                        continue
                    mid, entry = self._match_in_catalog(str(configured).strip(), models)
                    if mid is not None and entry is not None and _is_free_candidate(entry) and mid.lower() in dead:
                        return {"enabled": False, "reason": "model-dead-cooldown", "model": None, "models": []}
            except Exception:
                pass
            return {"enabled": False, "reason": "model-not-verified-free", "model": None, "models": []}
        return {"enabled": True, "reason": "verified-zero-cost", "model": pool[0], "models": list(pool)}

    def status(self, *, configured_model: str | None, bcode_available: bool | None = None) -> dict[str, Any]:
        if bcode_available is None:
            bcode_available = _is_bcode_available(self.executable)
        if not bcode_available:
            return {"enabled": False, "reason": "bcode-unavailable", "model": None}
        if not configured_model:
            return {"enabled": False, "reason": "model-not-configured", "model": None}
        catalog, error = self._load_catalog()
        if error is not None or catalog is None:
            exc_name = error.__class__.__name__ if error is not None else "OSError"
            return {"enabled": False, "reason": f"catalog-unavailable:{exc_name}", "model": None}
        target = configured_model.split("/", 1)[-1].lower()
        for model in _models_from_catalog(catalog):
            mid = str(model.get("id") or model.get("model") or model.get("name") or "")
            candidates = {mid.lower(), mid.split("/",1)[-1].lower(), str(model.get("name") or "").lower()}
            if target in candidates or configured_model.lower() in candidates:
                if _is_free_candidate(model):
                    canonical = mid or configured_model
                    if self._is_dead(canonical):
                        return {"enabled": False, "reason": "model-dead-cooldown", "model": None}
                    return {"enabled": True, "reason": "verified-zero-cost", "model": canonical}
                return {"enabled": False, "reason": "model-not-verified-free", "model": None}
        return {"enabled": False, "reason": "model-not-verified-free", "model": None}

    # -- pre-run liveness probe (StreamCode Test-ModelsAlive pattern) --

    def _http_ping(self, model: str, timeout: float) -> tuple[int | None, str, Exception | None]:
        if self._verify_post is not None:
            try:
                return self._verify_post(model, timeout)
            except Exception as exc:
                return None, "", exc
        short_id = str(model).split("/", 1)[-1] if "/" in str(model) else str(model)
        payload = json.dumps({"model": short_id, "max_tokens": 1, "messages": [{"role": "user", "content": "ping"}]}).encode("utf-8")
        req = urllib.request.Request(
            ZEN_CHAT_URL, data=payload,
            headers={"Content-Type": "application/json", "User-Agent": "GitRepoWorkbench/0.1"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                code = int(getattr(resp, "status", 200) or 200)
                body = resp.read(32_768).decode("utf-8", "replace")
            return code, body, None
        except urllib.error.HTTPError as exc:
            try:
                body = exc.read(32_768).decode("utf-8", "replace")
            except Exception:
                body = ""
            return int(exc.code), body, None
        except Exception as exc:
            return None, "", exc

    def test_models_alive(self, models: list[str], *, timeout: float = 4.0) -> dict[str, str]:
        """Tiny max_tokens=1 ping per model, concurrently on one shared budget.

        StreamCode's Test-ModelsAlive pattern: one blocking wait for the whole
        batch so a single slow model cannot starve the rest. Never raises;
        unknown on any ambiguity.
        """
        from concurrent.futures import ThreadPoolExecutor

        names = [str(m) for m in list(models or [])[:8] if str(m).strip()]
        if not names:
            return {}
        try:
            per = max(1.0, min(float(timeout), 15.0))
        except Exception:
            per = 4.0
        try:
            budget = max(per, min(per * len(names), 15.0))
        except Exception:
            budget = per

        def _ping(model: str) -> tuple[str, str]:
            try:
                code, body, exc = self._http_ping(model, per)
                return model, classify_verdict(code, body, exc)
            except Exception:
                return model, "unknown"

        verdicts: dict[str, str] = {}
        try:
            with ThreadPoolExecutor(max_workers=min(len(names), 4)) as pool:
                futures = {pool.submit(_ping, name): name for name in names}
                try:
                    import time as _time

                    deadline = _time.monotonic() + budget
                    for fut, name in list(futures.items()):
                        remaining = max(0.5, deadline - _time.monotonic())
                        try:
                            model, verdict = fut.result(timeout=remaining)
                            verdicts[model] = verdict
                        except Exception as exc:
                            verdicts[name] = classify_verdict(None, "", exc)
                finally:
                    for fut in futures:
                        if not fut.done():
                            fut.cancel()
        except Exception:
            pass
        for name in names:
            verdicts.setdefault(name, "unknown")
        return verdicts

    def _spawn(self, argv: list[str], token: str) -> "subprocess.Popen[str]":
        """Start bcode in its own process group, registered for cancellation.

        The process group matters because bcode is a launcher: it starts `uv`,
        which starts a Python interpreter. Only a tree kill reaches those, and
        the descendants hold the stdout pipe this module reads from.
        """
        kwargs: dict[str, Any] = {
            "stdout": subprocess.PIPE,
            "stderr": subprocess.PIPE,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
            "env": portable_child_env(),
            "cwd": str(data_dir("tools")),
        }
        if sys.platform == "win32":
            kwargs["creationflags"] = CREATE_NEW_PROCESS_GROUP
        else:
            kwargs["start_new_session"] = True
        proc = subprocess.Popen(argv, **kwargs)
        # An empty token still gets a registry key: it keeps the unregister in
        # the finally clause paired with this register, and cancel() is only
        # ever called with a real token, so an empty one is never matched.
        _register(token, proc)
        return proc

    def run(self, prompt: str, *, configured_model: str, timeout: float = 45.0) -> dict[str, Any]:
        status = self.status(configured_model=configured_model)
        if not status["enabled"]:
            return {"ok": False, "status": status, "result": None}
        model = str(status["model"])
        attempts = [model]
        if "/" not in model:
            fixed = None
            try:
                fixed = self._prefix_fix.get(model.lower())
            except Exception:
                fixed = None
            if fixed:
                attempts = [fixed]
            else:
                attempts = [model, f"opencode/{model}"]
        last: dict[str, Any] = {"ok": False, "status": status, "result": None}
        for index, candidate in enumerate(attempts):
            # env/cwd: bcode drives `uv`, which otherwise downloads Python
            # runtimes and package caches into %LOCALAPPDATA% and ~/.cache —
            # hundreds of megabytes outside this folder, shared with every
            # other project on the machine using the same stack. Everything is
            # redirected under `.grw/tools/` so deleting the app folder takes
            # the whole footprint with it and no other project is disturbed.
            # Popen rather than subprocess.run, so there is a handle to cancel
            # and to kill as a tree. `subprocess.run` owns its process for the
            # whole call, which left the UI's Cancel button with nothing to
            # stop: the model kept generating after the user walked away.
            token = _current_token() or ""
            proc = self._spawn(
                [self.executable, "run", "--model", candidate, prompt], token)
            try:
                stdout, stderr = proc.communicate(timeout=timeout)
            except subprocess.TimeoutExpired:
                kill_tree(proc)
                reap(proc)
                last = {"ok": False, "status": {**status, "model": candidate},
                        "error": f"Timeout: the model did not answer within {int(timeout)}s"}
                continue
            finally:
                _unregister(token)
            # bcode is a Go program: it writes UTF-8 and colours its output
            # with ANSI escapes. Without an explicit encoding, Python decoded
            # that with the system codepage, so "·" arrived as "Â·" and the
            # user saw escape sequences in the middle of a sentence.
            if proc.returncode == 0:
                if "/" in candidate and candidate != model:
                    try:
                        self._prefix_fix[model.lower()] = candidate
                    except Exception:
                        pass
                text = stdout.strip()
                try:
                    parsed = json.loads(text)
                except json.JSONDecodeError:
                    parsed = {"text": text[-12000:]}
                return {"ok": True, "status": {**status, "model": candidate}, "result": parsed}
            # bcode colours its output, so raw stderr arrives as
            # "\x1b[0m > build · model \x1b[0m \x1b[91m\x1b[1mError: ...". That was
            # handed to the user verbatim inside a sentence, which is
            # unreadable. Strip the escapes, drop the stage banner, and translate
            # the one failure people actually hit into an instruction.
            error = one_line(stderr or stdout or "bcode failed", limit=400)
            error = _explain_model_error(error)
            last = {"ok": False, "status": {**status, "model": candidate}, "error": error}
            if index == 0 and len(attempts) > 1 and not _DEAD_RE.search(error or ""):
                break
            if index > 0 and _DEAD_RE.search(error or ""):
                # Remembered prefix went stale; rediscover next call.
                try:
                    self._prefix_fix.pop(model.lower(), None)
                except Exception:
                    pass
        return last
    def run_streaming(self, prompt: str, *, configured_model: str, timeout: float = 90.0,
                      on_event=None) -> dict[str, Any]:
        """Run the model and report progress as it happens.

        Uses `bcode run --format json`, which emits raw JSON events as they
        occur, so the caller can tell the user the model has started working
        long before the answer lands. On the bundled build the provider id
        needs the `opencode/` prefix, so the same prefix-probing ladder as
        run() is applied - a bare id is only tried first because the recorded
        fix is checked before anything else.

        Honest limitation, measured on the live model: the upstream free tier
        does not emit token by token. `step_start` arrives at roughly 7s and the
        whole answer lands in a single `text` event a moment later. So this
        buys earlier feedback and a live heartbeat, not a typing effect. The
        UI is worded accordingly rather than pretending otherwise.

        on_event(kind, payload) is called for each of:
            ("status", {"model": str, "elapsed": float})
            ("delta",  {"text": str})
        Returns the same shape as run(). Never raises.
        """
        def emit(kind: str, payload: dict[str, Any]) -> None:
            if on_event is None:
                return
            try:
                on_event(kind, payload)
            except Exception:
                pass

        import time as _time
        import threading

        status = self.status(configured_model=configured_model)
        if not status["enabled"]:
            return {"ok": False, "status": status, "result": None}
        model = str(status["model"])
        try:
            fixed = self._prefix_fix.get(model.lower())
        except Exception:
            fixed = None
        attempts = [fixed] if fixed else ([model] if "/" in model else [model, f"opencode/{model}"])

        last: dict[str, Any] = {"ok": False, "status": status, "result": None}
        for index, candidate in enumerate(attempts):
            started = _time.monotonic()
            collected: list[str] = []
            emit("status", {"model": candidate, "elapsed": 0.0})
            proc = self._spawn(
                [self.executable, "run", "--model", candidate, "--format", "json", "--thinking", prompt],
                _current_token() or "",
            )
            # A watchdog so a silent provider cannot hold the request open
            # forever, exactly like subprocess.run(timeout=...).
            # `fired` records that the watchdog had to act. Without it a
            # timeout is indistinguishable from the model finishing with no
            # output: the kill ends the read loop, `wait()` then returns with a
            # real returncode, so neither the TimeoutExpired branch nor the
            # `returncode is None` branch fires and `timed_out` stayed False.
            # The user was told the model had "no answer" and it was silently
            # retried on the next model instead of being told it had timed out.
            fired = False

            def _kill() -> None:
                nonlocal fired
                fired = True
                # kill_tree, not kill: bcode spawns uv which spawns python, and
                # the descendants inherit the stdout pipe being read below. A
                # kill of bcode alone leaves them alive, so the read loop never
                # sees end-of-file and this call outlives its own timeout --
                # measured at 15.3s against a 5s deadline.
                if proc.poll() is None:
                    try:
                        kill_tree(proc)
                    except Exception:
                        pass
            watchdog = threading.Timer(max(5.0, float(timeout)), _kill)
            watchdog.daemon = True
            watchdog.start()
            timed_out = False
            try:
                if proc.stdout is not None:
                    for line in proc.stdout:
                        if not line:
                            continue
                        if not line.strip():
                            continue
                        # Keep the user informed even while the model is quiet.
                        emit("status", {"model": candidate,
                                        "elapsed": _time.monotonic() - started})
                        try:
                            event = json.loads(line)
                        except Exception:
                            event = None
                        if not isinstance(event, dict):
                            continue
                        etype = str(event.get("type") or "")
                        part = event.get("part")
                        if etype == "reasoning":
                            # The model's own working-out. Shown to the user as
                            # progress, but never treated as the answer: reading
                            # part.text blindly would return the thinking and
                            # drop the real reply.
                            thought = event_text(event)
                            if thought:
                                emit("thinking", {"text": thought})
                        elif etype in {"text", "assistant", "message"}:
                            chunk = event_text(event)
                            if chunk:
                                collected.append(chunk)
                                emit("delta", {"text": chunk})
                        elif etype == "step_start":
                            emit("stage", {"stage": "working"})
                        elif etype == "step_finish":
                            emit("stage", {"stage": "finishing"})
                        elif etype == "error":
                            err = event.get("error") or {}
                            message = ""
                            if isinstance(err, dict):
                                data = err.get("data")
                                message = str((data or {}).get("message") if isinstance(data, dict) else err.get("message") or "")
                            message = message or _explain_model_error(str(event.get("error")))
                            last = {"ok": False, "status": {**status, "model": candidate},
                                    "error": message or "model reported an error"}
                            break
                proc.wait(timeout=max(0.5, float(timeout) - (_time.monotonic() - started)))
            except subprocess.TimeoutExpired:
                timed_out = True
            except Exception as exc:
                last = {"ok": False, "status": {**status, "model": candidate},
                        "error": f"{exc.__class__.__name__}: {exc}"[:400]}
            finally:
                watchdog.cancel()
                # A watchdog kill ends the read loop cleanly, so it arrives here
                # with no exception and a real returncode. Only this flag knows
                # the deadline was what stopped it.
                if fired:
                    timed_out = True
                _unregister(_current_token() or "")
                for stream in (proc.stdout, proc.stderr):
                    try:
                        if stream is not None:
                            stream.close()
                    except Exception:
                        pass
                try:
                    if proc.poll() is None:
                        # Same reason as the watchdog: the launcher alone is not
                        # the whole job.
                        kill_tree(proc)
                except Exception:
                    pass

            text = "".join(collected).strip()
            if text:
                if "/" not in candidate and candidate != model:
                    try:
                        self._prefix_fix[model.lower()] = candidate
                    except Exception:
                        pass
                self.note_good_model(model)
                return {"ok": True, "status": {**status, "model": candidate},
                        "result": {"text": text[:600]}}
            if timed_out:
                last = {"ok": False, "status": {**status, "model": candidate},
                        "error": f"Timeout: the model did not answer within {int(timeout)}s"}
            elif index == 0 and len(attempts) > 1 and not collected:
                # First spelling of the id produced nothing; try the prefixed one.
                continue
            try:
                stderr = (proc.stderr.read() if proc.stderr else "") or ""
            except Exception:
                stderr = ""
            if not last.get("error"):
                last = {"ok": False, "status": {**status, "model": candidate},
                        "error": _explain_model_error(stderr.strip() or "no answer")}
        return last

    def run_with_fallback(self, prompt: str, *, models: list[str] | None = None, timeout: float = 45.0) -> dict[str, Any]:
        """Try each verified model in order; dead ids enter cooldown, others just fall through.

        Mirrors StreamCode's rotation: a confirmed-dead id is remembered across
        runs (24h by default), transient failures simply try the next model.
        The pool is ordered so the model most likely to answer is tried first,
        and a winner is remembered for later calls.
        Never raises; returns the last failure when every model fails.
        """
        pool = list(models) if models else self.build_pool()
        if not pool:
            status = self.pool_status()
            return {"ok": False, "status": status, "result": None}
        last: dict[str, Any] = {"ok": False, "status": {"enabled": False, "reason": "model-not-configured", "model": None}, "result": None}
        for model in pool:
            try:
                outcome = self.run(prompt, configured_model=model, timeout=timeout)
            except Exception as exc:
                last = {"ok": False, "status": {"enabled": True, "reason": "verified-zero-cost", "model": model}, "error": f"{exc.__class__.__name__}: {exc}"[:2000]}
                continue
            if outcome.get("ok"):
                self.note_good_model(str(model))
                return outcome
            last = outcome
            try:
                error_text = str(outcome.get("error") or "")
                if _DEAD_RE.search(error_text) or _OPENCODE_TIER_RE.search(error_text):
                    # The free-tier version gate is per-model: on this build
                    # every verified-free model returns it except the ones
                    # still routed through an older path. Without recording it,
                    # rotation re-tried all of them on every single request,
                    # which is why one enhance took 15.7s to fail. Recording
                    # it lets the pool converge on the models that answer.
                    self.add_dead_model(str(model))
            except Exception:
                pass
        return last
