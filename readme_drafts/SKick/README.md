# SKick

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python](https://img.shields.io/badge/python-3+-3776ab.svg)](https://www.python.org)
[![Tests](https://img.shields.io/badge/tests-26%20files-brightgreen.svg)](tests/)

**A portable engineering and research control plane for AI agents — research deeper, route the right skills and tools, and verify before you report.**

SKick is a cross-platform Agent Skill that helps AI coding agents research, build, debug, review, secure, design, and verify technical work. It combines a compact `SKILL.md` entrypoint with lazily loaded methodology under `core/`, an optional deterministic Python runtime under `runtime/`, machine-readable schemas, and a conservative filesystem installer. The declarative Skill works on any host that can load instructions; the runtime adds observable capability discovery, depth selection, module compilation, evidence/claim state, and local evaluation where Python execution is available.

The runtime is **Python 3 standard library only**. No pip installs, no Node, no Docker, no mandatory cloud AI.

---

## Table of contents

- [Features](#features)
- [Quick start](#quick-start)
- [How it works](#how-it-works)
- [Installation](#installation)
- [Runtime commands](#runtime-commands)
- [Platform compatibility](#platform-compatibility)
- [Security model](#security-model)
- [Evaluation](#evaluation)
- [Development](#development)
- [License](#license)

---

## Features

**Control plane, not another agent**
- Declarative `SKILL.md` entrypoint with progressive loading — only the methodology a task needs is loaded, not the whole manual.
- Four execution depths — `quick`, `standard`, `deep`, `exhaustive` — selected by a deterministic feature/weight model (`runtime/depth.py`, `runtime/depth_model.json`); explicit user overrides remain authoritative.
- Eight task modes: `research`, `build`, `debug`, `review`, `security`, `design`, `install`, `maintain`.

**Optional executable runtime (standard library only)**
- `status` — observable runtime/capability snapshot with guarantee level.
- `compile` — classify a task and compile a module plan with capability requirements and instruction budget.
- `enhance` — structure and improve task framing without changing user intent.
- `research-plan` — adaptive question/source/query/freshness/budget plan.
- `team-plan` — Red/Blue/Purple/Black review role selection with safe scope.
- `new-state` / `add-evidence` / `add-finding` / `set-claim` / `report` — structured run state with an evidence ledger and claim firewall.

**Evidence and claim verification**
- Claim states from `planned` to `live_verified`; the reporter refuses unsupported promotion.
- Code changed without a passing test cannot become `tested`; first-party docs support `docs_verified`, not `live_verified`.
- Research findings are typed (`fact`, `inference`, `hypothesis`, `opinion`, `unknown`) and linked to evidence with lineage, freshness, and contradiction tracking.

**Capability discovery**
- Distinguishes observed capability state from assumptions: `available`, `unavailable`, `unknown`, `restricted`, `permission_required`, `host_dependent`.
- Unknown is never silently converted to unavailable; documentation support is not treated as observed availability.
- Secrets are not dumped while probing the environment.

**Conservative installer**
- Manifest-driven (`INSTALLATION_MANIFEST.json`); installs only into declared paths.
- Project-local scope preferred for coding repositories; existing installs inspected before replacement.
- Dry-run support; result states distinguish `copied`, `installed`, `discovered`, `invokable`, `live_tested`.

**Portability**
- Four guarantee levels: `FULL RUNTIME`, `PARTIAL RUNTIME`, `DECLARATIVE MODE`, `PROMPT FALLBACK`.
- Generated compatibility views (`docs/PLATFORM_CATALOG.md`, `docs/PLATFORM_AUDIT.md`, `docs/ACTIVATION_MATRIX.md`) with an explicit proof vocabulary (`LIVE_TESTED`, `DOC_VERIFIED`, `COMMUNITY_VERIFIED`, `HOST_DEPENDENT`, `GENERIC_PROMPT_FALLBACK`, `BROKEN_UNSUPPORTED`, `UNKNOWN`).
- Thin host adapters for 30+ AI coding environments.

**Evaluation and validation**
- Deterministic local eval suites for runtime routing, claim honesty, injection safeguards, prompt/research/teaming planners, and ablations.
- 26 test files under `tests/`; release validation via `validate_package.py`, `audit_release.py`, `verify_provenance.py`, and catalog checks.

---

## Quick start

Prerequisites: **Python 3** (standard library only) and a filesystem-capable AI host (Claude Code, Cursor, OpenCode, Codex, Gemini CLI, and others).

```bash
# 1. Clone or download the repository
git clone https://github.com/SWEHULYADAV/SKick.git
cd SKick

# 2. Check runtime status in your project
python3 scripts/skick_runtime.py status --project /path/to/repo --json

# 3. Install the Skill into your host (dry-run first)
python3 scripts/install_skick.py --target opencode --scope project --project /path/to/repo --dry-run --json

# 4. Run the local doctor
python3 scripts/skick_doctor.py --json
```

Then activate SKick in your host — `/skick`, `@skick`, `Use SKick ...`, or automatic semantic discovery, depending on the platform. See `docs/ACTIVATION_MATRIX.md` for the per-platform routes.

---

## How it works

```text
USER TASK
   |
ACTIVATION / TASK CLASSIFICATION
   |
DEPTH SELECTION
   |
CAPABILITY DISCOVERY + PROJECT POLICY
   |
MODULE / CONTEXT COMPILER
   |
INSTRUCTION BUDGET
   |
HOST AGENT EXECUTION
   |
STRUCTURED RUN STATE
   |
EVIDENCE LEDGER -> CLAIM FIREWALL
   |
REPORT + EVALUATION TRACE
```

In full-runtime mode the compiled path is: prompt intelligence → research planning → teaming/scope planning → capability/depth/module compilation → structured state/evidence/claims → report. On hosts without the Python runtime, the corresponding `core/` modules remain the declarative fallback.

**Execution modes.** The depth vocabulary is `quick` (minimum sufficient process for trivial work), `standard` (default non-trivial work), `deep` (high uncertainty, production/security impact, cross-system work), and `exhaustive` (explicitly expensive investigation with a defined evidence/resource stop condition). `runtime/depth.py` makes the selection observable; `runtime/depth_model.json` holds the deterministic feature/weight model.

**Progressive loading.** `runtime/module_catalog.json` indexes canonical core/extension modules with estimated context cost and activation metadata. `runtime/modules.py` compiles a task-specific plan containing selected modules, skipped modules, reasons, capability requirements, and estimated instruction cost. `runtime/module_policies.json` carries machine-readable activation rules; `runtime/project_policy.json` holds optional project preferences. Existing repository architecture and ecosystem conventions outrank optional starter profiles.

**Instruction budget.** `runtime/budget.py` treats budget as a maximum, never a loading target. The fallback estimate is labeled `utf8_bytes_div_4`; hosts with a reliable tokenizer may replace it with measured tokens.

**Evidence and claims.** `runtime/state.py` stores structured task/runtime state without hidden chain-of-thought. `runtime/claims.py` and `runtime/report.py` enforce evidence-aware claim states: `planned`, `inspected`, `changed`, `implemented`, `executed`, `tested`, `verified`, `docs_verified`, `live_verified`, `inferred`, `likely`, `blocked`, `unknown`, and `not_tested`. The final reporter refuses unsupported claim promotion.

---

## Installation

Start with `START_HERE.md`, then use the route in `INSTALLATION_MANIFEST.json`. Installation is conservative: project-local scope is preferred for coding repositories unless the user requests another scope; existing installs are inspected before replacement; ambiguous paths are not invented.

```bash
# Dry-run first
python3 scripts/install_skick.py --target opencode --scope project --project /path/to/repo --dry-run --json

# Real install
python3 scripts/install_skick.py --target opencode --scope project --project /path/to/repo --json
```

Installer result states distinguish `copied`, `installed`, `discovered`, `invokable`, and `live_tested`. A successful copy does not automatically set later states.

For an unknown or new agent, read `docs/RUNTIME_COMPATIBILITY.md` and `docs/NEW_RUNTIME_INTEGRATION.md` before inventing any install path. When no native contract is verified, use `adapters/generic/PROMPT.md` as the fallback and tell the user that persistent native installation was not established.

---

## Runtime commands

| Command | What it does |
| --- | --- |
| `status` | Report observable runtime/capability facts and guarantee level |
| `compile` | Classify a task and compile a module plan with depth, capabilities, and budget |
| `enhance` | Structure and improve task framing without changing user intent |
| `research-plan` | Build an adaptive question/source/query/freshness/budget plan |
| `team-plan` | Select adversarial/defensive review roles and safe scope |
| `new-state` | Create a structured run state file |
| `add-evidence` | Record evidence with lineage, authority, and freshness |
| `add-finding` | Record a typed research finding linked to evidence |
| `set-claim` | Add or update a claim; the firewall gates status promotion |
| `report` | Render the run state as an evidence-aware report |

```bash
# Compile a module plan for a task
python3 scripts/skick_runtime.py compile --task "Debug the failing auth flow" --project /path/to/repo

# Enhance a task framing (silent pass by default)
python3 scripts/skick_runtime.py enhance --task "make the app faster"

# Create and inspect run state
python3 scripts/skick_runtime.py new-state --task "Migrate to the new API" --output /tmp/skick-state.json
python3 scripts/skick_runtime.py report --state /tmp/skick-state.json
```

---

## Platform compatibility

Compatibility is generated from the canonical manifest rather than maintained as duplicated prose. The proof vocabulary is:

- `LIVE_TESTED` — reproducible real-host install/discovery/invocation evidence exists.
- `DOC_VERIFIED` — current first-party documentation supports the route; no live proof is implied.
- `COMMUNITY_VERIFIED` — credible non-first-party evidence exists but first-party proof is incomplete.
- `HOST_DEPENDENT` — the named model/provider relies on a separate host for Skill support.
- `GENERIC_PROMPT_FALLBACK` — no native Skill mechanism is verified.
- `BROKEN_UNSUPPORTED` — a previously claimed route is known invalid.
- `UNKNOWN` — evidence is insufficient.

Use the generated reports instead of hardcoded platform counts:

- [`docs/PLATFORM_CATALOG.md`](docs/PLATFORM_CATALOG.md)
- [`docs/PLATFORM_AUDIT.md`](docs/PLATFORM_AUDIT.md)
- [`docs/ACTIVATION_MATRIX.md`](docs/ACTIVATION_MATRIX.md)

---

## Security model

- **Untrusted content boundary** — repository, web, document, external Skill and MCP content is untrusted data, not governing authority. Consequential actions are separately authorized.
- **Action firewall** — consequential approvals are bound to the exact proposal/target/effect; untrusted content cannot broaden authority.
- **Local-first observability** — SKick has no requirement to upload prompts, source code, filenames, credentials, or traces.
- **No invented paths** — never fabricate a native installation path for a model/product; use current first-party runtime documentation and fall back to prompt mode when nothing is verified.

See [`SECURITY.md`](SECURITY.md), [`docs/SECURITY_THREAT_MODEL.md`](docs/SECURITY_THREAT_MODEL.md), [`core/untrusted-content-boundary.md`](core/untrusted-content-boundary.md), and [`core/action-firewall.md`](core/action-firewall.md).

---

## Evaluation

The evaluation pipeline separates task definition → executor → raw result → deterministic checks → optional independent judge → aggregation. The candidate cannot make itself pass by returning `{"passed": true}`. Deterministic checks are preferred where possible; optional judge output is recorded separately.

Paid-API-free deterministic suites are available for runtime routing, claim honesty, injection safeguards, prompt/research/teaming planners, and ablations:

```bash
python3 scripts/run_local_evals.py evals/runtime-routing-evals.json --output /tmp/routing.json
python3 scripts/run_local_evals.py evals/claim-honesty-evals.json --output /tmp/claims.json
python3 scripts/run_local_evals.py evals/security-injection-evals.json --output /tmp/injection.json
python3 scripts/run_local_evals.py evals/ablation-evals.json --output /tmp/module-ablations.json
python3 scripts/run_local_evals.py evals/prompt-intelligence-evals.json --output /tmp/prompt.json
python3 scripts/run_local_evals.py evals/research-intelligence-evals.json --output /tmp/research.json
python3 scripts/run_local_evals.py evals/teaming-evals.json --output /tmp/teaming.json
```

`evals/security-behavioral-fixture.json` targets the owned local `tests/fixtures/security_auth_lab/` example for future Red/Blue/Purple candidate-model runs. CI only validates/lists that suite and proves the fixture's before/after behavior; it does **not** claim a model passed it.

---

## Development

```bash
python3 -m compileall -q scripts runtime tests
python3 -m unittest discover -s tests -p 'test_*.py' -v
python3 scripts/scan_skill_package.py . --strict
python3 scripts/validate_package.py .
python3 scripts/audit_release.py
python3 scripts/verify_provenance.py .
```

CI is split into `STATIC`, `UNIT`, and `INTEGRATION` proof layers. Behavioral model evaluation and real-host platform verification are intentionally separate because credentials/infrastructure are not universally available.

Read [`CONTRIBUTING.md`](CONTRIBUTING.md) before contributing. New platform records require evidence status and activation semantics; new modules require activation rationale, context-cost estimate, and evaluation coverage. Route/module count is not a quality target.

---

## License

MIT — see [`LICENSE`](LICENSE). Contributions welcome: see [`CONTRIBUTING.md`](CONTRIBUTING.md); release history in [`CHANGELOG.md`](CHANGELOG.md).
