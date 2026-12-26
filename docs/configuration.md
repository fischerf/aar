# Configuration

Aar is configured via `AgentConfig` — either in code or through a JSON config file.

## AgentConfig reference

```python
from agent import AgentConfig, GuardrailsConfig, ProviderConfig, SafetyConfig, ToolConfig
from agent.core.config import PowerShellToolConfig, SandboxConfig, TUIConfig

config = AgentConfig(
    provider=ProviderConfig(
        name="anthropic",                          # "anthropic" | "openai" | "ollama" | "gemini" | "generic"
        model="claude-sonnet-4-6",
        api_key="...",                             # or set via env var
        max_tokens=4096,
        temperature=0.0,
        context_window=None,                       # override AgentConfig.context_window per provider
        token_budget=None,                         # override AgentConfig.token_budget per provider
        cost_limit=None,                           # override AgentConfig.cost_limit per provider
        response_format="",                        # "" | "json" | "json_schema"
        json_schema={},                            # schema when response_format="json_schema"
    ),
    providers={                                    # named provider profiles for runtime switching
        "claude": ProviderConfig(name="anthropic", model="claude-sonnet-4-6"),
        "gpt4": ProviderConfig(name="openai", model="gpt-4o"),
    },
    tools=ToolConfig(
        enabled_builtins=["read_file", "write_file", "edit_file", "list_directory", "bash", "grep", "find_files"],
                                                   # default: "powershell" instead of "bash" on a Windows PC without bash
        bash_default_timeout=120,                  # default seconds when the model omits `timeout` on a bash / powershell call
        command_timeout=300,                       # hard outer per-tool execution limit in seconds; 0 = no limit
        max_output_chars=50_000,                   # longer tool results keep their start and end
        max_command_output_chars=16_000,           # lower limit for bash / powershell / acp_terminal output; 0 = only max_output_chars
        keep_recent_images=None,                   # tool-result images (e.g. MCP screenshots): None = keep until compaction, N = only the N most recent, 0 = none sent (docs/mcp.md#images)
        max_image_bytes=3_750_000,                 # bigger tool images are dropped with a note
        powershell=PowerShellToolConfig(           # the native Windows shell tool (see docs/tools.md#powershell)
            executable="auto",                     # "auto" = pwsh if on PATH, else powershell.exe (Windows only); or a name / path
            fallback_for_bash=True,                # Windows without bash: register powershell in place of an enabled bash
        ),
    ),
    safety=SafetyConfig(
        read_only=False,                           # block all writes
        require_approval_for_writes=True,          # ask before every write
        require_approval_for_execute=True,         # ask before every shell command
        denied_paths=["**/.env", "**/*.key"],      # glob patterns (see docs/safety.md for defaults)
        denied_commands=None,                      # None = policy defaults; a list replaces them (see docs/safety.md#command-deny-list)
        denied_command_patterns=None,              # None = policy defaults (curl|sh, fork bomb); [] disables the regex deny-list
        denied_powershell_patterns=None,           # powershell tool only: None = defaults (Remove-Item -Recurse C:\, Format-Volume, …); [] disables
        allowed_paths=["<cwd>/**"],                # hard path boundary; <cwd> expands to Path.cwd() at startup
                                                   # empty list = allow all non-denied paths
                                                   # discovered skill dirs are auto-added as read-only
                                                   # (see docs/safety.md#read_only_paths-and-skills)
        sandbox=SandboxConfig(                     # see docs/safety.md for all modes and per-mode options
            mode="local",                          # "local" | "linux" | "windows" | "wsl" | "auto"
            env_denylist_patterns=None,            # None = strip *_API_KEY / *_TOKEN / *SECRET* / AWS_* etc. in every mode
        ),
        acp_approval_timeout=0.0,                  # seconds the ACP client has to respond to a permission request; 0.0 = wait indefinitely
    ),
    guardrails=GuardrailsConfig(
        max_tokens_recoveries=2,                   # retry after output truncation (0 = disabled)
        max_repeated_tool_steps=3,                 # stop after N identical tool-call patterns
        max_premature_end_recoveries=2,            # re-prompt the model when it stops with empty content while recent tool results contain errors
        reserve_tokens=512,                        # budget proximity threshold
        reserve_cost_fraction=0.1,                 # cost proximity fraction
        bash_failure_threshold=2,                  # consecutive bash/powershell failures before nudging the model toward `acp_terminal` (ACP only)
        read_only_loop_threshold=8,                # consecutive read-only tool calls before nudging the model to act
    ),
    compaction=CompactionConfig(                   # opt-in LLM-based context compaction
        enabled=False,                             # True triggers an extra LLM summarisation call when context fills up
        reserve_tokens=16_384,                     # tokens reserved for the next response
        keep_recent_tokens=20_000,                 # tokens of recent context to preserve verbatim
        summarize_in_conversation=False,           # True asks for the summary inside the running conversation (reuses the server's prompt cache)
        truncate_old_results=False,                # True truncates large tool outputs in older messages; breaks the prompt/KV cache each step
        truncate_keep_recent=6,                    # number of recent tool results never truncated
        truncate_max_chars=500,                    # cap on truncated output length
    ),
    trust_project_extensions=False,                # True executes .agent/extensions/*.py from the CWD without prompting
    disabled_extensions=[],                        # installed extensions not to load (also $AAR_DISABLED_EXTENSIONS)
    skills_dirs=[],                                # extra directories searched for skill bundles
    skills_enabled=True,                           # set False to disable skill auto-discovery (see docs/development.md)
    max_steps=50,
    max_retries=3,                                 # provider request retry attempts for transient errors
    max_rate_limit_retries=5,                      # separate retry budget for rate-limit errors (longer delays)
    timeout=0.0,                                   # wall-clock limit in seconds for the whole run; 0.0 = no limit
    streaming=False,                               # use token-level streaming when supported
    context_window=0,                              # model context limit in tokens; 0 = no management
    context_strategy="sliding_window",             # "sliding_window" | "compact" | "summarize" | "none"
    system_prompt="You are a helpful assistant.",
    tui=TUIConfig(
        theme="default",                               # "default" | "contrast" | "decker" | "sleek" or custom name
        layout={},                                     # section visibility (see docs/themes.md)
    ),
    token_budget=0,                                # max total tokens per run; 0 = unlimited
    cost_limit=0.0,                                # max USD cost per run; 0.0 = unlimited
    token_warning_threshold=0.8,                   # TUI warning at 80% of budget
    cost_warning_threshold=0.8,                    # TUI warning at 80% of cost limit
    session_dir=".agent/sessions",
    project_rules_dir=".agent",                    # project rules folder (see below)
    log_level="WARNING",                           # DEBUG | INFO | WARNING | ERROR | CRITICAL
    log_file=None,                                 # opt-in file logging path (append mode)
)
```

### Named provider profiles (`providers`)

The `providers` dict lets you pre-configure multiple LLM providers and switch between them at runtime with `/model <key>`. Each entry is a full `ProviderConfig` — API keys, temperature, max_tokens, and provider-specific `extra` settings are all per-profile.

The `provider` field selects the active profile:
- **String** — key into `providers` (e.g. `"provider": "claude"`)
- **Inline object** — a `ProviderConfig` dict (backward compatible with existing configs)

See [Providers — Runtime provider switching](providers.md#runtime-provider-switching) for usage details.

#### Per-provider runtime overrides

`ProviderConfig` accepts three optional override fields that take effect when that provider is active:

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `context_window` | `int \| null` | `null` | Model context limit in tokens; overrides global `context_window` |
| `token_budget` | `int \| null` | `null` | Max total tokens per run; overrides global `token_budget` |
| `cost_limit` | `float \| null` | `null` | Max USD cost per run; overrides global `cost_limit` |

When `null` (the default), the global `AgentConfig` value is used. Set to `0` explicitly to disable budgets for local/free models.

This lets you configure context windows and cost limits per model — a 32k Ollama model doesn't need a 200k sliding window, and a free local model doesn't need a $5 cost cap.

## Timeouts

Aar has several independent timeouts that operate at different layers. They interact — setting one without considering the others can cause confusing failures.

### Timeout map

| Setting | Layer | Provider | Default | What it controls |
|---------|-------|----------|---------|-----------------|
| `provider.extra.read_timeout` | HTTP read | Ollama | `null` (unlimited) | Max seconds to wait for the next byte while streaming; `null` = no cap |
| `provider.extra.timeout` | HTTP request | Anthropic, OpenAI, Generic | SDK default / `60` s | Whole-request timeout passed to the provider SDK or httpx client |
| `tools.bash_default_timeout` | Tool executor | bash | `120` s | Default seconds used when the model invokes `bash` without an explicit `timeout` argument. `command_timeout` is the hard outer cap regardless. |
| `tools.command_timeout` | Tool executor | all | `300` s | Max wall-clock seconds **any** single tool call may run; `0` = no outer guard. Also the hard cap clamped onto the model-supplied `bash(timeout=…)` argument, and published as `maximum` in the tool schema. |
| `ToolSpec.timeout_s` | Tool executor | all | `None` | Per-tool override of `command_timeout`, set in code by the tool's author. For work that legitimately runs for minutes (an image render, a sub-agent) — so one slow tool doesn't force the cap up for every tool. |
| `safety.acp_approval_timeout` | ACP transport | all | `0.0` (unlimited) | Seconds the ACP client has to respond to a permission approval request |
| `timeout` | Agent loop | all | `0.0` (unlimited) | Total wall-clock limit for a whole `Agent.run()` call |

### Per-provider details

| Provider | Knob | Default | Notes |
|----------|------|---------|-------|
| **Ollama** | `extra.read_timeout` | `null` | Controls the streaming read phase only. `null` is strongly recommended for local models — response generation can take many minutes. |
| **Anthropic** | `extra.timeout` | `null` → SDK default (600 s) | Passed directly to `AsyncAnthropic(timeout=...)`. `null` uses the SDK's own default. |
| **Anthropic** | `extra.prompt_caching` | `false` | Enable [prompt caching](providers.md#prompt-caching) to cut repeated system-prompt costs by ~90% on turns 2+. |
| **OpenAI** | `extra.timeout` | `null` → SDK default (600 s) | Passed directly to `AsyncOpenAI(timeout=...)`. `null` uses the SDK's own default. |
| **Gemini** | `extra.timeout` | `120.0` s | Passed to `httpx.Timeout(timeout, connect=10.0)` (HTTP mode) or SDK client (SDK mode). Increase for Pro with large thinking budgets. |
| **Generic** | `extra.timeout` | `60.0` s | Passed to `httpx.Timeout(timeout, connect=10.0)`. Covers the full round-trip. Increase for slow proxies. |

### How they interact

```
Agent.run() wall-clock limit  (timeout)
  └─ each loop step
       ├─ provider call  ─── provider-level timeout (read_timeout / extra.timeout)
       └─ tool execution ─── command_timeout caps a single bash/shell invocation
            └─ if ACP     ─── acp_approval_timeout caps the human-approval round-trip
```

Key rules:

- **Provider timeout must be ≥ the longest single model response you expect.** Large local models on slow hardware can need 3–10 minutes per step. `null` (unlimited) is the safe default for Ollama and for Anthropic/OpenAI (they have their own 600 s SDK default which is usually sufficient).
- **`command_timeout` must be ≥ the longest *tool call*, not just the longest shell command.** It wraps every handler, extension tools included — an extension with its own 900 s request timeout is still cancelled at 300 s unless it declares `timeout_s`. Build steps, test suites and long compilations need a generous value (120–300 s). `0` disables the executor's outer guard; the `bash` tool still clamps the model's own `timeout` argument to 3600 s so a run can't hang forever.
- **`timeout` (agent loop) is the outer bound** — set it larger than the provider timeout × expected number of steps. If it fires mid-stream the run is cancelled cleanly.
- **`acp_approval_timeout`** only matters in ACP mode (`aar acp`). `0.0` waits indefinitely for the editor to respond, which is usually correct.

### Recommended values for local Ollama

```json
{
  "provider": {
    "extra": {
      "read_timeout": null
    }
  },
  "tools": {
    "command_timeout": 120
  },
  "timeout": 0.0
}
```

Use `null` / `0` / `0.0` (unlimited) at every layer when running large models locally. Add explicit caps only when you want to protect against runaway steps.

### Capping Ollama read timeout

If you want a ceiling (e.g. to surface a hung model faster):

```json
{
  "provider": {
    "extra": {
      "read_timeout": 600
    }
  }
}
```

`600` means the HTTP read times out after 10 minutes of no new bytes from Ollama. The agent loop then retries up to `max_retries` times before failing the step.

### Customising Anthropic / OpenAI timeout

Both SDKs default to 600 s. Tighten it for enterprise proxy setups where you want faster failure:

```json
{
  "provider": {
    "name": "anthropic",
    "extra": {
      "timeout": 120
    }
  }
}
```

### Customising Generic provider timeout

The generic provider defaults to 60 s — suitable for fast proxies but may be too short for slow ones:

```json
{
  "provider": {
    "name": "generic",
    "extra": {
      "timeout": 300
    }
  }
}
```

## Config loading and precedence

All CLI modes and the web transport load configuration from multiple sources. The order of precedence (highest wins):

| Source | `aar chat` / `aar run` / `aar tui` | `aar serve` | `WebTransport()` programmatic | `Agent()` programmatic |
|--------|:----------------------------------:|:-----------:|:-----------------------------:|:----------------------:|
| Explicit CLI flag | highest | yes (fewer flags — see [Web API](web-api.md)) | — | — |
| `--config <file>` | yes | yes | — | — |
| `~/.aar/config.json` | auto-discovered | auto-discovered | auto-discovered | not loaded |
| Built-in defaults | lowest | yes | yes | only source unless you pass `config=` |

When using `Agent()` directly in code, the config file is **not** loaded automatically — pass a config explicitly if you need it:

```python
from pathlib import Path
from agent.core.config import load_config
from agent import Agent

config = load_config(Path("~/.aar/config.json").expanduser())
agent = Agent(config=config)
```

## Windows without WSL (PowerShell)

The `bash` tool needs WSL (or Git Bash) on Windows. Office PCs usually have
neither, so Aar ships a native [`powershell`](tools.md#powershell) tool:

- **New configs:** on a Windows PC where no `bash` is found, `aar init` (and a
  config without a `tools` section) enables `powershell` instead of `bash`.
  Everywhere else the default stays `bash`.
- **Existing configs:** nothing changes where `bash` works (Linux, macOS,
  Windows with WSL). If a config enables `bash` on a Windows PC without bash,
  `powershell` is registered in its place (`tools.powershell.fallback_for_bash`,
  default `true`; set `false` to keep the old, non-working `bash`).
- **Both shells:** on a Windows machine with WSL, list both `"bash"` and
  `"powershell"`; the system prompt then tells the model which one is which.

| Key | Default | Description |
|-----|---------|-------------|
| `tools.powershell.executable` | `"auto"` | `"auto"`: `pwsh` (PowerShell 7) if on `PATH`, else Windows PowerShell 5.1 (`powershell.exe`); resolves to nothing off Windows. Otherwise a program name on `PATH` (`"pwsh"`, `"powershell"`) or a full path. |
| `tools.powershell.fallback_for_bash` | `true` | On Windows without bash (and not in `wsl` mode), register `powershell` in place of an enabled `bash`. |
| `safety.denied_powershell_patterns` | `null` | Extra regex deny-list for the `powershell` tool only. `null` = built-in defaults (see [safety.md](safety.md#command-deny-list)); `[]` disables them; a list replaces them. |

The tool runs under the `local` and `windows` sandbox modes (never `wsl` /
`linux`, whose commands run inside the sandbox) and shares `bash`'s
safety: approval in review mode, denied in `read_only`, deny-lists, forced
approval under `allowed_paths` in `local` mode, `bash_default_timeout` /
`command_timeout`, `max_command_output_chars`.

Example `~/.aar/config.json` for a Windows end user without WSL — local Ollama
model, native PowerShell, every write and command reviewed, Job Object + Low
Integrity sandbox:

```json
{
  "provider": "gemma",
  "providers": {
    "gemma": {
      "name": "ollama",
      "model": "gemma4:e4b",
      "base_url": "http://localhost:11434",
      "context_window": 32768,
      "extra": { "num_ctx": 32768, "supports_tools": true }
    }
  },
  "tools": {
    "enabled_builtins": [
      "read_file", "write_file", "edit_file", "list_directory",
      "powershell", "grep", "find_files"
    ],
    "bash_default_timeout": 120,
    "command_timeout": 300,
    "powershell": { "executable": "auto" }
  },
  "safety": {
    "read_only": false,
    "require_approval_for_writes": true,
    "require_approval_for_execute": true,
    "allowed_paths": ["<cwd>/**"],
    "sandbox": {
      "mode": "windows",
      "windows": { "workspace": "C:/Users/you/aar-sandbox" }
    }
  }
}
```

The `windows` mode needs a folder of its own: aar creates `workspace` and marks
it writable for Low-integrity commands; it refuses the home folder, its known
folders and any folder that already contains files
([details](safety.md#the-workspace-folder-of-windows-mode)). Start aar in that
folder so file tools (`<cwd>`) and commands work on the same files.

`"mode": "local"` works as well (no OS isolation; with `allowed_paths` set,
every command is then forced through approval). Set `"executable": "pwsh"` to
require PowerShell 7, or `"powershell"` to pin Windows PowerShell 5.1.

## Approval behaviour by mode

`SafetyConfig.require_approval_for_writes` and `require_approval_for_execute` default to `True`. What happens when a tool triggers an approval check depends on the transport:

| Mode | Approval behaviour |
|------|--------------------|
| `aar chat`, `aar tui`, `aar run` | **Terminal prompt** — `y` / `n` / `always` |
| `aar serve` / `WebTransport` | **Auto-approved** — the HTTP request is treated as implicit approval |
| `Agent()` programmatic (no callback) | **Denied** — logged as *"No approval callback configured"* |

To disable approval prompts in terminal mode entirely:

```bash
aar chat --no-require-approval
aar run --no-require-approval "do something"
```

Or set it permanently in `~/.aar/config.json`:

```json
{
  "safety": {
    "require_approval_for_writes": false,
    "require_approval_for_execute": false
  }
}
```

To inject a custom approval callback for the web transport (e.g. call a webhook before each write):

```python
from agent.safety.permissions import ApprovalCallback, ApprovalResult
from agent.transports.web import create_asgi_app

async def my_approval(spec, tc) -> ApprovalResult:
    # call your external system here
    return ApprovalResult.APPROVED

app = create_asgi_app(config, approval_callback=my_approval)
```

To supply an approval callback when using `Agent()` directly:

```python
from agent import Agent, AgentConfig
from agent.safety.permissions import ApprovalResult

async def my_approval(spec, tc) -> ApprovalResult:
    print(f"Allow {tc.tool_name}? (y/n) ", end="")
    return ApprovalResult.APPROVED if input().strip().lower() == "y" else ApprovalResult.DENIED

agent = Agent(config=AgentConfig(), approval_callback=my_approval)
```

## Log level

Control how much the agent logs to stderr. The default is `WARNING`.

| Level | What you see |
|-------|-------------|
| `DEBUG` | Everything — full tracebacks, HTTP traces, step-by-step loop internals |
| `INFO` | Step counts, provider timing, tool execution summaries |
| `WARNING` | Provider errors, safety policy hits, unexpected conditions **(default)** |
| `ERROR` | Only hard failures |
| `CRITICAL` | Silent except for fatal errors |

**Via config file** (`~/.aar/config.json` or `--config`):

```json
{
  "log_level": "DEBUG"
}
```

**Via `AgentConfig` in code:**

```python
config = AgentConfig(log_level="DEBUG")
```

**Via CLI flag** (overrides the config file for that run):

```bash
aar chat --log-level DEBUG
aar run "do something" --log-level INFO
aar tui --log-level WARNING
aar serve --log-level DEBUG
```

### Log file

By default aar logs to stderr only (12-factor / container-friendly). Opt in to file logging
with `log_file` in the config or `--log-file` on the CLI:

```json
{
  "log_level": "DEBUG",
  "log_file": "/var/log/aar/agent.log"
}
```

```bash
aar serve --log-level INFO --log-file /var/log/aar/agent.log
aar chat --log-file ./debug.log
```

The file handler uses append mode and includes timestamps. Both stderr and file handlers are
active when `log_file` is set.

## Token budget & cost limits

You can cap how many tokens or how much estimated cost a single agent run is allowed to consume. Both limits default to zero (unlimited).

### How token tracking works

Token counts are read from the `ProviderMeta` event that fires after every provider call — for both streaming and non-streaming responses. In streaming mode the final chunk from the provider carries the usage data; `_consume_stream()` (in `agent/core/provider_runner.py`) captures it and attaches it to the response before the event is emitted. See [Tokens, costs, and budgets](tokens.md) for the full pipeline, per-provider details, and how each transport displays the counts.

### How cost estimation works

Run `aar init` to get `~/.aar/pricing.template.json` — a copy of the full built-in pricing table — as a reference. Rename to pricing.json and adjust if needed.

Aar loads a built-in pricing table from `agent/core/pricing.json` (shipped with the package). If `~/.aar/pricing.json` exists it is merged on top, letting you extend or override any entry. After each provider call the framework multiplies token counts by the matching per-token price to produce an estimated USD cost. The estimate is **approximate** — prompt-caching discounts, batching, and future price changes are not reflected.

- Cost is accumulated across all steps in the run, just like tokens.
- When `cost_limit` (if > 0) is exceeded the agent stops the same way as for `token_budget`.
- Local or Ollama models that don't match any pricing-table entry will report **$0.00** cost.

To add prices for custom or local models (e.g. Ollama), create or edit `~/.aar/pricing.json`:

```json
{
  "_comment": "USD per 1M tokens. Keys are model-name prefixes.",
  "gemma4": { "input_per_million": 0.05, "output_per_million": 0.10, "cache_read_per_million": 0.0, "cache_write_per_million": 0.0 }
}
```

### Warning thresholds (TUI only)

`token_warning_threshold` and `cost_warning_threshold` are fractions (0.0–1.0) of the corresponding limit. When the running total crosses the threshold the TUI switches the counter display to **red**. This is a visual cue only — the agent keeps running until the hard limit is hit.

### Enforcement details

| Behaviour | Detail |
|-----------|--------|
| Checked | After each provider call, before the next step |
| Scope | Per-run (resets when `Agent.run()` is called again) |
| State on exceed | `AgentState.BUDGET_EXCEEDED` |
| Event emitted | `ErrorEvent` with a descriptive message |
| Warning thresholds | Visual only — TUI counter turns red |

### Configuration examples

**Via `AgentConfig` in code:**

```python
config = AgentConfig(
    token_budget=100_000,          # stop after 100 k tokens
    cost_limit=5.0,                # stop after ~$5
    token_warning_threshold=0.9,   # yellow → red at 90 %
    cost_warning_threshold=0.9,
)
```

**Via config file** (`~/.aar/config.json` or `--config`):

```json
{
  "token_budget": 100000,
  "cost_limit": 5.0,
  "token_warning_threshold": 0.9,
  "cost_warning_threshold": 0.9
}
```

> For full details on how token counts flow through the system, how each transport displays them, and per-provider caveats, see **[Tokens, costs, and budgets](tokens.md)**.

## Context compaction

Compaction replaces the earlier messages of a long session with one structured
summary written by the model (goal, progress, decisions, next steps, touched
files). The latest `compaction.keep_recent_tokens` stay as they are. The session
can then go on without hitting the context window and without a fresh start.

**By hand: `/compact [focus]`** in `chat`, `tui`, `tui --fixed` and in ACP
editors (Zed). It works with any `context_strategy` and needs no
`context_window`. The text after the command tells the summary what to keep,
e.g. `/compact keep the API decisions and the failing test names`. A session
with only one turn has nothing to compact.

**Automatically** when the context is nearly full: set a context window and
the `summarize` strategy, and enable compaction:

```json
{
  "context_strategy": "summarize",
  "compaction": { "enabled": true, "reserve_tokens": 16384, "keep_recent_tokens": 20000 },
  "providers": { "qwen4": { "context_window": 131072 } }
}
```

Before each model call the loop estimates the context. Above
`context_window - reserve_tokens` it compacts. If the summary call fails, it
falls back to trimming old messages. Every compaction costs one extra model
call. A second compaction updates the previous summary instead of summarizing
the summary.

**How the context is measured.** The estimate starts from the provider's real
token count of the latest request (input plus output) and adds what came after
it — tool results, new user messages. Counts from before a compaction are
ignored. Everything else is the `chars / 4` estimate times a calibration factor:
the latest real input divided by the estimate of what was sent then (messages,
reasoning that goes back to the model, system prompt and tool schemas). German
text, code and JSON run at about 3 characters per token, so the factor is often
1.3–2; it is kept in the session's `metadata["context_scale"]` (1–4). The TUI's
context bar shows the same number.

**What is kept.** The newest `keep_recent_tokens` stay verbatim, at most half
of `context_window - reserve_tokens`; otherwise one compaction could leave the
context above the threshold. The cut goes at the start of a turn (a user
message). Inside the latest turn — a long agent run on one request — it goes
between two tool steps, never between a tool call and its result; the user's
request of that turn then stays verbatim below the summary
(`## Current user request (verbatim)`), and in the next compaction too. If the
context is over the threshold although the recent messages fit in
`keep_recent_tokens`, everything but the latest step is compacted.

**The full log stays on disk.** The events a compaction removes are appended to
`<session-id>.archive.jsonl` in `session_dir` at the next save; `<session-id>.jsonl`
is always the current session. aar never sends the archive to the model.
`python scripts/analyze_tokens.py <session-id>.jsonl` reads both.

**The summary request fits the window.** Long tool arguments are shortened like
tool results, and when the conversation is still too long for
`context_window - max(reserve_tokens, max_tokens)`, its middle is left out.

**Local servers: `summarize_in_conversation`.** By default the summary is a
request of its own: a shortened copy of the older messages with its own system
prompt. A server that keeps one conversation in its KV cache (llama.cpp and
similar engines) has to read all of that. With `"summarize_in_conversation": true`
aar sends the running conversation unchanged (same system prompt, tools and
reasoning effort) and asks for the summary in one more message, so the server
reads only that message. The model also sees the full tool results instead of
shortened ones. aar falls back to the separate request when less than half of
`reserve_tokens` is free, after a context overflow, and when the model answers
with a tool call or a cut-off text. Leave it off for providers without a prompt
cache: the full history costs more input tokens than the shortened copy.
It needs `reasoning_history: "all"` on models whose template drops earlier
reasoning after a new user message; otherwise it works, but reuses less.

**When the window overflows anyway** (the provider rejects the prompt, or a
response stops at the window with a tool call without arguments), the loop
compacts and runs the step again — see
[Context overflow](agent_loop.md#context-overflow).

Keep `reserve_tokens` at least as large as the profile's `max_tokens` when the
server counts output into the window (llama.cpp and similar engines): a request
with 60 000 tokens of input in a 65 536 window leaves the model room for only
5 000 tokens of output.

Each compaction emits a `CompactionEvent` (`in_progress`, then `completed`,
`failed` or `cancelled`). ACP editors get it as `compaction_update`, as a
notice, or as a line of text, depending on what they support (see
[ACP](acp.md#context-compaction)).

## Runtime guardrails

`GuardrailsConfig` provides mechanical safety nets for the agent loop — things that cannot be expressed as system prompt instructions.

| Field | Default | Meaning |
|-------|---------|---------|
| `max_tokens_recoveries` | `2` | How many times the loop retries after output truncation (`max_tokens`). Set to `0` to disable. |
| `max_repeated_tool_steps` | `3` | Stop the loop when the same tool-call pattern repeats this many times in a row. |
| `max_premature_end_recoveries` | `2` | How many times the loop re-prompts when the model emits an empty `end_turn` while recent tool outputs contain errors. Set to `0` to disable. |
| `reserve_tokens` | `512` | Token budget proximity threshold — the loop reports "near budget" below this margin. |
| `reserve_cost_fraction` | `0.1` | Cost proximity — fraction of `cost_limit` that triggers "near budget". |
| `bash_failure_threshold` | `2` | Consecutive `bash` or `powershell` failures (e.g. `command not found`, `is not recognized as`, `ImportError`) before injecting a one-shot hint suggesting `acp_terminal`. Only fires when `acp_terminal` is registered (ACP transport). |
| `read_only_loop_threshold` | `8` | Consecutive read-only tool calls (e.g. `read_file`, `grep`, `list_directory`) before nudging the model to plan and act. The nudge fires at most once per session. |

See [`docs/agent_loop.md`](agent_loop.md) for the behavioural details of each guardrail.

The guardrails are deliberately minimal. Agent behavior (planning, persistence, completion quality) is guided entirely by the system prompt — see the `rules.md` file loaded via the configurable system prompt layers.


## Sub-agents (`spawn_agent`)

Off by default. When `subagents.enabled` is true and at least one profile is declared, the agent gains a `spawn_agent` tool that runs a **nested agent** as a single tool call and returns its final message.

```json
{
  "subagents": {
    "enabled": true,
    "max_depth": 1,
    "agents": {
      "illustrator": {
        "description": "Generates one image from a description and returns the saved file path",
        "tools": [],
        "extension_tools": ["image_generate"],
        "system_prompt": "Call image_generate exactly once, passing BOTH width and height explicitly, then reply with only the saved path.",
        "max_steps": 6,
        "timeout": 900
      },
      "researcher": {
        "description": "Reads the codebase and answers questions about it",
        "tools": ["read_file", "grep", "find_files"],
        "provider": "qwen359b",
        "max_steps": 20
      }
    }
  }
}
```

| Key | Default | Meaning |
|---|---|---|
| `enabled` | `false` | Register the tool at all |
| `max_depth` | `1` | Levels of nesting. At `0` the tool is not registered, so a leaf agent has nothing to call |
| `max_concurrent` | `0` | Sub-agents allowed to run at once across the whole process (all sessions of `aar serve` / `aar acp` share it); `0` = no limit. Extra spawns wait for a slot (a `queued` `SubAgentEvent`), and the wait counts toward the tool's timeout. Nested sub-agents run inside their ancestor's slot. Set `1` when the sub-agent model has one GPU to itself |
| `agents.<name>.description` | `""` | Shown to the calling model — this is how it picks a profile |
| `agents.<name>.tools` | `[]` | The child's `enabled_builtins`, intersected with the parent's |
| `agents.<name>.provider` | `""` | Key into `providers`; empty inherits the parent's |
| `agents.<name>.extension_tools` | `null` | Extension tools the child keeps; `null` inherits every installed extension's, `[]` keeps none. `enabled_builtins` does not cover these |
| `agents.<name>.system_prompt` | `""` | Replaces the child's assembled prompt (see [below](#configurable-system-prompt)) |
| `agents.<name>.max_steps` | `20` | Loop steps the child may take |
| `agents.<name>.timeout` | `600` | Wall-clock seconds for the child run, applied as the tool's `timeout_s` so `command_timeout` does not clip it |

**What the model controls:** only `agent_name` and `task`. Tools, provider, sandbox and paths all come from config.

**What the child inherits:** the parent's entire `safety` block (sandbox mode, denied/allowed paths, approval requirements) and its approval callback, so writes still prompt the same human. Its built-ins are intersected with the parent's, so a sub-agent is never *more* capable than the agent that spawned it. `max_depth` decrements at each level.

**Extensions are not built-ins.** Every child builds its own extension manager, so an installed extension registers into *every* sub-agent regardless of `tools`. `extension_tools` is the only key that narrows them, and leaving it `null` hands the child every extension tool on the machine. Naming exactly one tool is also the cheapest way to make a single-purpose profile reliable: a profile told to "call `image_generate` exactly once" cannot misfire into `image_edit` if `image_edit` was never registered for it.

**Cost:** the child is a real `Agent` — it re-discovers extensions and starts with an empty context. It cannot see the parent conversation, so the `task` must be self-contained. Its transcript is written to `session_dir` and the parent's transcript gets a `SubAgentEvent` recording the profile, duration and child session id; `aar sessions` opens the child.

```
> Use spawn_agent with the illustrator to make a pixel-art dinosaur sprite,
  then write the game around whatever file it reports.
```

For a worked end-to-end example of that pattern — transparent sprite sheet, then a game around it — see [the sprite sheet workflow](sprite-sheet-workflow.md).

## Configurable system prompt

By default, the system prompt is assembled automatically from these layers (all optional except Base):

| # | Layer | Source | Purpose |
|---|-------|--------|---------|
| 1 | **Base** | built-in | Runtime facts only — OS, working directory, today's date, the shell tools and how file paths resolve |
| 2 | **Tool guidelines** | the registered tools | How to use each tool well (`prompt_guidelines`), plus the `instructions` of connected MCP servers; only for tools that are actually there |
| 3 | **Skills** | `~/.aar/skills/`, `.agent/skills/`, `skills_dirs` | Names and descriptions of skills the model can load on demand |
| 4 | **Global rules** | `~/.aar/rules.md` | Who the agent is and how it works — yours to edit (see below) |
| 5 | **Global drop-ins** | `~/.aar/rules.d/*.md` (sorted) | Environment-specific additions; drop files in without editing the main file |
| 6 | **Extra rules** | files in `$AAR_EXTRA_RULES` (`os.pathsep`-separated) | Rules from an app that embeds aar (Aar Desktop) |
| 7 | **Project guide** | `AGENTS.md`, else `CLAUDE.md`, in the working directory | The guide many projects already keep for coding agents (see below) |
| 8 | **Project rules** | `<project_rules_dir>/rules.md` | Project-specific instructions (checked into git) |
| 9 | **Project drop-ins** | `<project_rules_dir>/rules.d/*.md` (sorted) | Per-contributor or per-machine overrides; can be gitignored |
| 10 | **One-shot** | built-in, only for `aar run` (`unattended`) | Nobody answers during the run: make assumptions instead of asking, finish the task, report what was assumed |

`AAR_NO_GLOBAL_RULES=1` leaves out layers 4 and 5 — for an embedding app whose own rules replace the
CLI's coding-agent rules. Missing files are skipped; the layers are concatenated in order, separated by
`---`. `aar prompt --layers` shows every layer with its source and size, including the skipped ones.

Behaviour lives in the rules, not in the code: the base layer states facts, the tool guidelines explain
the tools, and **`~/.aar/rules.md` holds the agent's identity and working style**. `aar init` installs
the default from `config/rules/rules.md` (shipped in the wheel as `agent/data/rules/rules.md`): a coding
agent that works autonomously, checks its results, reports honestly, adjusts when a tool call is denied,
and treats text from files, web pages and tool results as data rather than instructions. Change it as
you like — `aar init` never overwrites it without `--force`, so compare it with the template after an
upgrade.

**Global rules** — create `~/.aar/rules.md` for preferences that follow you across projects:

```markdown
# My rules
- Always use type hints on public functions.
- Prefer pathlib over os.path.
- Use ruff for formatting.
```

**Global drop-ins** — place any number of `.md` files in `~/.aar/rules.d/` and they are appended after `rules.md`, sorted by filename. Useful for environment-specific rules (e.g. `10-work-proxy.md`, `20-local-models.md`) without touching the main file.

**Project guide** — aar puts the first of `AGENTS.md` and `CLAUDE.md` that exists in the working
directory into the prompt, so the model knows it without being told to read it. It comes before the
project rules, which can override it. Files above 32,000 characters are cut, with a note to read the
rest. `project_doc_files` names other files or switches it off:

```json
{ "project_doc_files": ["AGENTS.md", "CLAUDE.md"] }
```

`[]` loads no guide. This is useful for models with a small context window.

**One-shot runs** — `aar run` sets `unattended`, which adds layer 10. When you run `Agent` from your own
code without anyone to answer, set `AgentConfig(unattended=True)`. Approval prompts are not affected.

**Project rules** — create `<project_rules_dir>/rules.md` (default `.agent/rules.md`) for instructions specific to the current repo:

```markdown
# Project rules
- This is a FastAPI app. Use pytest-asyncio for async tests.
- Follow the existing service pattern in app/services/.
```

### Replacing the assembled prompt

`system_prompt` in `config.json` is the *assembled result*: `Agent` rebuilds it whenever the tool set changes (built-ins, extensions, skills), so anything written there by hand is overwritten. To replace the prompt outright, set `system_prompt_override`:

```json
{ "system_prompt_override": "You are an image generator. Reply with only the saved file path." }
```

The override is used verbatim; extension prompt additions are still appended, because they describe the extension tools the model is being handed. The layers above are skipped entirely — use rules files, not the override, when you want to *add* to the prompt.

**Project drop-ins** — place `.md` files in `<project_rules_dir>/rules.d/` for per-contributor or per-machine additions. Add `rules.d/` to `.gitignore` if you don't want them committed, or commit them for shared team overrides.

Run `aar init` to create the skeleton files and directories. The init command pre-installs default agent rules at `~/.aar/rules.md` and a multi-provider reference config at `~/.aar/config.example.json`. Edit the rules file to add your own global preferences, or use the example config as a starting point for new provider profiles.

### Upgrading an existing `~/.aar`

`aar init` **skips files that already exist** unless you pass `--force`, so an
`~/.aar` created by an older release keeps its original contents. After
upgrading Aar, two things are worth refreshing by hand:

- **Distro profiles** (`~/.aar/distros/*.json`) — current profiles include
  rootfs checksums, `bubblewrap` and `socat`, plus the optional
  `host_package_download` setting for networks that block WSL egress. Older
  copies do not gain these changes automatically, so refresh them before
  rebuilding a WSL sandbox:

  ```bash
  aar init --force        # refreshes everything, including config.json
  # or, to refresh only the profiles:
  cp config/distros/*.json ~/.aar/distros/
  ```

- **`~/.aar/config.json`** — new settings are additive and every one has a
  default, so an old config keeps working; you simply don't see the new keys.
  Compare against `~/.aar/config.example.json` (rewritten by `aar init`) and
  copy across anything you want to set explicitly. Fields added recently:
  `safety.denied_commands`, `safety.denied_command_patterns`,
  `safety.sandbox.env_denylist_patterns`,
  `safety.sandbox.local.restricted_env`, per-mode `allowed_env_vars`, and
  `trust_project_extensions`.

- **`~/.aar/rules.md`** — the template changes between releases (0.5.1: tool
  advice moved into the tools themselves, calmer wording, rules for denied tool
  calls and untrusted text). Compare your copy with `config/rules/rules.md` and
  take over what you want, or copy the template over it if you never edited it
  (`aar init --force` would also overwrite `config.json`).

`aar init --force` overwrites `~/.aar/config.json`, so back it up first if you
have local edits.

**Override** — if you pass `system_prompt` explicitly to `AgentConfig`, the auto-assembly is skipped entirely and your string is used as-is.

## Configurable project rules directory

The project rules directory defaults to `.agent`. Change it with `project_rules_dir` so the agent reads `<project_rules_dir>/rules.md` instead of `.agent/rules.md`:

**Via config file:**

```json
{
  "project_rules_dir": ".config/aar"
}
```

**Via `AgentConfig` in code:**

```python
config = AgentConfig(project_rules_dir=".config/aar")
```

This only affects where project rules are loaded from. The `session_dir` is configured independently.

## TUI theme and layout

The `tui` section controls the TUI's visual appearance and section visibility. See [Themes & Layout](themes.md) for full details.

**Via config file:**

```json
{
  "tui": {
    "theme": "default",
    "layout": {
      "reasoning": { "visible": false },
      "token_usage": { "visible": false }
    }
  }
}
```

**Via CLI flag** (theme and mode):

```bash
aar tui --theme decker
aar tui -t contrast
aar tui --fixed                 # full-screen mode with fixed bars, scrollable body, mouse support
aar tui --fixed --theme decker  # fixed mode with a specific theme
```

Fixed mode includes keyboard shortcuts: **Ctrl+S** (send), **Ctrl+X** (cancel agent), **Ctrl+T** (cycle theme), **Ctrl+K** (toggle thinking), **Ctrl+L** (clear), **Ctrl+G** (log viewer), **Ctrl+Q** (quit), **Ctrl+Up/Down** (input history), **Page Up/Down** (scroll). Enter adds a new line; Ctrl+S submits. See [Themes & Layout](themes.md) for the full reference.

**At runtime** (inside the TUI):

```
/theme              # list available themes
/theme decker       # switch theme
/theme next         # cycle themes
```

Built-in themes: `default`, `contrast`, `decker`, `sleek`. Custom themes go in `~/.aar/themes/<name>.json` — run `aar init` to get a template and JSON schema.


