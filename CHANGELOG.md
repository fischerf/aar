# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

---

## [Unreleased]

### Added
- **Full session log** — compaction no longer throws the early steps away: the events it
  removes are appended to `<session-id>.archive.jsonl` next to the session.
  `scripts/analyze_tokens.py` reads both files. See
  [docs/configuration.md](docs/configuration.md#context-compaction).

### Changed
- **Images stay in the history until compaction** — from the fourth screenshot on, each new one
  removed the oldest and so broke the prompt cache. `tools.keep_recent_images` is now
  `null` (no limit) by default; a number limits them as before. See
  [docs/mcp.md](docs/mcp.md#images).

### Fixed
- **Request too large** — when the provider rejects the size of the request (HTTP 413) or of
  the images in it, the loop compacts and tries again, as for a full context window.
  See [docs/agent_loop.md](docs/agent_loop.md).

---

## [0.5.8] - 2026-12-23

### Added
- **`aar acp --vision` / `--no-vision`** (or `AAR_VISION=1` / `0`) — a host that knows whether
  the model sees images says so. Without it `openai` and `generic` guess from the model name,
  so a local vision model never got the images of tools. See
  [docs/providers.md](docs/providers.md#images).

### Changed
- **`paint_draw` returns the picture** — next to the colour map, and the desktop server's
  instructions ask the model to look at its drawing and improve it. Until now they said the
  colour map was enough. See [docs/mcp.md](docs/mcp.md#images).

---

## [0.5.7] - 2026-12-22

### Added
- **`AGENTS.md` / `CLAUDE.md` in the system prompt** — aar loads the first of the two that
  exists in the working directory, before `.agent/rules.md`. Until now the model saw it
  only when the task mentioned it. `project_doc_files` names other files, `[]` switches it
  off. See [docs/configuration.md](docs/configuration.md#configurable-system-prompt).
- **Compaction summary inside the running conversation** —
  `compaction.summarize_in_conversation: true` asks for the summary as the next message, so
  the model sees the full tool results instead of shortened ones, and a server with a KV
  cache does not read the history again. Off by default. See
  [docs/configuration.md](docs/configuration.md#context-compaction).
- **`read_file` opens images** — a PNG, JPEG, GIF or WebP file reaches a model with vision as
  an image; other models get a one-line placeholder. Until now every model got the bytes as
  garbled text. See [docs/tools.md](docs/tools.md#read_file).
- **`{a,b}` in glob patterns** — `find_files` and the `include_pattern` of `grep` accept
  `**/*.{ts,tsx}`. Until now such a pattern found nothing. See
  [docs/tools.md](docs/tools.md#find_files).

### Changed
- **Long tool output keeps its end** — only the start survived, so the error at the end of a
  build or test run was lost. Now the start and the end stay. Command output has its own,
  lower limit, `tools.max_command_output_chars` (16,000 characters; before: 50,000 as for all
  tools). See [docs/tools.md](docs/tools.md#configuration).
- **`aar run` tells the model that nobody will answer** — it makes assumptions and finishes the
  task instead of ending with a question. `AgentConfig.unattended` does the same in your own
  code. See [docs/configuration.md](docs/configuration.md#configurable-system-prompt).
- **Much smaller session files** — the stream chunks of finished responses are no longer saved;
  their text is in the message itself. A response that was cut off keeps its text. See
  [docs/development.md](docs/development.md#sessions-and-persistence).
- **Default rules ask for real evidence** — `config/rules/rules.md` no longer calls a test that
  exits with 0 "enough evidence". The agent names the check that failed before its change and
  passes now, never bends a test or reference to make a check pass, and stops when a required
  tool or reference is missing. `aar init` does not overwrite an existing `~/.aar/rules.md`;
  compare it with the template. See
  [docs/configuration.md](docs/configuration.md#configurable-system-prompt).

---

## [0.5.6] - 2026-12-18

### Added
- **`/effort` over ACP** — editors such as Zed list `/effort` with the other slash
  commands. It shows or changes the model's reasoning effort for the session, as in
  `chat` and the TUIs. See [docs/acp.md](docs/acp.md#reasoning-effort).

### Changed
- **ACP reasoning-effort selector shows the model's real levels** — it was limited to
  Ollama profiles and always offered `xhigh`, `medium` and `low`. It now appears for
  every model with effort levels, including OpenAI-compatible profiles that set
  `reasoning_effort` or `reasoning_levels`, lists the levels of the active model and
  has a *Default* entry. See [docs/acp.md](docs/acp.md#reasoning-effort).
- **`bash` tool runs bash on Linux and macOS** — it used `/bin/sh`, which is dash on
  Debian and Ubuntu and rejects bash syntax. Without bash, `/bin/sh` is still used; the
  system prompt names the shell. See [docs/tools.md](docs/tools.md#bash).

### Fixed
- **ACP selectors after a slash command** — `/model <name>` left the editor's model
  selector on the old model; the options are now sent again after the switch.
- **Email addresses in a prompt** — `aar run`, `chat` and the TUIs took
  `user@example.com` (also `git@host:repo.git`, `@app.route`, `@types/node.js`)
  for an `@file` attachment and cut it out of the prompt. Now only the reference
  to a file that was attached is removed; all other text stays as typed. An
  over-long `@…` or an unknown `@~user/…` no longer ends the command with an
  error. See [docs/development.md](docs/development.md#cli--tui--file-syntax).
- **Repetition guard stopped runs that made progress** — it compared only the first 200
  characters of each argument, so different scripts with the same beginning counted as
  repeated calls. See [docs/agent_loop.md](docs/agent_loop.md#2-repetition--stuck-loop-detection).
- **Output of a timed-out command** — `bash` and `powershell` returned only the timeout
  error. The end of the output now follows it, also when the command used the longest
  allowed timeout, and a cancelled command no longer keeps running in the background.
  See [docs/tools.md](docs/tools.md#bash).
- **Responses cut off by the token limit while streaming** — the `openai` and `generic`
  providers reported them as a normal end, so the `max_tokens` recovery never ran. If the
  limit hits during the reasoning, the model is now asked for its next step instead of
  continuing the reasoning. See [docs/agent_loop.md](docs/agent_loop.md#1-max-tokens-recovery).

---

## [0.5.5] - 2026-12-12

### Security
- **`windows` sandbox: other names of a protected folder** — the workspace was
  compared with the protected folders as text. A junction, a link, a `subst`
  drive or an 8.3 short name (`C:\Users\JOHNDO~1`) of the home folder passed
  that check; with `windows.allow_existing_workspace` it could then be labelled.
  Paths (the workspace and the protected folders) are now resolved first, the
  label is set on — and the question names — the resolved folder.
- **`windows` sandbox: existing folders inside system folders** — an existing
  folder with files inside `Windows`, `Program Files`, `ProgramData` or
  `AppData` (for example `AppData\Local\Programs`) is never labelled, also not
  with `windows.allow_existing_workspace`. New or empty folders there and
  folders below `%TEMP%` are fine.
- A failing workspace check before the question no longer lets the command
  go on to mark the folder unasked.

### Fixed
- **`windows` sandbox: workspace of an older aar** — a dedicated workspace with
  files that aar ≤ 0.5.3 had labelled was refused by 0.5.4 (not in the new
  record). A folder that already carries its own Low label is now used as it
  is — nothing changes, no question — and recorded. The refusal for a folder
  with files names `windows.allow_existing_workspace`.

### Changed
- Docs: transports that approve automatically (`--approval auto`, ACP without
  a connected client) also answer the `windows_sandbox_folder` question with
  yes.

---

## [0.5.4] - 2026-12-12

### Security
- **`windows` sandbox no longer labels the home folder** — the sandbox ran
  `icacls <workspace> /setintegritylevel (OI)(CI)Low` on its workspace, which
  without `windows.workspace` was the current directory — often the home
  folder. The Low label spread through the whole profile (every Low-integrity
  process could write there) and broke installers. The label is now only set
  on a new or empty folder (aar creates it and records it in
  `~/.aar/windows_sandbox_folders.json`) or one recorded before; never on
  drive roots, system folders, the profile, its known folders (also when
  redirected), `%TEMP%`, or a parent of these. Otherwise commands are refused
  with an explanation. `windows.allow_existing_workspace` permits an existing
  folder with files. Nothing is labelled with `use_low_integrity: false`, and a
  failing `icacls` is no longer ignored.
- **Asked before the first permission change** — before the `windows` sandbox
  labels a folder for the first time, aar asks through the normal approval
  path (`windows_sandbox_folder`: terminal prompt / ACP permission card), even
  when commands need no approval. "No" (or no way to ask) means the commands do
  not run. `windows.confirm_workspace_label: false` skips the question.
- **`auto` no longer picks `windows`** — on Windows `auto` now means `local`;
  the `windows` mode has to be chosen explicitly (with its own workspace).

- **PowerShell deny-list: permissions, admin rights, machine registry** — new
  default `denied_powershell_patterns`: `icacls … /setintegritylevel` anywhere;
  `icacls`/`cacls` access or owner changes, `takeown` and `Set-Acl` on a
  profile, system folder or drive root; `Start-Process -Verb RunAs`, `runas`,
  `sudo`; `reg add/delete/import/…` and `Set-ItemProperty`/`New-Item`/… on
  `HKLM`. Reading permissions and user-scope (`HKCU`) changes stay allowed.

### Added
- **`AAR_EXTRA_ALLOWED_PATHS`** — folders (`os.pathsep`-separated) added to
  `safety.allowed_paths` as `<folder>/**`, for host apps that start aar in their
  own working folder but let the file tools reach the user's folders. No effect
  when `allowed_paths` is empty.
- **Safety profile `desktop`** (`AAR_SAFETY_PROFILE=desktop`) — for host apps
  that share `~/.aar/config.json` with the CLI (Aar Desktop): forces sandbox
  mode `local`, keeps approvals for writes and commands on (also refuses ACP
  session mode `auto`), and always applies the built-in deny-lists (config
  entries are added, not substituted). Overridden settings are logged as
  warnings. Everything else in the config still applies.
- **`aar sandbox repair [folder…]`** — removes a Low label an older aar put on
  the home folder, its known folders, `Users`, the system drive or system
  folders (or the given folders); everything inside loses the inherited label
  with it. aar's own sandbox folders are left alone.

---

## [0.5.3] - 2026-12-08

### Fixed
- **`read_timeout` with openai 3.x** — the `openai` provider passed an
  `httpx.Timeout`, which openai 3.x (built on `httpx2`) rejects: every prompt
  failed with `TypeError: Invalid timeout`. It now passes `openai.Timeout`
  (works with 2.x and 3.x).
- **`httpx2` request logs** — `httpx2`/`httpcore2` (used by the openai,
  anthropic and google-genai SDKs) are silenced like `httpx`/`httpcore` below
  DEBUG.

### Changed
- **Upper bounds for the provider SDKs** — `openai<4`, `anthropic<3`,
  `google-genai<4`, `httpx<1`, `pydantic<3`: a new major version no longer
  lands in fresh installs (and bundled runtimes) before it has been tested.

---

## [0.5.2] - 2026-12-07

### Changed
- **Reasoning goes back to OpenAI-compatible servers with the history** — with
  the `openai` / `generic` providers, each assistant message now carries its reasoning as `reasoning_content`
  (`Provider.sends_reasoning`, `Session.to_messages(include_reasoning=...)`).
  Qwen-style chat templates re-render the reasoning of the current turn, so
  without it the prompt no longer matched the server's KV cache and every
  agent step re-read the whole context. Other providers are unchanged.
  `extra.reasoning_history` picks which reasoning goes back: `"all"` (default),
  `"turn"` (only since the last user message, as the Qwen3 templates render
  it; saves context on servers that keep every turn's reasoning) or `"none"`
  ([Reasoning in the history](docs/providers.md#reasoning-in-the-history)).
- **Reasoning from OpenAI-compatible servers works without a profile** — the
  `openai` and `generic` providers read the `reasoning_content` / `reasoning`
  fields and send them back unless `extra.supports_reasoning` is `false`
  (the `openai` provider not to OpenAI's own API unless set to `true`). Aar
  Desktop's bundled aar and editors started with only `--provider` /
  `--base-url` now keep the model's reasoning. `<think>` tags in the text are
  still only split out with `supports_reasoning: true`
  ([Reasoning in the history](docs/providers.md#reasoning-in-the-history)).
- **`aar acp` without a config file uses agent defaults** — streaming on, and
  with a known context window `summarize` compaction plus, for self-hosted
  servers, `max_tokens` of a quarter of the window (at most 32768) instead of
  4096 ([Without a config file](docs/acp.md#without-a-config-file)).
- **OpenAI-compatible local servers need no API key** — with a `base_url`
  other than OpenAI's and no key (neither `api_key` nor `OPENAI_API_KEY`),
  the `openai` provider sends a placeholder instead of failing with "Missing
  credentials" ([OpenAI](docs/providers.md#openai)).
- **A full context window no longer ends the run** — when the provider rejects
  the prompt as too long (`maximum context length`, `prompt is too long`,
  `Prompt length exceeds engine max_ctx`, …) or a response stops at the window
  (a tool call without its arguments, an empty answer), the loop compacts the
  session and runs the step again instead of stopping with an error. Needs
  `compaction.enabled`; at most two rounds in a row
  ([Context overflow](docs/agent_loop.md#context-overflow)).

### Fixed
- **Automatic compaction runs when the real context is full** — the
  compaction measured the context with the provider's token count, but chose
  what to cut with a `chars / 4` estimate that left out reasoning sent back to
  the model, the system prompt and the tool schemas. With one long agent turn
  it found "nothing to cut" and never compacted, until the server rejected the
  prompt. The estimate now counts reasoning, is calibrated against the real
  count, and the cut can go between two tool steps of the latest turn (the
  user's request stays verbatim below the summary). `keep_recent_tokens` is
  capped at half of what fits below the threshold, the summary request is kept
  within the window, and the TUI context bar shows the calibrated value
  ([Context compaction](docs/configuration.md#context-compaction)).
- **Text with square brackets is shown verbatim** — tool results, tool
  arguments, reasoning and the approval prompt (CLI and both TUIs) no longer
  treat `[...]` as Rich markup: `s[mid]` was shown as `s`, and an approval
  prompt could hide parts of the command it asks about.
- **Streamed reasoning is no longer printed twice** — the CLI and both TUIs
  skip the reasoning block that follows a stream which already showed it.
- **Streamed reasoning from OpenAI-compatible servers is no longer dropped** —
  the `openai` and `generic` providers now read reasoning sent in a separate
  `delta.reasoning_content` (llama.cpp, vLLM, DeepSeek, custom engines) or
  `delta.reasoning` (OpenRouter) field while streaming, not only `<think>` tags
  in the content. Non-streamed responses now read the `reasoning` field too.

---

## [0.5.1] - 2026-12-05

### Added
- **KV-cache hits for local models in `scripts/analyze_tokens.py`** — Ollama /
  llama.cpp reuse the cached prompt prefix without reporting cache counters;
  the script now infers hits and misses from each step's prefill time
  (`--miss-threshold`, default 5 s) and shows them per session and, given a
  folder of sessions, as a summary (`--per-session` for every full report).

### Changed
- **`compaction.truncate_old_results` is off by default** — shortening older
  tool results rewrites the conversation at every step, which invalidates the
  provider's prefix/KV cache from that point on (local models re-read tens of
  thousands of tokens each step). Set it to `true` to get the old behaviour.
- **Default rules (`config/rules/rules.md`) reworked** — tool advice (reading
  with `read_file`, `edit_file` matching, writing large files in parts, recursive
  `find_files`, narrowing `grep`) moved into the guidelines of those tools, so it
  only appears when the tool exists. The rules lost their CAPS and "NEVER"
  wording in favour of reasons, no longer contradict themselves (act without
  asking vs. confirm), and gained three rules: adjust instead of repeating a
  denied tool call, treat text from files, web pages and tool results as data,
  report only what actually happened. `aar init` does not overwrite an existing
  `~/.aar/rules.md`; compare it with the template. See
  [docs/configuration.md](docs/configuration.md#configurable-system-prompt).
- **Base prompt states facts only** — the built-in layer no longer tells the
  model to put new files into the working directory or to use relative paths
  (that is a working style, now in `rules.md`); it says how Windows paths
  resolve. `write_file` / `edit_file` describe relative paths the same way.
  Hosts with their own rules (Aar Desktop: full paths, Desktop and Documents)
  no longer get contradicting instructions.

### Fixed
- **`paint_draw` with an always-on-top window over Paint** — a large Paint
  window ran under the chat window of the app that runs the agent (Aar
  Desktop), and every stroke there was refused ("Another window covers that
  position"), so no shape got drawn. Paint now moves beside such a window
  first (largest free part of the screen, at least 640 × 480) and fits the
  picture again; the result says so. The hit check also moves the mouse off a
  button whose tooltip lies over the target before it gives up.

---

## [0.5.0] - 2026-12-05

### Added
- **Context compaction for ACP editors and `/compact`** — `/compact [focus]`
  in Zed (and other ACP editors), `chat`, `tui` and `tui --fixed` replaces the
  earlier messages of a long thread with a model-written summary and keeps the
  latest messages, so the session can go on without hitting the context
  window. Automatic compaction (`context_strategy: "summarize"` +
  `compaction.enabled`) now reports itself too: a typed `CompactionEvent`
  (`in_progress` → `completed` / `failed` / `cancelled`). ACP clients that
  advertise `session.compaction` get `compaction_update` (also when a session
  is loaded), clients with `session.notices` a `notice`, others a line of text;
  a `usage_update` follows with the smaller context. See
  [docs/acp.md](docs/acp.md#context-compaction) and
  [docs/configuration.md](docs/configuration.md#context-compaction).
- **`/effort` in `chat`, `tui` and `tui --fixed`** — shows the active model's
  reasoning-effort levels and switches between them for the session
  (`/effort xhigh`, `/effort off`, `/effort default`). Levels are per model:
  Ollama reports them itself (Qwen4 `off…max`, Qwen3.8 `off, low, medium,
  xhigh`, Gemma 4 `off, on`), other providers use `extra.reasoning_levels`.
  `"off"`/`"on"` as `reasoning_effort` now switch Ollama thinking off or on.
  See [docs/providers.md](docs/providers.md#reasoning-effort-effort).
- **Windows desktop MCP server** (`tools/windows_mcp/`, config
  `tools/mcp_windows.json`) — lets the agent operate ordinary Windows
  programs through the UI Automation accessibility tree: `list_windows`,
  `focus_window`, `launch_app`, `close_window`, `get_ui_tree`,
  `click_element`, `set_text`, `send_keys`, `read_text`, `screenshot`.
  Controls are addressed by short ids from the latest `get_ui_tree`
  (`e12`) or by selectors (`name=Save`, `type=Button;name=OK`).
  `launch_app` finds programs on `PATH`, in the registry's App Paths and in
  the Start menu (Store apps). Keys and clicks are only sent once the target
  window is really in the foreground. New optional extra
  `aar-agent[windows]` (`uiautomation`, Windows only; also part of `all`).
  See [docs/mcp.md](docs/mcp.md#bundled-server-windows-desktop-automation).
- **Windows desktop MCP server: gate for the host** — with `WINDOWS_MCP_GATE`
  pointing to a JSON file, the host can switch the server off and keep it away
  from programs (e.g. the user's own browser) while it runs; the file is read
  before every tool call and anything unreadable means "off". See
  [docs/mcp.md](docs/mcp.md#letting-the-host-switch-it-off-gate).
- **Windows desktop MCP server: `paint_draw` and `color_map`** — `paint_draw`
  draws a whole picture in Paint from a list of shapes (rectangle, oval,
  circle, triangle, line, brush, fill; colours as hex, `rgb()` or names in
  English, German and Chinese) with Paint's own tools, found by
  language-neutral automation ids; it starts Paint if needed, keeps strokes
  away from the canvas's resize handles and undoes a stroke that resized the
  canvas. `color_map` describes a window or element as a grid of colour
  letters with a legend, so models without vision can check a drawing;
  `paint_draw` returns it, no screenshot needed. `screenshot` takes an
  `element` (e.g. the canvas). See [docs/mcp.md](docs/mcp.md#tools).
- **Windows desktop MCP server: offer server** — `python -m windows_mcp.offer`
  has a single read-only tool, `request_desktop_control`, for hosts that attach
  the real server only after the user switched it on (saves about 4000 tokens
  per request). See
  [docs/mcp.md](docs/mcp.md#letting-the-host-switch-it-off-gate).
- **Images from MCP tools reach vision models** — `ImageContent` (and
  `image/*` blob resources) in an MCP result are passed on as images instead
  of only the `[image: image/png]` placeholder, e.g. the Windows
  `screenshot`. Anthropic gets them inside the `tool_result`, Gemini 3+ inside
  the `functionResponse` (older Gemini models as `inlineData` parts after
  it), OpenAI / generic / Ollama
  as a user message right after the tool messages. Models without
  `supports_vision` get the placeholder plus a "not shown" note. New
  `tools.keep_recent_images` (default 3; older images shrink to their
  placeholder in context and saved session) and `tools.max_image_bytes`
  (default 3 750 000; larger images are dropped with a note). Over ACP the
  image appears on the tool-call card. Own tools can return
  `agent.tools.schema.ToolOutput(text, images)`. Gemini now also receives
  `@file` image attachments, which it silently dropped before.
  See [docs/mcp.md](docs/mcp.md#images).
- **MCP tool annotations drive approvals** — a tool whose server declares
  `readOnlyHint: false` (or `destructiveHint: true` without
  `readOnlyHint: true`) now carries `SideEffect.EXECUTE` in addition to
  `EXTERNAL`, so review mode asks before running it and read-only mode blocks
  it. Read-only and unannotated MCP tools behave as before.
- **`powershell` built-in tool** — runs commands natively on Windows, no WSL
  needed (`agent/tools/builtin/powershell.py`). `pwsh` if installed, else
  Windows PowerShell 5.1; `-NoProfile -NonInteractive -ExecutionPolicy Bypass`
  (process scope), script on UTF-8 stdin with UTF-8 console output so umlauts
  survive, `CREATE_NO_WINDOW`, process-tree kill on timeout, same output
  format and truncation as `bash`. Its description tells the model to write
  PowerShell, not bash. Same safety as `bash`: approval in review mode (ACP
  tool kind `execute`), denied in `read_only`, `denied_commands` /
  `denied_command_patterns`, forced approval under `allowed_paths` in `local`
  mode, plus a new PowerShell-only regex deny-list
  `safety.denied_powershell_patterns` (recursive deletes of drive roots /
  system folders / user profiles, registry hive deletes, machine-wide
  `Set-ExecutionPolicy`, `Format-Volume`, `Clear-Disk`, `Stop-Computer`,
  `irm … | iex`, `-EncodedCommand`, …). Registered under the `local` and
  `windows` sandbox modes only (new `Sandbox.execute_program`); never under
  `wsl` / `linux`. Configure via `tools.powershell.executable` (`"auto"`) and
  `tools.powershell.fallback_for_bash`. A fresh config on a Windows PC without
  bash (`aar init`) enables `powershell` instead of `bash`; an existing config
  that enables `bash` there gets `powershell` in its place. Everywhere bash
  works (Linux, macOS, Windows with WSL) nothing changes. In `windows` mode
  the PowerShell process really runs at Low integrity (typed ctypes calls in
  the helper's new `--exec` path; it fails closed if lowering fails).
- **Skills are auto-readable** — discovered skills (under `~/.aar/skills/`,
  `.agent/skills/`, or `skills_dirs`) now work even when `allowed_paths`
  restricts file tools to the workspace. The agent adds each skill's directory
  to a new read-only policy allowlist (`PolicyConfig.read_only_paths`), so the
  model can `read_file` a skill's instructions without a manual config change.
  Writes to skill files stay denied, and `denied_paths` still takes precedence
  (a credential file under a skills dir is never exposed). New helper
  `agent.core.skills.skill_read_paths`.
- **Extension UI panels** — extensions can register a transport-agnostic
  panel (`UIPanel`: a `UINode` tree + `UIAction` list) via
  `api.register_panel()`. The fixed TUI renders it in the right column behind
  `ctrl+b` (`ExtensionPanel` + `ConfirmModal`; action keys only while the
  panel has focus, destructive actions confirmed, mutating actions refused
  while the agent runs) and re-renders the transcript after an action or
  extension slash command that rewrote `Session.events`. The ACP stdio agent
  exposes the same data through `_aar/panel_list`, `_aar/panel_snapshot`,
  `_aar/panel_action` and pushes `_aar/panel_changed`; the HTTP/SSE transport
  serves them as `GET /sessions/{id}/panels`, `GET /sessions/{id}/panels/{name}`,
  `POST /sessions/{id}/panels/{name}/actions/{action}` plus a `panel_changed`
  SSE event. First consumer: `aar-ext-shadow-branching` 0.3.0.
- **ACP HTTP keeps one `Agent` per session** — extensions (hooks, tools,
  prompt additions, panels) now load once per `session_id` and keep their
  state across runs instead of being rebuilt and discarded on every run.
- **Sub-agents (`spawn_agent`)** — off by default. With `subagents.enabled`
  and profiles under `subagents.agents`, the model can run a nested agent as
  one tool call and gets its final message back. The model only picks a
  profile and writes the task; tools (intersected with the parent's),
  provider, system prompt, step budget and timeout come from config, and the
  child inherits the parent's `safety` block and approver. `max_depth` limits
  nesting, `max_concurrent` caps how many run at once across the process
  (extra spawns wait, a `queued` `SubAgentEvent`). New
  `ToolSpec.policy_confined` exempts such a tool from the forced approval for
  unverifiable shell commands under `allowed_paths`. See
  [docs/configuration.md](docs/configuration.md#sub-agents-spawn_agent) and
  [docs/safety.md](docs/safety.md#sub-agents).
- **Per-tool timeouts, extension tool allowlist, prompt override** —
  `ToolSpec.timeout_s` (`@api.tool(..., timeout_s=900)`) overrides
  `tools.command_timeout` for one slow tool (an image render, a sub-agent).
  `command_timeout` now guards every tool call, and `0` really disables it
  (it used to cancel the handler at once). `tools.enabled_extension_tools`
  keeps only the named extension tools; `system_prompt_override` replaces the
  assembled system prompt. See
  [docs/configuration.md](docs/configuration.md#replacing-the-assembled-prompt).
- **ACP reasoning-effort selector** — Ollama profiles that set
  `reasoning_effort`, and every `qwen3.8` profile, offer a per-session
  *Reasoning effort* option (`xhigh`, `medium`, `low`) in the standard
  `thought_level` category. It applies to the next prompt and leaves the
  config file alone. See
  [docs/acp.md](docs/acp.md#what-the-editor-writes-back).
- **Images in ACP prompts reach the model** — the stdio agent advertises
  `image` prompt capability and passes pasted images to the model (images
  first, then the text) instead of an `[image]` placeholder; images above
  `tools.max_image_bytes` or of another type are left out with a note.
- **MCP server instructions in the system prompt** — a server's
  `instructions` from its `initialize` result are added as a tool guideline
  (`MCP server 'name': …`, at most 2000 characters), so small models learn
  what the server is for. See [docs/mcp.md](docs/mcp.md).
- **The model knows today's date** — the system prompt carries
  `Current date: YYYY-MM-DD`.
- **Rules from an embedding app** — `AAR_EXTRA_RULES` (paths separated by
  `os.pathsep`) adds rules files between the global and the project rules;
  `AAR_NO_GLOBAL_RULES=1` leaves out `~/.aar/rules.md` and `rules.d/`, for
  front-ends that bring their own rules. Both show up in `aar prompt --layers`.
- **Switching extensions off** — `disabled_extensions` in the config, or
  `AAR_DISABLED_EXTENSIONS=a,b` for one process, skips installed extensions in
  every tier without uninstalling them (case-insensitive, `-` equals `_`); a
  disabled project extension never prompts for trust. See
  [docs/extensions.md](docs/extensions.md#switching-extensions-off).
- **Ollama context size from `context_window`** — a profile's
  `context_window` is sent as `num_ctx` unless `extra.num_ctx` is set, so
  Ollama no longer cuts long prompts at its small default context; new
  `aar acp --context-window N`.
- **Windows desktop MCP server: mouse input and web pages** — `click_at` and
  `drag` send real mouse input at positions given as fractions of an element
  or window (canvas, map, slider); `set_text` takes `press_enter` (address
  bar, search box); `read_text` on a browser window returns the page text in
  reading order, paged with `offset`. Window titles match without invisible
  characters or dash variants. See [docs/mcp.md](docs/mcp.md#tools).
- **WSL sandbox: `bubblewrap`, `socat` and host package downloads** — the
  bundled distro profiles and `aar sandbox setup` always install `bubblewrap`
  and `socat` for nested sandbox runtimes; setup now fails when packages
  cannot be installed instead of leaving a half-provisioned distro, and
  `aar sandbox status` shows both. `host_package_download: true` downloads the
  signed Alpine packages on Windows and installs them from a `/mnt/<drive>`
  cache, for networks that block WSL egress. `setup --force` removes a stale
  install folder. See [docs/safety.md](docs/safety.md#wsl--dedicated-wsl2-distro).
- **Web chat sample** (`tools/webchat/`) — a single-file HTML client for
  `aar serve` with SSE streaming, reasoning/tool rendering and a raw event
  panel.
- **Claude 5 sample profiles** — `config/samples/config.json` has
  `claude-opus-5`, `claude-sonnet-5` and `claude-fable-5-1` with adaptive
  thinking, prompt caching and `output_config.effort`.

### Changed
- **`agent-client-protocol` 1.x supported** — the ACP extra now allows
  `>=0.10.0,<2.0` (tested with 0.10.0 and 1.1.0), and `requirements.txt` pins
  1.1.0. Compaction updates and notices need 1.0 or newer; older SDKs fall back
  to text.
- **Dependency baseline refreshed** — the reproducible requirements set now uses the
  latest compatible stable releases, including MCP 1.30.0 (capped below 2.0). The
  Hatchling build backend is now 1.32.4.
- **Extension panels moved to a left sidebar** in the fixed TUI (`#left-col`),
  visible by default so progress can be followed while the agent works, and no
  longer sharing the thinking panel's column. `z` (or a click on the panel
  title) zooms a panel into a near-full-screen `PanelWindow` with per-node
  details, a detail pane and mouse-clickable action buttons; `esc`/`z`/`ctrl+b`
  close it. `tui.layout.extensions.<name>.visible: false` hides a panel.
- The inline TUI renders extension panels as Rich trees: `/panel [name]` shows
  the full tree; after a turn or an extension slash command that changed a
  panel, a compact tree is printed.
- **Tool-result notes** — `add_tool_result_note(event, text)` from a
  `tool_result` hook attaches a display-only line (`ToolResult.data["notes"]`,
  never sent to the model) shown under the result in both TUIs and on the
  editor's tool-call card over ACP. The inline TUI no longer reprints changed
  panels after every turn (notes replace that); it still does after an
  extension slash command.
- **ACP slash-command UX** — `api.command(..., hint="[N] [--force]")` is sent
  as `AvailableCommand.input`, so editors show argument placeholders; extension
  replies laid out as plain-text trees are wrapped in a code fence so Markdown
  rendering (Zed) keeps their shape.
- **Extension command replies print literally** in both TUIs (no Rich markup
  parsing — diffs and code contain `[`); replies containing a unified diff get
  +/−/hunk colouring (`tui_utils/ui_tree.reply_lines`). Over ACP, diffs are
  sent in a `diff` code fence and `git --stat` columns in a `text` fence.
- **Fixed TUI panel polish** — nodes that appear in a refresh (a new
  checkpoint, say) are highlighted for a few seconds (`FRESH_SECONDS`); the
  zoomed window's detail pane colours unified diffs (`reply_text`).
- **Panel action previews** — `UIAction.preview(node, ctx)` returns what a
  destructive action would do ("drops 3 checkpoint(s) · 4 files +60 −12");
  the fixed TUI shows it in the confirm dialog (now rendered literally, no Rich
  markup), and ACP clients get it with `preview: true` on `_aar/panel_action`
  / the HTTP action endpoint without running the action.
- Panel contract: `UINode.detail` (secondary text, also in ACP `to_dict`) and
  `UIPanel.describe(node, ctx)` (read-only detail text; `run_ui_describe`).
- Hiding the thinking panel (`ctrl+k`) no longer collapses `#right-col` while
  an extension panel is still visible in it.
- **`acp_terminal` and the pivot guardrail know about `powershell`.** The
  tool's prompt guidelines name the shell tools actually registered ("prefer
  acp_terminal over bash", "… over powershell", "… over bash and powershell")
  with the right reason for each, instead of always talking about bash and
  WSL. The guardrail that nudges the model toward `acp_terminal` counts
  `powershell` failures like `bash` failures (shared counter, hint worded for
  the tool that failed), recognises `is not recognized as`,
  `CommandNotFoundException` and `Cannot find path`, and now also counts a
  shell result that failed with a non-zero `Exit code: N` — the shell tools
  never set `is_error` for a failed command, so the hint could only fire on
  timeouts/exceptions before.
- **Security: `aar serve` and `aar acp --http` require a token.** Every route
  but `/health` needs `Authorization: Bearer …` (generated and printed at
  start, or `--token` / `$AAR_HTTP_TOKEN`; `--no-auth` on loopback only);
  no CORS headers unless `--cors-origin` names an origin; tool calls that
  need approval are denied (`--approval auto` to allow); a `/chat` request's
  `safety` override can only tighten the policy (`--allow-safety-override`);
  public binds need an explicit token. **Existing HTTP clients must send the
  token.** New `serve` extra. See
  [docs/web-api.md](docs/web-api.md#security-model).
- **Tool calls that write or execute run in order** — a batch runs
  concurrently only when every call is read-only or network-only, so
  `write_file` followed by a `bash` that reads the file no longer races.
- **`--provider` takes a profile name** — a key from `providers` selects that
  whole profile (model, `base_url`, `extra`). A provider type other than the
  default profile's starts from fresh defaults instead of inheriting, e.g.,
  Ollama's address and `num_ctx`.
- **`null` for an optional argument means "not given"** — small models often
  send `"x": null` for arguments they mean to omit; the key is dropped and the
  default applies instead of costing a turn on a validation error.
- **Stricter tool argument validation** — a tool schema without an explicit
  `additionalProperties` now rejects undeclared arguments, and a missing
  `jsonschema` package is logged once instead of silently skipping
  validation.
- **Auto-approve patterns name the argument** — `"tool:arg:glob"` (e.g.
  `bash:command:git *`) matches only that argument with `fnmatch`. The old
  `tool:value` form matched any string argument (a `path` that looked like
  `git *` was approved); it is translated for known tools with a deprecation
  warning and skipped for others.
- **Provider errors share one taxonomy** — all providers raise
  `ProviderError` subclasses (`RateLimited`, `Transient`, `AuthFailure`,
  `InvalidRequest`), so retries behave the same everywhere.
- **MCP tools whose name is already taken are prefixed** — over ACP, a
  second server's `click` or `screenshot` is registered as
  `<server>__<name>` instead of failing. See
  [docs/mcp.md](docs/mcp.md#avoid-name-collisions-across-servers).
- **MCP extra requires `mcp>=1.28.1`** — without a floor, resolvers could
  pick ancient releases inside the range of known advisories. A broken
  dependency of an installed `mcp` is now reported as such instead of "install
  `aar-agent[mcp]`".
- `aar acp --http` prints which stdio features it lacks; see
  [docs/acp.md](docs/acp.md#limitations-vs-stdio). `aar extensions inspect`
  lists an extension's UI panels and their actions.

### Fixed
- **Security: symlinks no longer escape `allowed_paths`.** Absolute paths
  were checked lexically only, so a symlink inside the workspace (from a
  cloned repo, an earlier `ln -s` or an MCP tool) reached files outside it or
  in `denied_paths`. A path containing a symlink is now checked again at its
  real target; deny wins.
- **Security: every path argument is checked.** `allowed_paths` /
  `denied_paths` apply to any `READ`/`WRITE` tool (extension tools included),
  following the input schema: arguments named `path`, `*_path`, `paths`,
  `*_paths`, `directory`, `cwd`, … or annotated `"format": "path"` (also on
  array items); each list element is checked. See
  [docs/safety.md](docs/safety.md#which-arguments-are-path-checked).
- **Security: shell deny-list bypasses closed.** `denied_commands` is matched
  on tokens of every simple command (split on `;`, `&&`, `||`, `|`, `&`,
  newlines), with wrappers such as `sudo`/`env`/`xargs` stripped, `sh -c '…'`
  expanded and `rm` flags normalised; `echo "do not shutdown"` no longer
  matches. Pipe-to-shell shapes moved to the new regex list
  `denied_command_patterns`. See
  [docs/safety.md](docs/safety.md#command-deny-list).
- **Security: API keys no longer reach the model's shell.**
  `safety.sandbox.env_denylist_patterns` (default `*_API_KEY`, `*_TOKEN`,
  `*SECRET*`, `*PASSWORD*`, `AWS_*`, `GOOGLE_APPLICATION_CREDENTIALS`) strips
  them in every sandbox mode, and `local` mode now uses the restricted
  environment by default. Stdio MCP servers no longer inherit aar's provider
  keys either (pass one through the server's own `env`). See
  [docs/safety.md](docs/safety.md#environment-variables-in-the-sandbox).
- **Security: project extensions need trust.** `.agent/extensions/*.py` from a
  cloned repo ran unasked. `aar chat` / `aar tui` now ask once (yes / always /
  no; "always" stores a hash of the extension tree in
  `~/.aar/trusted_projects.json`), other transports skip them;
  `--trust-project-extensions`, `AAR_TRUST_PROJECT_EXTENSIONS=1` or
  `trust_project_extensions` opt in. Project extensions can no longer shadow
  installed ones. See
  [docs/extensions.md](docs/extensions.md#project-extension-trust).
- **Security: sandbox hardening.** WSL distro profiles carry a
  `rootfs_sha256` that `aar sandbox setup` verifies before import (unset:
  warning); the WSL sandbox refuses environment variable names that are not
  identifiers (shell injection through `KEY=value`); each Windows sandbox
  uses its own integrity helper file, so closing one no longer deletes the
  helper of another.
- **Shell timeouts no longer hang.** Killing a timed-out command now kills its
  whole process tree (process group on POSIX, job object first on Windows)
  and the final read is bounded, so a child holding the pipe open cannot
  block the agent. The model's `bash(timeout=…)` is capped at
  `tools.command_timeout` (3600 s when that is `0`).
- **Reloading a session over ACP replaces its MCP bridge.** Loading or
  resuming sessions back and forth stacked bridges: tools registered twice,
  failed the third time, and old server processes kept running.
- **One broken MCP server no longer drops all MCP tools over ACP.** A server
  that cannot start or list its tools is skipped and named in an error
  message; the others keep working.
- **Gemini tool use** — thought signatures are kept on function calls and
  sent back (Gemini 3 rejects multi-step tool use without them); tool schemas
  go out as `parametersJsonSchema`, so MCP schemas with `$schema` / `$defs`
  are accepted; HTTP errors are typed (rate limit, auth, transient) and carry
  the body and request id. `GEMINI_API_KEY` is read for `--provider gemini`,
  and unknown provider types no longer pick up `ANTHROPIC_API_KEY`.
- **Ollama: answers cut off at `max_tokens` are recovered when streaming.**
  The streaming path dropped `done_reason`, so a reply that hit the limit
  (e.g. while thinking) ended the run silently instead of triggering the
  max-tokens recovery.
- **Ollama: Mistral tool calls written as text run.** Ministral / Mistral
  Small sometimes write `name[ARGS]{…}` without the `[TOOL_CALLS]` token;
  an answer consisting only of such calls to offered tools is now executed.
- **The loop continues when the model stops mid-reasoning** — a turn that
  ends with reasoning but no answer and no tool call gets a "continue"
  follow-up (premature-end guardrail) instead of ending the run. See
  [docs/agent_loop.md](docs/agent_loop.md#4-premature-end-turn-recovery).
- **Streams that end without a final frame** (Anthropic, OpenAI, generic,
  Ollama) still deliver their accumulated tool calls; Ollama and Gemini
  tool-call ids are unique across turns.
- **Blocked tool calls keep the message order** — when a hook or policy
  blocked some calls of a batch, results could precede their `tool_use`,
  which providers reject.
- **`/model` switches apply everywhere** — token budget, cost and the
  `max_tokens` cap now follow the new provider.
- **Sessions are saved atomically** (temp file + replace), a corrupt line no
  longer stops loading, and sessions saved by older versions no longer crash
  the guardrails.
- **Web API (`aar serve`)** — concurrent requests without a session id no
  longer share one session, a client disconnect cancels the run, and
  malformed JSON returns 400 instead of 500.
- **`aar init` from a pip install** writes `~/.aar/rules.md` and
  `config.example.json` again (the templates were missing from the wheel) and
  says so when a template is missing.
- **Redirected output on Windows** — `aar run … > log` no longer crashes with
  `UnicodeEncodeError` on a cp1252 pipe.
- Smaller fixes: the `companion_status` tool crashed when called; the fixed
  TUI's git probe ran at half rate; `aar install` reported success whenever
  any installed package had extension entry points; repeated
  `configure_logging(log_file=…)` duplicated lines; Anthropic prompt caching
  modified the caller's tool list.
- **Programs started by the Windows desktop server stay open.** The MCP SDK
  runs stdio servers in a job object that kills all children when the server
  stops, so a program opened with `launch_app` (and its unsaved work) closed
  with the conversation. `launch_app` now starts programs through Explorer.
- **Ollama reasoning effort had no effect** — `extra.reasoning_effort` was sent
  as `options.reasoning_effort`, which Ollama drops ("invalid option
  provided"). It is now sent as the `think` value (`"think": "low"`), the
  only place Ollama reads it. Fixes the ACP reasoning-effort selector for
  Qwen3.8 and makes it work for Qwen4.
- **`bash` in `windows` sandbox mode really runs at Low integrity.** The
  helper's shell path used untyped ctypes calls whose failure was ignored, so
  `bash` kept the agent's own integrity level and could write to
  `%USERPROFILE%` (verified in Windows Sandbox: S-1-16-12288, write
  succeeded). It now uses the same typed lowering as `powershell` and fails
  closed: if lowering fails the command is not run (exit code 1,
  `aar sandbox: could not lower the integrity level`) instead of running
  unprotected.
- **`tests/test_safety.py::TestLinuxSandbox` no longer breaks the test run.**
  One test called the Landlock `preexec_fn` in the pytest process itself,
  restricting pytest to read-only, so every later test failed to create its
  temp dir (a full run on Linux showed hundreds of errors). The closure now
  runs where the sandbox runs it, in a child via `preexec_fn`. The fallback
  test hidden behind it asserted the wrong log wording and is fixed too.
- **Failed MCP tool calls are reported as failures.** A result the server
  marked `isError` used to come back as ordinary output; the bridge now
  raises `MCPToolError` with the server's message, so the call shows up as a
  tool error (`is_error=True`) in the TUIs, over ACP and to the model.
- ACP HTTP `GET /runs/{run_id}/events` returned 404 for every run — the
  generic `GET /runs/{run_id}` branch matched first and rejected the path.
- **Provider refusals are no longer mistaken for the model giving up.** A
  safety classifier declining a request (Anthropic `stop_reason="refusal"` on
  Claude Opus 4.7+, OpenAI `finish_reason="content_filter"`) mapped to
  `end_turn` with empty content, so the premature-end guardrail retried it
  twice before stopping — three calls, and the refusal category was
  discarded. New `StopReason.REFUSAL` terminates the loop immediately and
  emits a non-recoverable `ErrorEvent` naming the category and explanation
  from the provider's `stop_details`. Unknown stop reasons now fall back to
  `end_turn` inside each provider instead of leaking a raw provider string,
  and `stop_sequence` / `pause_turn` are mapped explicitly.
- **Streaming no longer discards the provider's stop reason.** The stream
  consumer inferred it purely from whether tool calls arrived, which cannot
  distinguish a refusal (or a `max_tokens` cut-off) from a normal `end_turn`.
  `StreamDelta` gained `stop_reason` / `stop_details`, set by the Anthropic
  provider on the terminal delta; providers that leave them unset keep the
  previous inference.
- Pricing entries added for Claude Opus 5, Sonnet 5, Fable 5 and 5.1. Opus 4.7
  and 4.8 had no entry and fell through to the `claude-opus-4` prefix, which
  over-reported their cost threefold.

---

## [0.4.0] - 2026-06-10


### Added

#### Core / Prompting
- **Skills** — lazy-loaded instruction modules discovered from `~/.aar/skills/`
  and `.agent/skills/`. Each skill is a `.md` file with YAML frontmatter; the
  loader validates them and renders an `<available_skills>` section into the
  system prompt. New module `agent/core/skills.py`.
- **Tool-aware system prompt** — `ToolSpec` gained `prompt_snippet: str` and
  `prompt_guidelines: list[str]`. The registry harvests both
  (`get_prompt_snippets()`, `get_prompt_guidelines()`) and `build_system_prompt`
  inserts an "Available tools" + "Guidelines" layer between the base prompt and
  the rules. `_rebuild_system_prompt()` is called after built-ins and again
  after extension tools register. All seven built-ins ship snippets; `grep`
  carries guidelines distinguishing it from `find_files`.
- **LLM-based context compaction** — new `agent/core/compaction/` package with
  token estimation, cut-point detection, structured summarization, and
  file-operation tracking. New `"compact"` context strategy keeps the first +
  last N messages and inserts a summary marker for dropped middle turns.
- **Two new built-in tools**: `grep` (regex content search) and `find_files`
  (glob path search); both promoted to ACP.
- **`aar prompt --layers`** — shows ordered prompt sources with file paths,
  character counts, and skipped files.

#### Providers
- **Multi-provider configuration** — all providers now live in one config
  file; `cfg.resolve_provider()` returns the active one. The `/model` slash
  command lists, shows, and switches the active provider mid-session
  (`/model`, `/model <key>`, `/model <vendor>/<model>` for ad-hoc switches).
- **`ProviderSwitchEvent`** — typed Pydantic event emitted on every switch;
  surfaced in CLI + TUI transports.
- **Capability mismatch warning** — switching to a provider that lacks tools
  or vision support raises a structured warning before proceeding.
- **Token / cost tallies persisted** — `session_store` saves and restores the
  running totals so resumed sessions stay cost-aware.
- **Configurable timeout precedence** — explicit `timeout` overrides
  `read_timeout`; `read_timeout=null` disables the read timeout entirely
  (useful for slow local models).

#### ACP / Zed
- **`agent-client-protocol` 0.10.0** support — new `message_id` field on
  prompts, `additional_directories` on `session/new`.
- **Extension slash commands** are now populated correctly over ACP.
- **MCP server bridge** — stdio + HTTP MCP servers passed in `session/new` are
  started and their tools registered for the lifetime of that session.

#### TUI
- **Context bar** in the fixed TUI header: `ctx: ████████░░░░ 4.1k/8.2k`,
  reflecting live token usage; visible in all modes (chat / log / thinking).
- **Queued prompts** — typing while the agent is busy queues prompts which
  auto-dispatch when the loop becomes idle. New transport-agnostic
  `agent/transports/prompt_queue.py`.
- **Companion** — kaomoji digital companion widget in the fixed-TUI header;
  progress saved as session metadata. Decoupled from `compact()` via the
  `on_prune` hook.
- **Status bar refresh** on `/model` provider switch.

#### Extensions
- **Plugin extension system** — new `agent/extensions/` package (`api`,
  `loader`, `manager`, `contrib/`). Documented in `docs/extensions.md`.
  `aar init` now scaffolds an example extension configuration.
- **`aar install <package>`** CLI command — installs an extension from PyPI
  or a local path via `pip install`.
- **`aar extensions list` / `aar extensions inspect <name>`** — inspect what
  extensions are discovered and what they register (events, tools,
  commands).
- **Pipeline transforms in `fire_event()`** — handlers can transform events;
  results are chained sequentially through the pipeline.
- **Async handler errors are logged** instead of silently swallowed by
  fire-and-forget tasks.

#### Dev / CI
- **VSCode integration** — `.vscode/` configuration + launch profiles.
- **`scripts/analyze_tokens.py`** — offline analysis of a session's token
  usage.
- **Sonnet 4.6 benchmark** added under `scripts/benchmarks/`.

### Changed

- **`/fork` slash command renamed to `/branch`.**
- **Sample config consolidation** — obsolete provider-specific config files
  removed; all providers sit in one config.
- **Provider config isolation** — added a guard that prevents general
  provider config from being forwarded to specific provider constructors.
- **Rate-limit resilience** — provider runner adds jitter to retry backoff
  and gains a structured `RateLimited` recovery path (Fix A + B in
  `agent/core/provider_runner.py`).
- **Rules / system prompt** — added a parallelism nudge encouraging the model
  to batch independent writes into a single response; `rules.md` trimmed to
  the essentials.
- **ACP session init** — small delay added after session creation so editors
  have time to register tool / command lists before the first prompt.
- **Large-file handling** — improved truncation, summarization, and read
  budgets when tools encounter very large files.
- **`aar init`** — now copies `rules.md` and extension configuration
  examples; recognises `wsl_user` and `restrict_to_workspace` profile fields.

### Fixed

- **Zed launcher scripts** — `scripts/zed/launch.sh` and `launch.cmd` no
  longer attempt `pip install aar-agent>=X.Y.Z` from PyPI (the package is
  not yet published, so the install silently 404'd on first run for any
  user who didn't already have `aar` on `$PATH`). The scripts now hard-error
  with a clear message pointing at the supported source install
  (`pip install git+https://github.com/fischerf/aar.git@v0.4.0`). See
  `docs/pypi-release.md` for the plan to re-enable the PyPI fallback once
  the package is published.
- **Truncated tool calls under `max_tokens`** — loop detects
  `stop_reason="tool_use"` + `output_tokens` at cap + unparsable JSON and
  routes the call through the existing `max_tokens` recovery path. Previously
  the broken tool call was forwarded to the dispatcher, producing repeated
  `invalid_arguments` errors and silently burning the token budget. New
  helper `detect_truncated_tool_call` is provider-agnostic and reuses
  `guardrails.max_tokens_recoveries`; once recoveries are exhausted the loop
  aborts with a clear error naming the offending tool.
- **MCP stdio cancel-scope mismatch** — `MCPClient.__aenter__` /
  `__aexit__` now run in the same `asyncio.Task` (previously `__aexit__`
  could fire from a different RPC dispatcher task or the async-generator GC,
  triggering `Attempted to exit cancel scope in a different task` on shutdown
  or session close).
- **Write-approval deadlock** — batched `write_file` calls under
  `require_approval_for_writes: true` no longer race past `is_auto_approved()`
  and block five threads on `console.input()` simultaneously. Approvals are
  now serialised through the policy engine.
- **`aar_ext_inspect` tests** — skipped cleanly when the extension package
  isn't installed, instead of erroring on import.
- **Large-file edits** — assorted fixes around partial-read truncation and
  off-by-one line markers.
- **Misc** — LF line-ending normalisation in repo, several lint fixes,
  documentation gaps closed.

---

## [0.3.2] - 2026-04-22

### Added

#### Providers
- **Gemini provider** - Google Gemini Pro and Flash support via the official `google-genai` SDK
  and a custom HTTP backend (`aar/providers/gemini.py`); documented in `docs/providers_gemini.md`.

#### ACP / Zed Integration
- **Official ACP SDK transport** - `aar acp` now uses the `agent-client-protocol` Python SDK for
  Zed stdio communication; HTTP/SSE mode remains available via `aar acp --http`.
- **Full session lifecycle** - `load_session`, `list_sessions`, `close_session`, `fork_session`,
  `resume_session`, and `set_mode` / `set_config_option` implemented in the ACP stdio transport.
- **Session mode and config discovery** - `new_session` and `load_session` return
  `modes=SessionModeState` and `config_options` derived from `SafetyConfig` (auto / review /
  read-only; `auto_approve_writes`, `auto_approve_execute`, `read_only` toggles).
- **Thinking and tool-call event streaming** - `ReasoningBlock` emits `AgentThoughtChunk`;
  `ToolCall` emits `ToolCallStart`; `ToolResult` emits `ToolCallProgress`.
- **`@`-mention context support** - `_extract_text` handles `ResourceContentBlock` (URI links)
  and `EmbeddedResourceContentBlock` with `TextResourceContents`.
- **`acp_terminal` built-in tool** - registers only when the client advertises
  `ClientCapabilities(terminal=True)` during `initialize`.
- **Approval process for ACP** - tool calls can be approved or rejected from the editor UI;
  `acp_approval_timeout` config field (default: wait forever, validated against neg/NaN/inf/bool).
- **Slash commands** (`/status`, `/tools`, `/policy`) available in Zed and returned via
  `AvailableCommandsUpdate` on session open.
- **MCP server bridge in ACP** - stdio and HTTP MCP servers passed in `session/new` are started
  and their tools registered for the lifetime of that session.
- **Plan update notifications** - ACP clients receive live plan/step updates during tool execution.
- **SSE byte framing** - `data: <json>\\n\\n` framing verified by new wire-level tests.
- **VSCode integration** - `.vscode/` configuration and launch profiles for local development.

#### Sandbox
- **Docker sandbox** - run agent tools inside an isolated Docker container.
- **Linux Landlock sandbox** - process isolation using Linux kernel >= 5.13 Landlock LSM.
- **Windows Job Object sandbox** - process isolation using Windows Job Objects.
- **Distro profiles** - predefined WSL distro setup profiles shipped with the package under
  `agent/data/distros/`; `aar sandbox setup` reads them automatically.
- **`aar sandbox status`** - new subcommand to inspect config and live distro state.

#### TUI
- **File picker** - `@` in the fixed TUI input opens a modal file browser.
- **Log viewer** - `aar tui --fixed` now includes a dedicated log viewer panel.
- **`think`/channel tag handling** - inline `<think>` and channel tags parsed in the input stream.

#### Core / CLI
- **`aar prompt --layers`** - shows ordered prompt sources with file paths, character counts,
  and skipped files.
- **Configurable provider timeout** - `provider_timeout` field in config.
- **Configurable command timeout** - `command_timeout` for bash/shell tool calls (raised defaults).
- **Budget proximity warning** - core loop emits a warning when approaching the token/cost budget.
- **Guardrails** - configurable guardrail rules (Opus-style) for autonomous loop safety.
- **Search directories for prompt extensions** - additional system prompt directories configurable.
- **Misconfiguration warnings** - startup checks warn on likely config errors.
- **`jsonschema`** added as a core dependency.

### Changed

- **ACP transport refactored** - split into `agent/transports/acp/stdio.py`,
  `agent/transports/acp/http.py`, and `agent/transports/acp/common.py`.
- **Core loop refactored** - cleaner separation between run logic and event dispatch.
- **Sandbox modes reworked** - unified config model covering WSL, Docker, Landlock, Job Object.
- **Agent timeout** - default changed to infinite (no hard cutoff); configurable per-session.
- **WSL setup timeout** - raised to 600 s to accommodate large package installs.
- **ToolResult error prefixes** - unified format `Error [<category>]: ...` across all tools.
- **`Provider.stream()` fallback** - replays text, reasoning, and tool calls with terminal
  metadata when the underlying stream errors mid-response.
- **Path normalization** - `_normalize_path` handles UNC paths, lowercase drive letters, and
  `.`/`..` collapse on both Linux and Windows.
- **Workspace escape guard** - `cwd` is validated to stay inside the configured workspace in
  `WslDistroSandbox.execute`.
- **System prompt for Alpine WSL** - expanded with Alpine-specific shell idioms.
- **Autonomous loop** - enhanced step sequencing and recovery logic.
- **Dependencies updated** - `pydantic`, `httpx`, `rich`, `textual`, `anthropic`, `openai`,
  `google-genai`, `mcp`, `agent-client-protocol` all updated to latest compatible versions.

### Fixed

- **ACP session load/resume** - `load_session` was silently no-op; now correctly restores
  persisted sessions and replays message history to the client before resolving.
- **ACP session listing** - `list_sessions` reads all `.jsonl` files and returns `SessionInfo`
  with title derived from the first assistant message.
- **ACP unknown session on `prompt`** - creates a fresh session instead of crashing.
- **Stream chunk finalisation** - `StreamChunk(finished=True)` now always fires even when the
  stream raises mid-way (wrapped in `try/finally`).
- **Safety/approval edge cases** - fixed races and missing approval callbacks in the policy engine.
- **ACP concurrent prompt rejection** - a second `prompt` on the same session while one is
  in-flight is now correctly rejected with an error response.
- **Keybinds** - external keybind configuration removed (caused setup issues); bindings are now
  defined in code via `agent/transports/keybinds.py`.

---

## [0.3.1] - 2026-04-11

Initial public release with Anthropic, OpenAI, Ollama, and generic provider support; Rich TUI;
Textual full-screen TUI; web API (ASGI/SSE); basic WSL sandbox; JSONL session persistence;
MCP bridge; token budget and cost tracking.

---

## [0.3.0] - 2026-04-06

Internal release.

---

## [0.2.1] - 2026-03-28

Internal release.

---

## [0.2.0] - 2026-03-20

Internal release.

---

[0.5.1]: https://github.com/fischerf/aar/compare/v0.5.0...v0.5.1
[0.5.0]: https://github.com/fischerf/aar/compare/v0.4.0...v0.5.0
[0.4.0]: https://github.com/fischerf/aar/compare/v0.3.2...v0.4.0
[0.3.2]: https://github.com/fischerf/aar/compare/v0.3.1...v0.3.2
[0.3.1]: https://github.com/fischerf/aar/compare/v0.3.0...v0.3.1
[0.3.0]: https://github.com/fischerf/aar/compare/v0.2.1...v0.3.0
[0.2.1]: https://github.com/fischerf/aar/compare/v0.2.0...v0.2.1
[0.2.0]: https://github.com/fischerf/aar/releases/tag/v0.2.0