[![Python](https://img.shields.io/badge/Python-3776AB?logo=python&logoColor=fff)](#)
[![Zed](https://img.shields.io/badge/Zed-white?logo=zedindustries&logoColor=084CCF)](https://zed.dev/)
[![ACP](https://img.shields.io/badge/ACP-0.10%20%E2%80%93%201.x-green)](https://agentclientprotocol.com/)
[![VS Code](https://img.shields.io/badge/VS%20Code-Insiders-blue)](#)
[![IntelliJ IDEA](https://img.shields.io/badge/IntelliJIDEA-000000.svg?logo=intellij-idea&logoColor=white)](#)
[![Claude](https://img.shields.io/badge/Claude-D97757?logo=claude&logoColor=fff)](#)
[![Google Gemini](https://img.shields.io/badge/Google%20Gemini-886FBF?logo=googlegemini&logoColor=fff)](#)
[![ChatGPT](https://custom-icon-badges.demolab.com/badge/ChatGPT-74aa9c?logo=openai&logoColor=white)](#)
[![Ollama](https://img.shields.io/badge/Ollama-fff?logo=ollama&logoColor=000)](#)

<div align="center">
<pre>
 █████╗  █████╗ ██████╗
██╔══██╗██╔══██╗██╔══██╗
███████║███████║██████╔╝
██╔══██║██╔══██║██╔══██╗
██║  ██║██║  ██║██║  ██║
╚═╝  ╚═╝╚═╝  ╚═╝╚═╝  ╚═╝
</pre>

**Adaptive Action & Reasoning Agent**

[![Website](https://img.shields.io/badge/website-fischerf.github.io%2Faar-blue?style=flat-square)](https://fischerf.github.io/aar/)
[![Made in the EU](https://img.shields.io/badge/made%20in%20the-EU-003399?style=flat-square)](#)
[![Runs fully local](https://img.shields.io/badge/runs%20fully%20local-Ollama-2ea44f?style=flat-square)](#)
[![No telemetry](https://img.shields.io/badge/telemetry-none-2ea44f?style=flat-square)](#)
[![License](https://img.shields.io/badge/license-Apache%202.0-blue?style=flat-square)](LICENSE)

</div>

A lean, provider-agnostic agent framework with a thin core loop, typed event model, sandboxed tool execution, pluggable transports, and an extension API.

**Made in the EU, open source, no telemetry.** aar collects no usage data. With a local model via Ollama, your
prompts, files and sessions never leave your machine, which makes GDPR-compliant use easy. With a cloud provider,
only what you send to that provider leaves it.

<table width="100%">
  <tr>
    <td width="33%" align="center" valign="top">
      <img src="https://fischerf.github.io/aar/aar.gif" alt="AAR Agent — with CLI/TUI" width="100%" />
      <br/><sub><b>AAR Agent — with CLI/TUI</b></sub>
    </td>
    <td width="33%" align="center" valign="top">
      <img src="https://raw.githubusercontent.com/fischerf/fischerf.github.io/a2f9fc10189fceeeb1a55f990248210bedfb06a8/aar/aar_acp.png" alt="AAR Agent in Zed code editor" width="100%" />
      <br/><sub><b>AAR Agent in Zed code editor</b></sub>
    </td>
    <td width="33%" align="center" valign="top">
      <img src="https://github.com/fischerf/fischerf.github.io/blob/55ef639b72de95e4fb5ba4678016261428cc2ab2/aar/aar_acp_vscode.png" alt="AAR Agent in VSCode" width="100%" />
      <br/><sub><b>AAR Agent in VSCode</b></sub>
    </td>
  </tr>
</table>

## Design goals

- **Thin core loop** — the main execution path is small and readable at a glance
- **Typed event model** — every message, tool call, and result is a typed, serializable event
- **Provider-agnostic** — swap between Anthropic, OpenAI, Ollama, Gemini, or any OpenAI-compatible endpoint without changing agent code
- **Runtime provider switching** — switch between configured providers mid-session with `/model`; conversation history is preserved. `/effort` changes the model's reasoning effort the same way
- **Safe by default** — path restrictions, a best-effort command deny-list (keep `require_approval_for_execute` on), and approval gates built in
- **Modular transports** — the same agent runs from CLI, TUI, web API, or embedded in your code
- **Persistent sessions** — every run is saved as JSONL and resumable
- **Context compaction** — `/compact` (or automatic compaction when the context fills up) summarizes the earlier messages of a long thread so it can go on; ACP editors such as Zed show it as a compaction
- **Observable** — every provider call and tool execution is timed; sessions carry a `trace_id`
- **Cost-aware** — live token and cost tracking with configurable budget limits and visual warnings
- **Cancellable** — cooperative and hard cancellation built in
- **Sub-agents** — opt-in `spawn_agent` tool runs a nested agent from a named config profile; it inherits the parent's sandbox and can never be more capable than its parent
- **Operates Windows programs** — a bundled MCP server (`tools/windows_mcp`) reads windows through UI Automation, clicks, types, reads web pages and paints whole pictures in Paint; a gate file lets the host switch it off ([MCP](docs/mcp.md#bundled-server-windows-desktop-automation))
- **Extensible** — pluggable extension API with three-tier auto-discovery, event hooks, custom tools, and slash-commands

### Operating modes

| Command | Use case | Description |
|---------|----------|-------------|
| `aar run "…"` | Automation / CI | One-shot task — runs to completion and exits; no interaction |
| `aar chat` | Interactive CLI | Conversational loop in the terminal with approval prompts |
| `aar tui` | Interactive TUI | Scrollable Rich interface with live token counters |
| `aar tui --fixed` | Interactive TUI | Full-screen Textual UI with fixed header/footer bars, mouse support |
| `aar serve` | Remote / web | HTTP/SSE web API — use from a browser, curl, or remote agents |
| `aar acp` | IDE integration | [ACP](https://agentclientprotocol.com/) stdio agent for Zed and other ACP-compatible editors |
| `aar acp --http` | Remote ACP | ACP over HTTP/SSE for programmatic or remote ACP clients |
| `aar prompt` | Inspect prompt | Print the fully-assembled system prompt (base + skills + rules) and exit |
| `aar sessions` | List sessions | Show saved session IDs from `session_dir` for use with `--session` |
| `aar tools` | Inspect tools | List registered tools (built-ins + any MCP servers loaded via `--mcp-config`) |

## get Aar for Desktop – when you want a Copilot on your desk

[**Aar Desktop**](https://github.com/fischerf/aar-desktop) puts aar into a small eagle in the corner of the screen,
no terminal needed. Ask in plain words: it opens programs, clicks, types, reads documents and finds photos by what
is in them, and asks before it changes anything. One installer brings aar, its own Python and a Windows desktop
MCP server along and runs locally with Ollama. See the [website](https://fischerf.github.io/aar-desktop/) or
the [releases](https://github.com/fischerf/aar-desktop/releases).

<div align="center">
  <img src="https://fischerf.github.io/aar-desktop/img/en/aar-desktop.gif" alt="Aar Desktop opens Paint and paints a sunset over the sea" width="600" />
</div>

## Installation

> **Note:** `aar-agent` is not published to PyPI (the `aar` package there is someone else's).
> Install a release from GitHub or from source.

### Installing a release

```bash
# Latest release (CLI, TUI, MCP, ACP, all providers)
pip install "aar-agent[all] @ git+https://github.com/fischerf/aar.git@v0.5.8"
```

The wheel and source archive are also attached to each
[GitHub release](https://github.com/fischerf/aar/releases).

### Installing from source

```bash
git clone https://github.com/fischerf/aar.git
cd aar

# Everything at once (CLI,TUI,MCP,ACP,Providers)
pip install ".[all,dev]"

# or Full dev setup
pip install -e ".[all,dev]"

# Verify
aar --help
pytest tests/ -v
```

The `-e` flag creates a live link — editing files under `agent/` is reflected instantly without reinstalling.

## Quick start

Set `ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `GEMINI_API_KEY`, or point `base_url` at a local Ollama instance.

## Usage

```bash
# Type to show help screen
> aar

# Show tui specific help
> aar tui --help

# Full-screen TUI with fixed bars, scrollable body, mouse support (like Claude Code/Codex but using Python)
> aar tui --fixed
> aar tui --fixed --theme decker

# Continous scrolling TUI
> aar tui

# Resume a previous session in TUI
> aar tui --session <session-id>

# Interactive chat (asks before write/execute, file tools restricted to cwd)
> aar chat --provider ollama --model llama3

# Lift the file-tool cwd restriction and load config from a JSON file
> aar chat --no-require-approval --no-restrict-to-cwd --config aar.json

# One-shot task
> aar run "Refactor main.py to use async/await"

# Skip approval prompts for scripted / CI use
> aar run --no-require-approval "Refactor main.py to use async/await"

# Start the HTTP/SSE web server (every request needs "Authorization: Bearer <token>";
# on localhost a token is generated and printed once, a public bind needs --token or $AAR_HTTP_TOKEN)
> aar serve --port 8080
> aar serve --host 0.0.0.0 --port 8080 --token <secret>

# Switch providers mid-session with /model (in chat, tui, or tui --fixed)
> /model gpt4
> /model ollama/llama3
```

### Reasoning effort

Thinking models can reason more or less deeply. Set a default level per profile in `extra`:

```json
{
  "provider": {
    "name": "ollama",
    "model": "qwen4:35b-a3b",
    "extra": {
      "supports_reasoning": true,
      "reasoning_effort": "high"
    }
  }
}
```

and change it during a session with `/effort` in `chat`, `tui`, `tui --fixed` and ACP editors:

```
> /effort
Reasoning effort for ollama/qwen4:35b-a3b: high
Levels: off, low, medium, high, xhigh, max
> /effort xhigh
> /effort default
```

Levels differ per model. For Ollama they come from the model itself (Qwen4 `off … max`, Qwen3.8
`off, low, medium, xhigh`, Gemma 4 `off, on`); Aar sends the level as Ollama's `think` value. For
OpenAI-compatible providers the level is sent as `reasoning_effort`; declare the model's levels in
`extra.reasoning_levels` to have `/effort` check them.

Through `aar acp`, compatible editors also show a per-session **Reasoning effort** selector with
the model's levels ([details](docs/acp.md#reasoning-effort)). Changes apply to the next prompt without modifying the configuration file.

See [Providers — Ollama](docs/providers.md#ollama) for additional Ollama options.

## ACP — IDE integration

`aar acp` starts an [Agent Client Protocol](https://agentclientprotocol.com/) agent that editors
like [Zed](https://zed.dev) connect to over stdio. It advertises session-level model, mode, and
supported reasoning-effort selectors through ACP `configOptions`.

```bash
aar acp              # stdio — for Zed and other ACP-compatible editors
aar acp --http       # HTTP/SSE — for remote or programmatic ACP clients
```

### Zed - local dev

- add to (Linux) `~/.config/zed/settings.json`:
- add to (Windows) `%appdata%\zed\settings.json`:

```json
{
  "agent_servers": {
    "Aar Agent": {
      "type": "custom",
      "command": "aar",
      "args": ["acp"],
      "env": {}
    }
  }
}
```

### VSCode

- Requirements: Install ACP Client for VSCode: [ACP Client](https://marketplace.visualstudio.com/items?itemName=formulahendry.acp-client)

- add to (Linux) `~/.config/Code/User/settings.json`:
- add to (Windows) `%appdata%\Code\User\settings.json`:

```json
    "acp.agents": {
        "Aar Agent": {
       	"command": "aar",
       	"args": [
        		"acp",
        		"--log-level",
        		"DEBUG",
        		"--log-file",
        		"aar.log"
       	],
       	"env": {}
        }
    }
```

See [`docs/acp.md`](docs/acp.md) for the full setup guide, HTTP endpoint reference, and programmatic embedding.

## Sub-agents

Off by default. Declare named profiles in `config.json` and the agent gains a `spawn_agent`
tool that runs one of them as a **nested agent**, returning only its final message:

```json
{
  "subagents": {
    "enabled": true,
    "max_depth": 1,
    "agents": {
      "researcher": {
        "description": "Reads the codebase and answers a question about it",
        "tools": ["read_file", "grep", "find_files"],
        "provider": "qwen3.5",
        "max_steps": 20
      }
    }
  }
}
```

```
> Use spawn_agent with the researcher to find where sessions are persisted,
  then add a retention setting there.
```

The calling model supplies only a profile name and a task — never tools, provider or
paths. The child inherits the parent's entire `safety` block and its approval callback,
its built-ins are intersected with the parent's (a sub-agent is never *more* capable
than the agent that spawned it), and `max_depth` decrements at every level, so at zero
the tool is not registered at all. Extension tools are the exception to that
intersection: an installed extension registers into every sub-agent, so a profile that
wants a narrow surface must name what it keeps in `extension_tools`. The child starts with an empty context, so the task
must be self-contained; its transcript is saved to `session_dir` and the parent's gets a
`SubAgentEvent` with the profile, duration and child session id.

Use it to keep bulky, self-contained work — a codebase survey, an image render, a long
log trawl — out of the main conversation's context. See
[`docs/configuration.md`](docs/configuration.md#sub-agents-spawn_agent) for the full key
reference, and `config/samples/config.json` for ready profiles.

## Extensions

Aar has a pluggable extension system. Extensions are Python modules that expose a `register(api)` entry point and can hook into agent lifecycle events, register custom tools, add slash-commands, and append to the system prompt.

```bash
# Install an extension from PyPI
aar install aar-ext-permission-gate

# List discovered extensions
aar extensions list

# Inspect what an extension registers
aar extensions inspect permission_gate
```

Extensions are auto-discovered from three tiers (later tiers shadow earlier ones by name):

| Priority | Location | Scope |
|----------|----------|-------|
| 1 | `aar_extensions` entry-point group | Global (pip-installed) |
| 2 | `~/.aar/extensions/` | Per-user |
| 3 | `.agent/extensions/` | Per-project |

### First-party extensions

A curated registry of extensions is maintained at [**aar-extensions-registry**](https://github.com/fischerf/aar-extensions-registry):

| Package | Description |
|---------|-------------|
| `aar-ext-permission-gate` | Block dangerous bash commands (rm -rf, sudo, mkfs, etc.) |
| `aar-ext-protected-paths` | Block writes to .env, secrets, credentials, SSH keys |
| `aar-ext-git-checkpoint` | Auto-commit at turn boundaries + rollback tool |
| `aar-ext-mcp-tools` | MCP server tool discovery via the extension API |
| `aar-ext-observability` | Structured metrics and logging per turn |

See [`docs/extensions.md`](docs/extensions.md) for the full developer guide on creating extensions.

## Architecture

```
agent/
├── core/           # Loop, agent, events, session, config, guardrails, tokens, skills
│   └── compaction/ # LLM-based context compaction (opt-in via CompactionConfig)
├── providers/      # LLM API adapters (Anthropic, OpenAI, Ollama, Gemini, Generic) + typed errors
├── tools/          # Tool registry, schema, execution engine, built-in tools — each tool carries prompt metadata
│   └── builtin/    # Filesystem, shell, search, and the opt-in spawn_agent sub-agent tool
├── safety/         # Policy engine, permission manager, sandboxes
├── memory/         # Session persistence (JSONL)
├── extensions/     # Extension API, loader, manager, MCP bridge, observability
│   └── contrib/    # Built-in example extensions (companion)
└── transports/     # CLI, TUI, web, event stream
    ├── acp/        # ACP stdio + HTTP/SSE; per-session model, mode, and reasoning config
    ├── themes/     # Theme models, built-in themes, registry
    ├── tui_utils/  # Shared formatting helpers for TUI transports
    └── tui_widgets/  # Textual widget classes (bars, blocks, input, chat body)
```

See [`docs/architecture.md`](docs/architecture.md) for a detailed walkthrough.

## Requirements

- Python 3.12.2+
- `pydantic >= 2.12.5`
- `httpx >= 0.28.1`
- `typer >= 0.26`
- `rich >= 14.3.4`
- `textual >= 8.2.3` (TUI / fixed TUI)
- `jsonschema >= 4.18`
- Provider SDK as needed: `anthropic`, `openai`, `google-genai`
- ACP transport: `agent-client-protocol >= 0.10, < 1.0`
- MCP bridge: `mcp >= 1.28.1, < 2.0`
- Windows desktop MCP server (optional, `pip install -e ".[windows]"`): `uiautomation >= 2.0.20` — see [MCP](docs/mcp.md#bundled-server-windows-desktop-automation)

### Windows — `bash` and `powershell` tools

The `bash` built-in tool requires **WSL** (Windows Subsystem for Linux). Install it once:

```bash
wsl --install
```

> Not required if you do not enable the `bash` built-in tool.

Without WSL, use the native `powershell` built-in tool (`pwsh` if installed, else the Windows
PowerShell 5.1 that ships with Windows). On a Windows PC without bash, `aar init` enables it
instead of `bash`, and an existing config that enables `bash` gets `powershell` in its place.
It has the same approval, read-only and deny-list handling as `bash`; see
[Configuration — Windows without WSL](docs/configuration.md#windows-without-wsl-powershell).

For strong process isolation, use the built-in `wsl` sandbox mode — it routes all agent shell
commands through a dedicated, disposable Alpine distro instead of your main WSL environment:

```bash
aar init            # creates ~/.aar/distros/ with built-in Alpine profiles
aar sandbox setup   # one-time setup (reads profile + packages from ~/.aar/config.json)
aar sandbox status  # verify Python, Bubblewrap, and socat
```

Point `safety.sandbox.wsl.profile` in `~/.aar/config.json` at one of the profiles in `~/.aar/distros/`
to pre-configure the rootfs URL, packages, repo setup commands, and the system-prompt hint the model sees.
The built-in profiles include `bubblewrap` and `socat` for tools that run nested Linux/WSL2 sandboxes. Packages are installed normally inside WSL by default. If company policy blocks WSL network access, set `host_package_download` to `true` to stage Alpine packages through Windows instead.
Switch distros by changing the `profile` path and running `aar sandbox reset`.

See [Safety — `wsl` sandbox mode](docs/safety.md#wsl--dedicated-wsl2-distro) for full details.

## Documentation

| Document | Contents |
|----------|----------|
| [Configuration](docs/configuration.md) | `AgentConfig` reference, config precedence, approval modes, logging, system prompt, shell, project rules |
| [Tokens & Cost](docs/tokens.md) | Token tracking pipeline, budget enforcement, cost estimation, pricing tables, TUI display |
| [ACP](docs/acp.md) | ACP stdio setup for Zed and other editors, HTTP/SSE mode, programmatic embedding, endpoint reference |
| [Providers](docs/providers.md) | Anthropic, OpenAI, Ollama, Gemini, Generic setup and options |
| [Gemini provider](docs/providers_gemini.md) | Gemini SDK mode, HTTP mode, thinking/reasoning, `extra` key reference |
| [Safety](docs/safety.md) | Deny lists, path restrictions, sandbox modes, approval callbacks |
| [MCP](docs/mcp.md) | MCP host integration — CLI config, programmatic API, transports, annotation-based approvals, bundled Windows desktop server, reference tables |
| [Web API](docs/web-api.md) | HTTP endpoints, SSE streaming, ASGI embedding, per-request safety |
| [Themes & Layout](docs/themes.md) | Built-in themes, custom themes, layout sections, full-screen fixed-bar mode, keyboard shortcut reference |
| [Extensions](docs/extensions.md) | Extension API, creating extensions, event hooks, tools, commands, auto-discovery, publishing to PyPI |
| [Development](docs/development.md) | Programmatic usage, image input, custom tools, events, sessions, cancellation, observability, testing |
| [Architecture](docs/architecture.md) | Component walkthrough, core loop, event flow, provider internals |
| [Agent Loop & Guardrails](docs/agent_loop.md) | Core loop flow diagram, guardrail mechanics, state transitions, config tuning |
| [Tools](docs/tools.md) | Built-in tool reference — grep, find_files, read_file, write_file, edit_file, list_directory, bash, powershell, spawn_agent |
| [Prompting](docs/prompting.md) | System prompt design, provider-specific tips, tool guidance |
| [Image generation & editing](docs/image-generation.md) | Driving the qwen-image sidecar from `aar run` / `chat` / `tui` — generate, edit, transparency (checking and cleaning alpha), GPU sharing with the chat model, troubleshooting |
| [Sprite sheet workflow](docs/sprite-sheet-workflow.md) | Recipe — generate a transparent sprite sheet with the qwen-image sub-agent and build a game around it; two-GPU pinning, timeouts |

---

## Author

**Florian Fischer** — [Discord](https://discord.gg/xYJNHJV7Bh)

## License

Apache License 2.0
