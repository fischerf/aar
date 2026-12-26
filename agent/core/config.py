"""Agent configuration."""

from __future__ import annotations

import json
import os
import platform
import shutil
from collections.abc import Sequence
from datetime import date
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field, model_validator

from agent.core.guardrails import GuardrailsConfig

_WINDOWS_BASH_SHELL_LINE = (
    "Shell: commands run via WSL (bash -c). Standard bash/Unix commands work"
    " (ls, cat, grep, find, pwd, …)."
)


def _windows_shell_lines(shell_tools: Sequence[str] | None) -> list[str]:
    """Describe the shell tool(s) on a Windows host outside the WSL sandbox.

    *shell_tools* is the set of shell tools actually registered; ``None``
    (not known yet, e.g. the prompt built at config load) keeps the bash text.
    """
    if shell_tools is None:
        return [_WINDOWS_BASH_SHELL_LINE]
    tools = set(shell_tools)
    if {"bash", "powershell"} <= tools:
        return [
            (
                "Shell: two shell tools. `powershell` runs commands natively on Windows"
                " (PowerShell syntax: Get-ChildItem, Get-Content, Select-String, $env:NAME)."
                " `bash` runs bash -c through WSL or Git Bash (Unix commands)."
            ),
        ]
    if "powershell" in tools:
        return [
            (
                "Shell: the `powershell` tool runs commands natively on Windows in PowerShell."
                " There is no bash or WSL: use PowerShell cmdlets and syntax (Get-ChildItem,"
                " Get-Content, Select-String, Copy-Item, $env:NAME), not Unix commands."
            ),
        ]
    if "bash" in tools:
        return [_WINDOWS_BASH_SHELL_LINE]
    return []


def _default_system_prompt(
    sandbox_mode: str = "",
    wsl_distro: str = "",
    system_prompt_hint: str = "",
    shell_tools: Sequence[str] | None = None,
) -> str:
    """Generate a base system prompt with OS, cwd, and shell context."""
    os_name = platform.system()  # "Windows", "Linux", "Darwin"
    cwd = str(Path.cwd())

    lines = [
        "You are a helpful assistant with access to tools.",
        "",
        f"Operating system: {os_name}",
        f"Working directory: {cwd}",
        # Models only know their training cutoff; reports, letters and searches
        # need today's date ("Stand: …", "Erstellt am …").
        f"Current date: {date.today().isoformat()}",
    ]

    if os.name == "nt":
        if sandbox_mode == "wsl":
            sandbox_desc = system_prompt_hint if system_prompt_hint else "Linux sandbox."
            lines += [
                "",
                f"Sandbox: commands run inside a dedicated WSL2 distro ({wsl_distro!r}).",
                sandbox_desc,
                "Shell: sh (POSIX). Standard Unix commands work (ls, cat, grep, find, pwd, …).",
                (
                    "File paths for the file tools are Windows paths: absolute"
                    " (C:\\folder\\file.txt) or relative to the working directory"
                    " (.\\file.py, subdir\\file.py)."
                ),
                (
                    "A Unix-style absolute path like /file.py resolves to the drive root on"
                    " Windows, not to the working directory."
                ),
            ]
        else:
            lines += [
                "",
                *_windows_shell_lines(shell_tools),
                (
                    "File paths for the file tools are Windows paths: absolute"
                    " (C:\\folder\\file.txt) or relative to the working directory"
                    " (.\\file.py, subdir\\file.py)."
                ),
                (
                    "A Unix-style absolute path like /file.py resolves to the drive root on"
                    " Windows, not to the working directory."
                ),
            ]
    else:
        from agent.safety.sandbox import posix_shell

        lines.append(f"Shell: {posix_shell()}")

    return "\n".join(lines)


#: Extra rules files (os.pathsep-separated) added after the global rules.
EXTRA_RULES_ENV = "AAR_EXTRA_RULES"
#: "1" / "true" / "yes": leave out ~/.aar/rules.md and ~/.aar/rules.d/*.md.
NO_GLOBAL_RULES_ENV = "AAR_NO_GLOBAL_RULES"


def _env_flag(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in {"1", "true", "yes", "on"}


#: Project guides written for coding agents, looked up in the working directory. Only
#: the first one that exists is loaded: projects that have both usually let one point
#: to the other.
DEFAULT_PROJECT_DOC_FILES = ("AGENTS.md", "CLAUDE.md")
#: Longer guides are cut in the prompt; the model reads the rest with ``read_file``.
PROJECT_DOC_MAX_CHARS = 32_000


def _project_doc_layer(names: Sequence[str]) -> PromptLayer | None:
    """Layer for the project guide (``AGENTS.md`` / ``CLAUDE.md``); None when switched off."""
    if not names:
        return None
    for name in names:
        path = Path.cwd() / name
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8-sig", errors="replace").strip()
        if not text:
            continue
        note = "complete, no need to read it again"
        if len(text) > PROJECT_DOC_MAX_CHARS:
            total = len(text)
            text = text[:PROJECT_DOC_MAX_CHARS].rstrip()
            note = f"first {len(text)} of {total} characters; read the file for the rest"
        return PromptLayer(
            "project-doc", str(path), path, f"Project guide from {name} ({note}):\n\n{text}", True
        )
    return PromptLayer("project-doc", " / ".join(names), Path.cwd() / names[0], "", False)


#: Last layer of an unattended run (``aar run``), so that it wins over rules about asking.
UNATTENDED_PROMPT = """\
One-shot run: nobody reads along, and no further user message will come.
- Do not end with a question or an offer, and do not leave steps of the task to the user. Where \
details are missing, make a reasonable assumption, do the work and name the assumption in your report.
- Set up what the task needs (files, settings, services) yourself.
- Leave out only what would destroy data or go beyond the task, and say so in the report."""


class PromptLayer:
    """One contributing layer of the assembled system prompt."""

    __slots__ = ("label", "source", "path", "text", "loaded")

    def __init__(self, label: str, source: str, path: Path | None, text: str, loaded: bool) -> None:
        self.label = label  # short tag, e.g. "aar-system", "global", "project-d"
        self.source = source  # human description, e.g. "~/.aar/rules.md"
        self.path = path  # absolute Path or None for built-in
        self.text = text  # actual content (empty string if not loaded)
        self.loaded = loaded  # False when file was missing / skipped


def _collect_layers(
    project_rules_dir: Path | None = None,
    sandbox_mode: str = "",
    wsl_distro: str = "",
    system_prompt_hint: str = "",
    tool_snippets: dict[str, str] | None = None,  # deprecated — ignored
    tool_guidelines: list[str] | None = None,
    skills_text: str | None = None,
    shell_tools: Sequence[str] | None = None,
    project_doc_files: Sequence[str] = DEFAULT_PROJECT_DOC_FILES,
    unattended: bool = False,
) -> list[PromptLayer]:
    """Return all prompt layers in assembly order, including missing ones."""
    layers: list[PromptLayer] = []

    base_text = _default_system_prompt(
        sandbox_mode=sandbox_mode,
        wsl_distro=wsl_distro,
        system_prompt_hint=system_prompt_hint,
        shell_tools=shell_tools,
    )
    layers.append(PromptLayer("aar-system", "[built-in]", None, base_text, True))

    # Tools layer — only behavioural guidelines (snippets are redundant with
    # the JSON tool schemas the provider already sends).
    if tool_guidelines:
        guidelines_text = "\n".join(["Tool guidelines:"] + [f"- {g}" for g in tool_guidelines])
        layers.append(PromptLayer("tools", "[built-in]", None, guidelines_text, True))

    # Skills layer — available skill names and descriptions for on-demand loading
    if skills_text:
        layers.append(PromptLayer("skills", "[built-in]", None, skills_text, True))

    global_dir = Path.home() / ".aar"

    global_rules = global_dir / "rules.md"
    if _env_flag(NO_GLOBAL_RULES_ENV):
        # An app embedding aar (e.g. Aar Desktop) brings its own rules; the
        # user's CLI rules (~/.aar/rules.md, a coding-agent template) don't fit.
        layers.append(
            PromptLayer(
                "global", f"{global_rules} (off: {NO_GLOBAL_RULES_ENV})", global_rules, "", False
            )
        )
    else:
        layers.append(
            PromptLayer(
                "global",
                str(global_rules),
                global_rules,
                global_rules.read_text(encoding="utf-8").strip() if global_rules.is_file() else "",
                global_rules.is_file(),
            )
        )

        for extra in sorted((global_dir / "rules.d").glob("*.md")):
            layers.append(
                PromptLayer(
                    "global-d",
                    str(extra),
                    extra,
                    extra.read_text(encoding="utf-8").strip(),
                    True,
                )
            )

    # Rules files handed over by the host application (AAR_EXTRA_RULES, separated
    # by os.pathsep), between the global and the project rules.
    for raw in os.environ.get(EXTRA_RULES_ENV, "").split(os.pathsep):
        if not raw.strip():
            continue
        path = Path(raw.strip()).expanduser()
        text = path.read_text(encoding="utf-8").strip() if path.is_file() else ""
        layers.append(PromptLayer("extra", str(path), path, text, bool(text)))

    # Before the project rules, so that .agent/rules.md can override it.
    project_doc = _project_doc_layer(project_doc_files)
    if project_doc is not None:
        layers.append(project_doc)

    rules_dir = project_rules_dir if project_rules_dir is not None else Path(".agent")
    base = Path.cwd() / rules_dir

    project_rules = base / "rules.md"
    layers.append(
        PromptLayer(
            "project",
            str(project_rules),
            project_rules,
            project_rules.read_text(encoding="utf-8").strip() if project_rules.is_file() else "",
            project_rules.is_file(),
        )
    )

    for extra in sorted((base / "rules.d").glob("*.md")):
        layers.append(
            PromptLayer(
                "project-d",
                str(extra),
                extra,
                extra.read_text(encoding="utf-8").strip(),
                True,
            )
        )

    if unattended:
        layers.append(PromptLayer("one-shot", "[built-in]", None, UNATTENDED_PROMPT, True))

    return layers


def build_system_prompt(
    project_rules_dir: Path | None = None,
    sandbox_mode: str = "",
    wsl_distro: str = "",
    system_prompt_hint: str = "",
    tool_snippets: dict[str, str] | None = None,  # deprecated — kept for back-compat
    tool_guidelines: list[str] | None = None,
    skills_text: str | None = None,
    shell_tools: Sequence[str] | None = None,
    project_doc_files: Sequence[str] = DEFAULT_PROJECT_DOC_FILES,
    unattended: bool = False,
) -> str:
    """Assemble the system prompt from base + global rules + project rules.

    *shell_tools* names the registered shell tools (``bash``, ``powershell``)
    so the base layer describes the shell the model actually has; ``None``
    keeps the historical per-OS text.

    Layers (all optional except base):
      1. Base             — runtime facts (OS, cwd, shell)
      2. Tools            — behavioural guidelines only (tool schemas are sent
                            separately via the provider's ``tools`` parameter)
      3. Skills           — available skill names for on-demand loading
      4. Global           — ~/.aar/rules.md (user-wide preferences)
      5. Global drop-ins  — ~/.aar/rules.d/*.md (sorted; add files here for env-specific rules)
                            (4 + 5 are skipped when $AAR_NO_GLOBAL_RULES is set)
      6. Extra            — files in $AAR_EXTRA_RULES (os.pathsep-separated; set by
                            an embedding app such as Aar Desktop)
      7. Project guide    — the first of *project_doc_files* in the working directory
                            (AGENTS.md, else CLAUDE.md; an empty list switches it off)
      8. Project          — <project_rules_dir>/rules.md (project-specific instructions)
      9. Project drop-ins — <project_rules_dir>/rules.d/*.md (sorted)
     10. One-shot         — only with *unattended* (``aar run``): nobody answers questions
    """
    layers = _collect_layers(
        project_rules_dir=project_rules_dir,
        sandbox_mode=sandbox_mode,
        wsl_distro=wsl_distro,
        system_prompt_hint=system_prompt_hint,
        tool_snippets=tool_snippets,
        tool_guidelines=tool_guidelines,
        skills_text=skills_text,
        shell_tools=shell_tools,
        project_doc_files=project_doc_files,
        unattended=unattended,
    )

    return "\n---\n".join(layer.text for layer in layers if layer.loaded)


class ProviderConfig(BaseModel):
    name: str = "anthropic"
    model: str = "claude-sonnet-4-6"
    api_key: str = ""
    base_url: str = ""
    max_tokens: int = 4096
    temperature: float = 0.0
    context_window: int | None = None  # overrides AgentConfig.context_window when set
    token_budget: int | None = None  # overrides AgentConfig.token_budget when set
    cost_limit: float | None = None  # overrides AgentConfig.cost_limit when set
    response_format: str = ""  # "" | "json" | "json_schema"
    json_schema: dict = Field(default_factory=dict)  # schema when response_format="json_schema"
    extra: dict = Field(default_factory=dict)


class PowerShellToolConfig(BaseModel):
    """Settings for the built-in ``powershell`` tool (native Windows shell, no WSL).

    The tool is registered when ``"powershell"`` is in ``enabled_builtins`` (or
    stands in for a missing bash, see ``fallback_for_bash``), an executable
    resolves, and the sandbox mode runs host programs (``local``, ``windows``;
    not ``wsl`` or ``linux``).
    """

    # "auto" → on Windows ``pwsh`` (PowerShell 7) if on PATH, else Windows
    # PowerShell 5.1 (``powershell.exe``); elsewhere nothing, so the tool only
    # appears on Linux/macOS when set explicitly. Otherwise a program name
    # looked up on PATH ("pwsh", "powershell") or an absolute path.
    executable: str = "auto"
    # On Windows, when "bash" is enabled but no bash is installed (no WSL, no
    # Git Bash) and the sandbox mode is not "wsl", register powershell in its
    # place, so configs written for WSL machines still get a working shell.
    fallback_for_bash: bool = True


def _default_shell_builtin() -> str:
    """The shell tool a fresh config enables on this host.

    ``bash`` wherever it can run — Linux, macOS, and Windows with WSL or Git
    Bash — so existing setups are unchanged; ``powershell`` on a Windows PC
    with no bash at all (a typical office PC without WSL).
    """
    if os.name == "nt" and shutil.which("bash") is None:
        return "powershell"
    return "bash"


def _default_enabled_builtins() -> list[str]:
    return [
        "read_file",
        "write_file",
        "edit_file",
        "list_directory",
        _default_shell_builtin(),
        "grep",
        "find_files",
    ]


class ToolConfig(BaseModel):
    # The shell entry is ``bash``, or ``powershell`` on Windows without bash
    # (see ``_default_shell_builtin``). Both may be listed.
    enabled_builtins: list[str] = Field(default_factory=_default_enabled_builtins)
    # Allowlist for tools contributed by extensions. ``None`` (the default)
    # keeps every extension tool; a list keeps only those names; ``[]`` keeps
    # none. ``enabled_builtins`` does not cover these — an installed extension
    # registers into every agent in the process, sub-agents included.
    enabled_extension_tools: list[str] | None = None
    # Default timeout (seconds) for bash and powershell commands when the model omits the
    # timeout argument. Set higher for long-running tasks (package installs, builds, etc.).
    bash_default_timeout: int = 120
    # Hard outer timeout (seconds) applied by the executor regardless of what the model requests.
    # Should be >= bash_default_timeout; 0 disables the outer guard.
    # Individual tools may override it with ``ToolSpec.timeout_s``.
    command_timeout: int = 300
    # Longest tool result in characters. A longer one keeps its start and its
    # end, where builds and tests report what failed.
    max_output_chars: int = 50_000
    # Lower limit for command output (bash, powershell, acp_terminal), which
    # stays in the context for every later step; 0 = only ``max_output_chars``.
    max_command_output_chars: int = Field(default=16_000, ge=0)
    # Images returned by tools (e.g. an MCP ``screenshot``) go to vision models.
    # ``None`` keeps them until a compaction replaces that part of the session.
    # A number keeps only the images of that many most recent tool results that
    # returned any; older ones shrink to their text placeholder, which changes
    # the history and so breaks the provider's prompt cache. 0 sends none.
    keep_recent_images: int | None = None
    # Largest tool image (decoded bytes) passed on; bigger ones are dropped with
    # a note. The default keeps the base64 payload under Anthropic's 5 MB limit.
    max_image_bytes: int = 3_750_000
    powershell: PowerShellToolConfig = Field(default_factory=PowerShellToolConfig)


# ---------------------------------------------------------------------------
# Per-mode sandbox configuration models
# Each mode has only the settings that apply to it — no shared flat namespace.
# ---------------------------------------------------------------------------


class LocalSandboxConfig(BaseModel):
    """No process isolation — direct subprocess execution (trusted dev environments).

    H2 — ``restricted_env`` defaults to True so the model's shell only sees the
    allow-listed variables, the same as the ``linux`` and ``windows`` modes.
    Set it to False to inherit the full parent environment (the deny-list in
    :class:`SandboxConfig` still applies).
    """

    restricted_env: bool = True
    # None → agent.safety.sandbox.DEFAULT_ALLOWED_ENV_VARS
    allowed_env_vars: list[str] | None = None


class LinuxSandboxConfig(BaseModel):
    """Linux Landlock LSM — write-restricted to workspace. Falls back to env restriction + ulimit on older kernels."""

    workspace: str | None = None  # None → cwd at runtime
    max_memory_mb: int = 512
    # None → agent.safety.sandbox.DEFAULT_ALLOWED_ENV_VARS
    allowed_env_vars: list[str] | None = None


class WindowsSandboxConfig(BaseModel):
    """Windows Job Object (memory/process limits) + Low Integrity Level.

    With ``use_low_integrity`` the workspace folder gets a Low integrity label
    that spreads to everything inside it.  aar only does that for a new/empty
    folder (or one it marked before), never for system or personal folders
    such as the home folder — use a dedicated ``workspace``.
    """

    workspace: str | None = None  # None → cwd at runtime; must be new/empty (see above)
    max_memory_mb: int = 512
    max_processes: int = 10
    use_low_integrity: bool = True
    # Also mark an existing, non-empty workspace (still never system/personal folders).
    allow_existing_workspace: bool = False
    # Ask the user before a folder is marked the first time (approval prompt /
    # ACP permission card). Without an approval callback the answer is "no".
    confirm_workspace_label: bool = True
    # None → agent.safety.sandbox.DEFAULT_ALLOWED_ENV_VARS
    allowed_env_vars: list[str] | None = None


class WslSandboxConfig(BaseModel):
    """Dedicated WSL2 distro sandbox. Commands run via wsl -d <distro> -- <shell> -c <cmd>.

    ``profile`` may point to a JSON file (absolute path or ``~``-expanded) that
    supplies default values for all other fields.  Any field set explicitly in
    the config that references this model overrides the profile value.
    """

    profile: str | None = None  # path to a distro-profile JSON (merged as base defaults)

    distro: str = "aar-sandbox"
    shell: str = "sh"  # shell binary inside the distro
    # Set wsl_user to a non-root account (e.g. "user") to reduce blast radius.
    # The aar-sandbox Alpine distro created by `aar sandbox setup` adds a "user"
    # account; set wsl_user = "user" to run as that account instead of root.
    wsl_user: str | None = (
        None  # Linux user to run commands as inside the distro; None = distro default (often root)
    )
    restrict_to_workspace: bool = (
        True  # use wsl --cd to pin initial cwd; prevents cd-escape in command strings
    )
    workspace: str | None = None  # Windows path, auto-translated to /mnt/…; None → cwd
    # Provisioning fields (used by aar sandbox setup / reset)
    install_path: str | None = None  # None → %LOCALAPPDATA%\aar\wsl-distros\<distro>
    rootfs_url: str = (
        "https://dl-cdn.alpinelinux.org/alpine/v3.23/releases/x86_64/"
        "alpine-minirootfs-3.23.0-x86_64.tar.gz"
    )
    # S6 — Optional SHA-256 of the downloaded rootfs tarball. When set, the
    # download is verified before import and aborted with a loud error on
    # mismatch (a CDN compromise would otherwise install attacker-controlled
    # rootfs). When unset (legacy configs), we log a warning and proceed; the
    # bundled distro profiles in ``config/distros/*.json`` ship a checksum.
    rootfs_sha256: str | None = None
    # Commands run inside the distro before package installation (e.g. enabling extra repos).
    pre_install_commands: list[str] = Field(default_factory=list)
    packages: list[str] = Field(
        default_factory=lambda: ["python3", "py3-pip", "bubblewrap", "socat"]
    )
    # Download Alpine indexes/APKs on Windows, then install from a /mnt/<drive> cache.
    host_package_download: bool = False
    # Template for the package install command; {packages} is replaced with a space-joined list.
    package_install_command: str = "apk add --no-cache {packages}"
    # Overrides auto-detected sandbox description in the system prompt.
    system_prompt_hint: str = ""

    @model_validator(mode="before")
    @classmethod
    def _load_profile(cls, data: Any) -> Any:
        """Merge a distro profile file as base defaults before applying inline values."""
        if not isinstance(data, dict):
            return data
        profile_path = data.get("profile")
        if not profile_path:
            return data
        path = Path(profile_path).expanduser()
        if not path.is_file():
            raise ValueError(f"WslSandboxConfig: profile not found: {path}")
        profile_data: dict = json.loads(path.read_text(encoding="utf-8"))
        profile_data.pop("profile", None)  # don't let the profile reference itself
        merged = {
            **profile_data,
            **{k: v for k, v in data.items() if k != "profile" and v is not None},
        }
        merged["profile"] = str(path)
        return merged


class SandboxConfig(BaseModel):
    """Top-level sandbox configuration.

    Set ``mode`` to choose the sandbox backend, then configure only the
    matching sub-section.  Settings in other sub-sections are ignored.

    Modes:
      local   — no isolation (default, trusted dev)
      linux   — Linux Landlock, write-restricted to workspace (+ ulimit memory cap)
      windows — Windows Job Object + Low Integrity Level (needs its own folder)
      wsl     — dedicated WSL2 distro
      auto    — picks linux (Linux), local (Windows and other); ``windows``
                changes folder permissions and is never chosen implicitly
    """

    mode: str = "local"
    # H2 — Environment variable names (case-insensitive globs) stripped from the
    # child environment in *every* mode, including when ``restricted_env`` is
    # off.  ``None`` uses agent.safety.sandbox.DEFAULT_ENV_DENYLIST_PATTERNS;
    # set to ``[]`` to deliberately expose credentials to the model's shell.
    env_denylist_patterns: list[str] | None = None
    local: LocalSandboxConfig = Field(default_factory=LocalSandboxConfig)
    linux: LinuxSandboxConfig = Field(default_factory=LinuxSandboxConfig)
    windows: WindowsSandboxConfig = Field(default_factory=WindowsSandboxConfig)
    wsl: WslSandboxConfig = Field(default_factory=WslSandboxConfig)

    @model_validator(mode="before")
    @classmethod
    def _coerce_string(cls, data: Any) -> Any:
        """Allow ``"sandbox": "local"`` as shorthand for ``{"mode": "local"}``."""
        if isinstance(data, str):
            return {"mode": data}
        return data


class SafetyConfig(BaseModel):
    read_only: bool = False
    require_approval_for_writes: bool = True
    require_approval_for_execute: bool = True
    denied_paths: list[str] = Field(
        default_factory=lambda: [
            # Unix system files
            "/etc/shadow",
            "/etc/passwd",
            "/etc/sudoers",
            "/etc/sudoers.d/**",
            # Generic secret/credential globs
            "**/.env",
            "**/.env.*",
            "**/credentials",
            "**/credentials.*",
            "**/secrets",
            "**/secrets.*",
            # Key material
            "**/*.pem",
            "**/*.key",
            "**/*.p12",
            "**/*.pfx",
            # SSH
            "**/.ssh/**",
            "**/id_rsa",
            "**/id_dsa",
            "**/id_ecdsa",
            "**/id_ed25519",
            # Cloud provider credential stores
            "**/.aws/**",
            "**/.azure/**",
            "**/.config/gcloud/**",
            # Package manager tokens
            "**/.netrc",
            "**/.npmrc",
            "**/.pypirc",
        ]
    )
    allowed_paths: list[str] = Field(default_factory=lambda: ["<cwd>/**"])
    # Best-effort shell-command deny-list. ``None`` uses
    # ``PolicyConfig.denied_commands``' built-in defaults; a list replaces them.
    denied_commands: list[str] | None = None
    # Regex deny-list matched against the raw command line (download-and-execute,
    # fork bombs — shapes that token matching can't express). ``None`` uses
    # ``PolicyConfig.denied_command_patterns``' defaults; ``[]`` disables them.
    denied_command_patterns: list[str] | None = None
    # Extra regex deny-list for the ``powershell`` tool only (Remove-Item -Recurse
    # C:\, Format-Volume, Stop-Computer, registry hive deletes, …). ``None`` uses
    # ``PolicyConfig.denied_powershell_patterns``' defaults; ``[]`` disables them.
    denied_powershell_patterns: list[str] | None = None
    sandbox: SandboxConfig = Field(default_factory=SandboxConfig)
    log_all_commands: bool = True
    acp_approval_timeout: float = (
        0.0  # seconds the ACP client has to respond; 0 = wait indefinitely
    )


class TUIConfig(BaseModel):
    theme: str = "default"
    layout: dict = Field(default_factory=dict)


class CompactionConfig(BaseModel):
    """LLM-based context compaction settings.

    When enabled, older conversation messages are periodically summarized
    by the LLM and replaced with a structured checkpoint, keeping the
    context within the model's window without simply dropping history.
    """

    enabled: bool = False  # opt-in — triggers an extra LLM call per compaction
    reserve_tokens: int = 16_384  # tokens reserved for the next response
    keep_recent_tokens: int = 20_000  # tokens of recent context to preserve verbatim
    # Ask for the summary inside the running conversation, so a server with a
    # prompt (KV) cache does not read the history again. Off by default: without
    # such a cache the full history costs more input than the shortened copy.
    summarize_in_conversation: bool = False
    # Off by default: truncation rewrites an older tool result every step,
    # which invalidates the provider's prefix/KV cache from that point on
    # (local llama.cpp/Ollama re-prefills tens of thousands of tokens).
    truncate_old_results: bool = False
    truncate_keep_recent: int = 6
    truncate_max_chars: int = 500


class SubAgentProfile(BaseModel):
    """One named agent the model may spawn with the ``spawn_agent`` tool.

    Profiles are declared here rather than chosen by the model: the calling
    model supplies only a profile name and a task, never a tool list, provider
    or path.
    """

    # Shown to the calling model in the tool description — this is how it picks.
    description: str = ""
    # Key into ``AgentConfig.providers``; empty inherits the parent's provider.
    provider: str = ""
    # The child's ``enabled_builtins``. Intersected with the parent's, so a
    # child is never more capable than the agent that spawned it.
    tools: list[str] = Field(default_factory=list)
    # Extension tools the child may keep, as ``ToolConfig.enabled_extension_tools``.
    # ``None`` inherits every installed extension's tools, which is rarely what a
    # single-purpose profile wants.
    extension_tools: list[str] | None = None
    # Replaces the child's assembled system prompt (see ``system_prompt_override``).
    system_prompt: str = ""
    max_steps: int = 20
    # Wall-clock seconds for the whole child run. Applied as the spawn_agent
    # tool's ``timeout_s``, so it is not clipped by ``tools.command_timeout``.
    timeout: int = 600


class SubAgentConfig(BaseModel):
    """Settings for the built-in ``spawn_agent`` tool."""

    enabled: bool = False
    # How many levels of nesting are allowed. At depth 0 the tool is not
    # registered at all, rather than registered and erroring.
    max_depth: int = 1
    # How many sub-agents may run at once across the whole process (every
    # session of an ``aar serve`` / ``aar acp`` shares the budget). Extra
    # spawns wait for a free slot. ``0`` means no limit. Nested sub-agents run
    # inside their ancestor's slot, so a limit of 1 cannot deadlock.
    max_concurrent: int = Field(default=0, ge=0)
    agents: dict[str, SubAgentProfile] = Field(default_factory=dict)


class AgentConfig(BaseModel):
    provider: str | ProviderConfig = Field(default_factory=ProviderConfig)
    providers: dict[str, ProviderConfig] = Field(default_factory=dict)
    tools: ToolConfig = Field(default_factory=ToolConfig)
    safety: SafetyConfig = Field(default_factory=SafetyConfig)
    tui: TUIConfig = Field(default_factory=TUIConfig)
    guardrails: GuardrailsConfig = Field(default_factory=GuardrailsConfig)
    compaction: CompactionConfig = Field(default_factory=CompactionConfig)
    subagents: SubAgentConfig = Field(default_factory=SubAgentConfig)
    # C3 — Execute ``.agent/extensions/*.py`` from the CWD without prompting.
    # Off by default: those files arrive with ``git clone`` and run as you.
    trust_project_extensions: bool = False
    # Extensions that are installed but must not be loaded (entry-point, user or
    # project tier). Names are compared case-insensitively with ``-`` == ``_``.
    # ``$AAR_DISABLED_EXTENSIONS`` (comma-separated) adds to this list.
    disabled_extensions: list[str] = Field(default_factory=list)
    skills_dirs: list[str] = Field(default_factory=list)  # extra skill discovery paths
    skills_enabled: bool = True  # set to False to disable skill loading
    max_steps: int = 50
    timeout: float = 0.0  # wall-clock seconds for the whole run; 0.0 = no limit
    max_retries: int = 3
    max_rate_limit_retries: int = 5  # separate retry budget for rate-limit errors (longer delays)
    streaming: bool = False  # use token-level streaming when the provider supports it
    context_window: int = 0  # model context limit in tokens; 0 = no automatic management
    context_strategy: str = "sliding_window"  # "sliding_window" | "compact" | "summarize" | "none"
    token_budget: int = 0  # max total tokens across the run; 0 = unlimited
    cost_limit: float = 0.0  # max USD cost across the run; 0.0 = unlimited
    token_warning_threshold: float = 0.8  # fraction of budget to trigger warning style
    cost_warning_threshold: float = 0.8  # fraction of cost_limit to trigger warning style
    session_dir: Path = Field(default_factory=lambda: Path(".agent/sessions"))
    project_rules_dir: Path = Field(default_factory=lambda: Path(".agent"))
    # Project guide put into the system prompt: the first of these files that exists
    # in the working directory. [] switches it off.
    project_doc_files: list[str] = Field(default_factory=lambda: list(DEFAULT_PROJECT_DOC_FILES))
    # Tells the model that nobody answers questions during the run. ``aar run`` sets it.
    unattended: bool = False
    # The *assembled* prompt. ``Agent`` rebuilds this on every tool-set change
    # (built-ins, extensions, skills), so anything written here by hand is
    # overwritten. Use ``system_prompt_override`` to actually replace it.
    system_prompt: str = ""
    # Replaces the assembled prompt verbatim. Extension prompt additions are
    # still appended, because they describe the extension tools the model is
    # being handed.
    system_prompt_override: str = ""
    log_level: str = "WARNING"  # DEBUG | INFO | WARNING | ERROR | CRITICAL
    log_file: Path | None = None  # opt-in file logging (append mode)

    def resolve_provider(self, key: str | None = None) -> ProviderConfig:
        """Resolve a provider config by key, falling back to the active default.

        When *key* is given it is looked up in ``providers``.  When the
        active ``provider`` field is a string it is treated as a key into
        ``providers``.  An inline ``ProviderConfig`` is returned as-is.
        """
        if key is not None:
            if key in self.providers:
                return self.providers[key]
            raise ValueError(
                f"Unknown provider key: '{key}'. "
                f"Available: {', '.join(sorted(self.providers)) or '(none)'}"
            )
        if isinstance(self.provider, str):
            if self.provider in self.providers:
                return self.providers[self.provider]
            raise ValueError(
                f"Provider key '{self.provider}' not found in providers dict. "
                f"Available: {', '.join(sorted(self.providers)) or '(none)'}"
            )
        return self.provider

    @property
    def active_provider_key(self) -> str | None:
        """Return the active provider key, or None if provider is inline."""
        if isinstance(self.provider, str):
            return self.provider
        return None

    def effective_context_window(self) -> int:
        """Return the active context window — provider override or global fallback."""
        p = self.resolve_provider()
        if p.context_window is not None:
            return p.context_window
        return self.context_window

    def effective_token_budget(self) -> int:
        """Return the active token budget — provider override or global fallback."""
        p = self.resolve_provider()
        if p.token_budget is not None:
            return p.token_budget
        return self.token_budget

    def effective_cost_limit(self) -> float:
        """Return the active cost limit — provider override or global fallback."""
        p = self.resolve_provider()
        if p.cost_limit is not None:
            return p.cost_limit
        return self.cost_limit

    def model_post_init(self, __context: Any) -> None:
        """Build the system prompt from config if not explicitly provided."""
        if not self.system_prompt:
            sb = self.safety.sandbox
            self.system_prompt = build_system_prompt(
                project_rules_dir=self.project_rules_dir,
                sandbox_mode=sb.mode,
                wsl_distro=sb.wsl.distro,
                system_prompt_hint=sb.wsl.system_prompt_hint,
                project_doc_files=self.project_doc_files,
                unattended=self.unattended,
            )


def _self_hosted(provider: ProviderConfig) -> bool:
    """A model server the user runs (Ollama, llama.cpp, vLLM, custom engines)."""
    if provider.name == "ollama":
        return True
    base_url = provider.base_url.strip()
    return (
        provider.name in ("openai", "generic")
        and bool(base_url)
        and "api.openai.com" not in base_url
    )


def apply_standalone_defaults(config: AgentConfig) -> None:
    """Defaults for ``aar acp`` started without any config file.

    Aar Desktop and editors start aar with ``--provider/--model/--base-url``
    (and ``--context-window`` when the server reports one) on machines that may
    have no ``~/.aar/config.json``. The built-in defaults suit library use, not
    an interactive session: no streaming, and with a known window only hard
    trimming and 4 096 output tokens — too few for a reasoning model. Here:

    * streaming on;
    * with a context window: ``summarize`` with compaction (and so the
      compact-and-retry on overflow);
    * a self-hosted server with the default ``max_tokens``: a quarter of the
      window, up to 32 768; ``compaction.reserve_tokens`` keeps room for it.
    """
    config.streaming = True
    if not isinstance(config.provider, ProviderConfig):
        # A profile key: work on a copy, never on the shared profile.
        config.provider = config.resolve_provider().model_copy(deep=True)
    provider = config.provider
    window = config.effective_context_window()
    if window <= 0:
        return
    config.context_strategy = "summarize"
    config.compaction.enabled = True
    default_max = ProviderConfig.model_fields["max_tokens"].default
    if _self_hosted(provider) and provider.max_tokens == default_max:
        provider.max_tokens = max(default_max, min(32_768, window // 4))
    config.compaction.reserve_tokens = max(
        provider.max_tokens, min(config.compaction.reserve_tokens, window // 4)
    )


def load_config(path: Path) -> AgentConfig:
    """Load and validate an AgentConfig from a JSON file."""
    return AgentConfig.model_validate(json.loads(path.read_text()))
