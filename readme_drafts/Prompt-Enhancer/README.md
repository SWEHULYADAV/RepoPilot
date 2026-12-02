# Prompt-Enhancer (ContextForge)

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Platform](https://img.shields.io/badge/platform-VS%20Code-0078d6.svg)](https://code.visualstudio.com)
[![Language](https://img.shields.io/badge/language-TypeScript-3178c6.svg)](https://www.typescriptlang.org)

**Transform rough, informal ideas into structured, context-rich prompts for AI coding agents — without leaving VS Code.**

ContextForge is a VS Code extension that takes a vague prompt (e.g. "build me a login page") and refines it into a detailed, developer-grade task. It scans your workspace, queries the web via a local SearXNG instance for up-to-date documentation, and uses an LLM to craft the perfect prompt. The result is automatically injected into the instruction files used by your favorite AI assistants.

---

## Table of contents

- [Features](#features)
- [Quick start](#quick-start)
- [How it works](#how-it-works)
- [Supported agents](#supported-agents)
- [Supported LLM providers](#supported-llm-providers)
- [Commands](#commands)
- [Configuration](#configuration)
- [Privacy and security](#privacy-and-security)
- [Backup and rollback](#backup-and-rollback)
- [Project layout](#project-layout)
- [Limitations](#limitations)
- [License](#license)

---

## Features

**Prompt refinement pipeline**
- Converts basic user intents into structured, developer-grade tasks with assumptions, step-by-step logic, and file references.
- Detects ambiguous prompts and asks up to 3 clarification questions before refining.
- Streams the refined prompt token-by-token in the refiner panel.

**Workspace context injection**
- Scans the workspace root for important files (`package.json`, `tsconfig.json`, `pyproject.toml`, `Cargo.toml`, `go.mod`, `Dockerfile`, etc.).
- Extracts top-level directory structure and key dependencies.
- Includes recent git activity (last 5 commits, uncommitted changes, staged changes).
- Reads project-specific rules from `.contextforge/rules.md`.

**Live web search (SearXNG)**
- Generates 3 targeted search queries from the user prompt via the LLM.
- Fetches results from a local SearXNG instance to ground the prompt in current documentation.
- Deduplicates results by URL and includes titles and snippets.

**Agent instruction sync**
- Injects the refined prompt into agent instruction files using `<!-- contextforge:start/end -->` markers.
- Never overwrites manual rules — only the marked section is replaced.
- Creates automatic backups before every write.

**Auto-sync on file save**
- Watches workspace file saves, creates, and deletes.
- Debounced (default 30 s) so it syncs once after a burst of changes, not on every keystroke.
- Silently updates agent files in the background with a status bar indicator.

**Multiple interaction modes**
- **Prompt Refiner panel** — full webview with streaming output, provider config, and search evidence.
- **Refine Selected Text** — select text in an editor, run the command, get the enhanced prompt on the clipboard.
- **Refine Clipboard** — refine whatever is on the clipboard.
- **Insert at Cursor** — refine and insert the result directly at the cursor position.
- **Enhance Selection In-Place** — floating wand button (CodeLens) above selected text; replaces the selection with the refined prompt.
- **@contextforge chat participant** — use directly in VS Code's native chat.

**Provider management**
- Supports Gemini, Anthropic, Groq (OpenAI-compatible), and generic HTTP providers.
- API keys stored in VS Code's encrypted `SecretStorage`.
- Export/import provider configuration as JSON.
- Health check with specific error detection (invalid key, rate limit, timeout, invalid URL).

**MCP server (experimental)**
- Start a local MCP server for integration with external AI tools.

---

## Quick start

Prerequisites: **VS Code 1.90+**, **Node.js 18+**, and an **API key** for a supported LLM provider. A local **SearXNG** instance is recommended for web search.

### Install from source

```bash
git clone https://github.com/SWEHULYADAV/Prompt-Enhancer.git
cd Prompt-Enhancer
npm install
npm run compile
```

Open the folder in VS Code and press `F5` to launch the Extension Development Host.

### Install the pre-built extension

```bash
code --install-extension contextforge-0.1.0.vsix
```

### Configure the LLM provider

1. Open the VS Code Command Palette (`Ctrl+Shift+P` / `Cmd+Shift+P`).
2. Run `ContextForge: Configure Provider`.
3. Select your provider and enter the API key.

### Configure SearXNG (optional but recommended)

1. Install and run a local SearXNG instance (any method — Docker, pip, etc.).
2. Ensure JSON output is enabled in SearXNG's `settings.yml` (`search.formats` must include `json`).
3. Verify: visit `http://localhost:8080/search?q=test&format=json` in a browser.
4. In VS Code Settings, set `ContextForge SearXNG Base URL` (default: `http://localhost:8080`).

### Refine your first prompt

1. Select some text in an editor, or copy a rough prompt to the clipboard.
2. Run `ContextForge: Refine Selected Text` or `ContextForge: Refine Clipboard` from the Command Palette.
3. The enhanced prompt is copied to your clipboard — paste it into your AI assistant of choice.

---

## How it works

The refinement pipeline runs in stages:

1. **Provider check** — verifies the selected LLM provider has a valid API key.
2. **Workspace scan** — indexes the workspace root for important files, directory structure, dependencies, and git activity.
3. **SearXNG health check** — confirms the local search instance is reachable and returns JSON.
4. **Search planning** — the LLM generates 3 specific search queries based on the user prompt.
5. **Web search** — queries SearXNG and collects deduplicated results as evidence.
6. **Ambiguity detection** — the LLM reviews the prompt against workspace context; if unclear, up to 3 clarification questions are asked via VS Code input boxes.
7. **Prompt refinement** — the LLM rewrites the prompt with full context, search evidence, and clarification answers.
8. **Context save** — the refined prompt and workspace summary are stored per-workspace for auto-sync.

---

## Supported agents

ContextForge syncs context to the following agent instruction files:

| Agent | File |
| --- | --- |
| Codex / General | `AGENTS.md` |
| Claude Code | `CLAUDE.md` |
| Gemini | `GEMINI.md` |
| GitHub Copilot | `.github/copilot-instructions.md` |
| Cursor | `.cursor/rules/contextforge.mdc` |
| Continue | `.continue/rules/contextforge.md` |
| Google Antigravity | `.agents/rules/contextforge.md` |

Kilo Code is intentionally skipped to prevent JSON config corruption.

---

## Supported LLM providers

| Provider | Type | Default model |
| --- | --- | --- |
| Gemini | Native | `gemini-1.5-pro` |
| Anthropic | Native | `claude-3-5-sonnet-20240620` |
| Groq | OpenAI-compatible | `llama3-70b-8192` |
| Generic HTTP | Custom | User-defined |

The generic HTTP provider supports custom headers, body templates, and response path extraction for any REST API.

---

## Commands

| Command | Description |
| --- | --- |
| `ContextForge: Open Prompt Refiner` | Open the full refiner panel |
| `ContextForge: Refine Selected Text` | Refine the current editor selection |
| `ContextForge: Refine Clipboard Prompt` | Refine the clipboard contents |
| `ContextForge: Insert Enhanced Prompt at Cursor` | Refine and insert at cursor |
| `ContextForge: Save Last Enhanced Prompt` | Save the last refined prompt to a file |
| `ContextForge: Analyze Workspace` | Scan and display workspace context |
| `ContextForge: Configure SearXNG` | Open SearXNG settings |
| `ContextForge: Edit Project Rules` | Edit `.contextforge/rules.md` |
| `ContextForge: Configure Provider` | Set up LLM provider and API key |
| `ContextForge: Sync Agent Instruction Files` | Manually sync context to agent files |
| `ContextForge: Start Local MCP Server` | Start the MCP server |
| `ContextForge: Stop Local MCP Server` | Stop the MCP server |
| `ContextForge: Rollback Last Agent Sync` | Restore agent files from backup |
| `ContextForge: Export Provider Config` | Export provider config as JSON |
| `ContextForge: Import Provider Config` | Import provider config from JSON |
| `ContextForge: Enhance Selected Text In-Place` | Replace selection with refined prompt |

---

## Configuration

| Setting | Default | Description |
| --- | --- | --- |
| `contextforge.provider` | `gemini` | LLM provider (`gemini`, `anthropic`, `groq`, `openai-compatible`, `generic-http`) |
| `contextforge.groq.baseUrl` | `https://api.groq.com/openai/v1` | Groq API base URL |
| `contextforge.groq.model` | `llama3-70b-8192` | Groq model |
| `contextforge.gemini.model` | `gemini-1.5-pro` | Gemini model |
| `contextforge.searxng.baseUrl` | `http://localhost:8080` | SearXNG instance URL |
| `contextforge.autoSync.enabled` | `true` | Auto-sync on file save |
| `contextforge.autoSync.delaySeconds` | `30` | Debounce delay after file changes (5–300 s) |
| `contextforge.floatingButton.enabled` | `true` | Show the floating enhance button above selections |

---

## Privacy and security

- **No telemetry** — the extension does not track usage.
- **Secure key storage** — API keys are stored in VS Code's encrypted `SecretStorage`, never in plain text.
- **Local first** — workspace paths and SearXNG queries never leave your machine (except to your chosen LLM provider).
- **SSRF protection** — SearXNG URL validation blocks internal network addresses (except localhost).
- **Diagnostics redaction** — error messages automatically redact API keys and tokens.

---

## Backup and rollback

ContextForge uses a non-destructive sync mechanism. Before writing to any existing agent file, it creates a backup at `<file>.contextforge.backup`.

To undo a sync:

1. Open the Command Palette.
2. Run `ContextForge: Rollback Last Agent Sync`.
3. Original files are instantly restored from backups.

---

## Project layout

```
Prompt-Enhancer/
├── package.json              # Extension manifest
├── tsconfig.json
├── src/
│   ├── extension.ts          # Entry point, command registration
│   ├── promptPipeline.ts     # Refinement pipeline orchestration
│   ├── providers.ts          # LLM provider implementations
│   ├── workspace.ts          # Workspace indexing and git context
│   ├── searxng.ts            # SearXNG client
│   ├── agentSync.ts          # Agent file sync with markers
│   ├── autoSync.ts           # File watcher with debounce
│   ├── chatParticipant.ts    # @contextforge chat participant
│   ├── floatingAction.ts     # CodeLens floating enhance button
│   ├── contextStore.ts       # Per-workspace context storage
│   ├── providerConfig.ts     # Provider config management
│   ├── mcp.ts                # MCP server (experimental)
│   ├── webview.ts            # Refiner panel and sidebar UI
│   ├── types.ts              # Shared type definitions
│   └── utils.ts              # Error mapping and redaction
├── resources/
│   └── icon.svg
└── contextforge-0.1.0.vsix  # Pre-built extension package
```

---

## Limitations

- Workspace scanning parses only the top level of directories to respect token limits.
- The MCP server is experimental and not fully implemented.
- SearXNG must be installed separately; the extension does not bundle it.
- The extension uses a placeholder publisher ID (`contextforge-team`) and is not yet published to the VS Code Marketplace.

---

## License

MIT — see `LICENSE`.
