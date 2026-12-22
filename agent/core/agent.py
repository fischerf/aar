"""Agent — the main entry point that ties core, provider, and tools together."""

from __future__ import annotations

import asyncio
import inspect
import logging
from typing import TYPE_CHECKING, Any, Callable

from agent.core.config import AgentConfig, ProviderConfig
from agent.core.events import ContentBlock, Event, SessionEvent
from agent.core.loop import run_loop
from agent.core.session import Session
from agent.core.state import AgentState
from agent.extensions.manager import ExtensionManager
from agent.providers.base import Provider
from agent.safety.permissions import ApprovalCallback
from agent.tools.builtin.acp_terminal import adapt_acp_terminal_tool
from agent.tools.builtin.filesystem import register_filesystem_tools
from agent.tools.builtin.shell import SHELL_TOOL_NAMES, register_configured_shell_tools
from agent.tools.execution import ToolExecutor
from agent.tools.registry import ToolRegistry

if TYPE_CHECKING:
    from agent.core.compaction import CompactionResult

logger = logging.getLogger(__name__)


PROVIDER_REGISTRY: dict[str, str] = {
    "anthropic": "agent.providers.anthropic.AnthropicProvider",
    "openai": "agent.providers.openai.OpenAIProvider",
    "ollama": "agent.providers.ollama.OllamaProvider",
    "generic": "agent.providers.generic.GenericProvider",
    "gemini": "agent.providers.gemini.GeminiProvider",
}


def provider_class(name: str) -> type[Provider]:
    """The provider class registered as *name* (imported on demand)."""
    class_path = PROVIDER_REGISTRY.get(name)
    if not class_path:
        available = ", ".join(sorted(PROVIDER_REGISTRY))
        raise ValueError(f"Unknown provider: '{name}'. Available: {available}")

    module_path, class_name = class_path.rsplit(".", 1)
    import importlib

    module = importlib.import_module(module_path)
    return getattr(module, class_name)


def _create_provider(config: ProviderConfig) -> Provider:
    """Instantiate the appropriate provider from config."""
    return provider_class(config.name)(config)


async def _safe_async_callback(cb: Callable[[Event], Any], event: Event) -> None:
    """#7 — Run an async event callback and log any exception it raises.

    Without this wrapper, ``asyncio.ensure_future(cb(event))`` produces a Task
    whose exception is only surfaced when the task is awaited or its result
    accessed. We never await event-callback tasks (fire-and-forget by design),
    so exceptions previously vanished except for an asyncio "Task exception
    was never retrieved" warning at GC time.
    """
    try:
        await cb(event)
    except Exception:
        logger.exception("Async event callback %r failed on %s", cb, event.type)


class Agent:
    """High-level agent that owns config, provider, tools, and sessions."""

    def __init__(
        self,
        config: AgentConfig | None = None,
        provider: Provider | None = None,
        registry: ToolRegistry | None = None,
        approval_callback: ApprovalCallback | None = None,
        extension_trust_prompt: Any = None,
    ) -> None:
        self.config = config or AgentConfig()
        # C3 — Only interactive transports pass a prompt; without one,
        # untrusted ``.agent/extensions`` code from the CWD is never executed.
        self._extension_trust_prompt = extension_trust_prompt
        # Kept so a sub-agent can be handed the same human approver as its parent.
        self.approval_callback = approval_callback
        # The session of the most recent (or in-flight) run — how a nested run's
        # transcript is reached after :meth:`chat` returns only the final text.
        self.last_session: Session | None = None
        self.provider = provider or _create_provider(self.config.resolve_provider())
        self.registry = registry or ToolRegistry()
        self.executor = ToolExecutor(
            self.registry,
            self.config.tools,
            self.config.safety,
            approval_callback,
        )
        self._on_event: list[Callable[[Event], Any]] = []
        # #7 — Track pending async event callbacks. ``asyncio.ensure_future``
        # on a coroutine returns a Task that the event loop does NOT keep a
        # strong reference to (per Python 3.11+ asyncio docs), so without a
        # local strong ref the task can be GC'd mid-execution and silently
        # dropped. The plan called for a ``WeakSet`` here, but that has the
        # same problem — we keep a regular ``set`` and ``add_done_callback``
        # the discard so completed tasks self-clean.
        self._on_event_tasks: set[asyncio.Task[Any]] = set()
        self._extension_manager: ExtensionManager | None = None

        # Register built-in tools based on config
        self._register_builtins()

        # Build tool-aware system prompt
        self._rebuild_system_prompt()

    def _register_builtins(self) -> None:
        from agent.tools.builtin.search import register_search_tools

        enabled = set(self.config.tools.enabled_builtins)
        fs_tools = {"read_file", "write_file", "edit_file", "list_directory"}
        search_tools = {"grep", "find_files"}

        # Track pre-existing tools (e.g. MCP) so we don't prune them
        pre_existing = set(self.registry.names())

        if enabled & fs_tools:
            register_filesystem_tools(self.registry)
        # bash / powershell — which of them depends on the host and sandbox
        # mode; a powershell that stands in for a missing bash must survive
        # the prune below.
        shell_registered = register_configured_shell_tools(
            self.registry,
            self.config.tools,
            self.config.safety.sandbox.mode,
            sandbox=self.executor.sandbox,
        )
        if enabled & search_tools:
            register_search_tools(self.registry)

        # Only prune builtins we just added that weren't explicitly enabled
        newly_added = set(self.registry.names()) - pre_existing
        for name in newly_added - enabled - shell_registered:
            self.registry.unregister(name)

        # The ACP transport registers acp_terminal before the shell tools exist;
        # word its guidelines for the ones that do now.
        adapt_acp_terminal_tool(self.registry, SHELL_TOOL_NAMES & set(self.registry.names()))

        # Registered last, and only when configured: it is the one built-in
        # whose capability is defined by config rather than by its own code.
        from agent.tools.builtin.subagent import register_subagent_tool

        register_subagent_tool(self.registry, parent=self)

    def emit(self, event: Event) -> None:
        """Record *event* on the live session and dispatch it to callbacks.

        Used by tools that produce events of their own (``spawn_agent``), which
        run outside the loop's own event plumbing.
        """
        if self.last_session is not None:
            self.last_session.append(event)
        for cb in self._on_event:
            try:
                if inspect.iscoroutinefunction(cb):
                    task = asyncio.ensure_future(_safe_async_callback(cb, event))
                    self._on_event_tasks.add(task)
                    task.add_done_callback(self._on_event_tasks.discard)
                else:
                    cb(event)
            except Exception:
                logger.exception("Event callback %r failed on %s", cb, event.type)

    def _rebuild_system_prompt(self) -> None:
        """Rebuild the system prompt with current tool snippets, guidelines, and skills."""
        from agent.core.config import build_system_prompt

        # Load skills if enabled
        skills_text: str | None = None
        skill_read_globs: list[str] = []
        if self.config.skills_enabled:
            from agent.core.skills import (
                format_skills_for_prompt,
                load_skills,
                skill_read_paths,
            )

            result = load_skills(
                project_rules_dir=self.config.project_rules_dir,
                extra_dirs=self.config.skills_dirs or None,
            )
            if result.skills:
                skills_text = format_skills_for_prompt(result.skills)
                skill_read_globs = skill_read_paths(result.skills)

        # Grant the policy read-only access to discovered skill files so the
        # model can load skill instructions even when allowed_paths restricts it
        # to the workspace. Reassigned (not appended) each rebuild to stay
        # idempotent across repeated calls (e.g. after extensions register).
        self.executor.policy.config.read_only_paths = skill_read_globs

        if self.config.system_prompt_override:
            self.config.system_prompt = self.config.system_prompt_override
            return

        sb = self.config.safety.sandbox
        self.config.system_prompt = build_system_prompt(
            project_rules_dir=self.config.project_rules_dir,
            sandbox_mode=sb.mode,
            wsl_distro=sb.wsl.distro,
            system_prompt_hint=sb.wsl.system_prompt_hint,
            tool_snippets=self.registry.get_prompt_snippets() or None,
            tool_guidelines=self.registry.get_prompt_guidelines() or None,
            skills_text=skills_text,
            shell_tools=sorted(SHELL_TOOL_NAMES & set(self.registry.names())),
            project_doc_files=self.config.project_doc_files,
            unattended=self.config.unattended,
        )

    def on_event(self, callback: Callable[[Event], Any]) -> None:
        """Register a callback that fires for every event during a run.

        Multiple callbacks are supported; each is called in registration order.
        Both sync and async callables are accepted.
        """
        self._on_event.append(callback)

    def off_event(self, callback: Callable[[Event], Any]) -> None:
        """Remove a previously registered event callback."""
        self._on_event = [cb for cb in self._on_event if cb != callback]

    def switch_provider(
        self, key_or_spec: str | ProviderConfig, session: Session | None = None
    ) -> str:
        """Switch the active provider between turns.

        Args:
            key_or_spec: Either a key from ``config.providers`` or an
                ad-hoc ``ProviderConfig``.
            session: Optional session to emit a :class:`ProviderSwitchEvent` into.

        Returns:
            Human-readable description of the new provider,
            e.g. ``"anthropic/claude-sonnet-4-6"``.
        """
        old_name = self.provider.config.name
        old_model = self.provider.config.model

        if isinstance(key_or_spec, str):
            if key_or_spec in self.config.providers:
                cfg = self.config.providers[key_or_spec]
            elif "/" in key_or_spec:
                provider_name, model = key_or_spec.split("/", 1)
                cfg = ProviderConfig(name=provider_name, model=model)
            else:
                raise ValueError(
                    f"'{key_or_spec}' is not a known provider key and "
                    f"doesn't match 'provider/model' format. "
                    f"Available keys: "
                    f"{', '.join(sorted(self.config.providers)) or '(none)'}"
                )
        else:
            cfg = key_or_spec

        self.provider = _create_provider(cfg)
        # Keep self.config.provider in sync so resolve_provider() / effective_*
        # helpers (cost calc, token budget, context_window, max_tokens cap)
        # read the NEW provider, not the stale one. (#1)
        self.config.provider = cfg

        if session is not None:
            from agent.core.events import ProviderSwitchEvent

            event = ProviderSwitchEvent(
                from_provider=old_name,
                from_model=old_model,
                to_provider=cfg.name,
                to_model=cfg.model,
            )
            session.append(event)
            self._warn_capability_mismatch(session)

        return f"{cfg.name}/{cfg.model}"

    def _warn_capability_mismatch(self, session: Session) -> None:
        """Log warnings if the new provider lacks capabilities used in the session so far."""
        from agent.core.events import ToolCall, ToolResult, UserMessage

        has_tool_calls = any(isinstance(e, ToolCall) for e in session.events)
        has_images = any(
            (isinstance(e, UserMessage) and e.is_multimodal)
            or (isinstance(e, ToolResult) and e.images)
            for e in session.events
        )

        if has_tool_calls and not self.provider.supports_tools:
            logger.warning(
                "New provider %s/%s does not support tools, but session has tool call history",
                self.provider.config.name,
                self.provider.config.model,
            )
        if has_images and not self.provider.supports_vision:
            logger.warning(
                "New provider %s/%s does not support vision, but session has image content",
                self.provider.config.name,
                self.provider.config.model,
            )

    async def _init_extensions(
        self,
        session: Session,
        cancel_event: asyncio.Event | None = None,
    ) -> None:
        """Initialize the extension manager and register extension tools."""
        mgr = ExtensionManager()
        await mgr.initialize(
            session,
            self.config,
            cancel_event,
            trust_prompt=self._extension_trust_prompt,
            force_trust=self.config.trust_project_extensions,
        )

        # C3(c) — Surface which extensions are live and which tier they came
        # from, so a project-tier extension is never invisible.
        for info in mgr._extensions:
            if info.error is None:
                logger.info("Extension active: %s (%s)", info.name, info.source)

        # Register extension tools
        before = set(self.registry.names())
        count = mgr.register_tools(self.registry)
        if count:
            logger.info("Registered %d extension tool(s)", count)

        # Prune to the configured allowlist. Only tools this call added are
        # considered, so built-ins and MCP tools are never caught by it.
        allowed = self.config.tools.enabled_extension_tools
        if allowed is not None:
            for name in sorted(set(self.registry.names()) - before):
                if name not in allowed:
                    self.registry.unregister(name)
                    logger.debug("Extension tool %r not in enabled_extension_tools", name)

        # Rebuild prompt with updated tool set (includes extension tools)
        self._rebuild_system_prompt()

        # Append system prompt additions from extensions
        additions = mgr.get_system_prompt_additions()
        if additions:
            self.config.system_prompt = self.config.system_prompt + "\n---\n" + additions

        self._extension_manager = mgr

    async def run(
        self,
        prompt: str | list[ContentBlock],
        session: Session | None = None,
        cancel_event: asyncio.Event | None = None,
    ) -> Session:
        """Run the agent with a user prompt.

        Args:
            prompt: The user's message — either a plain string or a list of
                :class:`~agent.core.events.ContentBlock` objects for multimodal
                (text + image) input.
            session: Optional existing session to continue.
            cancel_event: Optional asyncio.Event; set it to request cooperative
                cancellation of the agent loop.

        Returns:
            The completed session.
        """
        if session is None:
            session = Session()
            session.append(SessionEvent(action="started"))

        session.add_user_message(prompt)
        session.state = AgentState.RUNNING
        self.last_session = session

        def _dispatch(event: Event) -> None:
            for cb in self._on_event:
                try:
                    if inspect.iscoroutinefunction(cb):
                        # #7 — Wrap the coroutine so exceptions are logged
                        # instead of vanishing into the Task's done-state.
                        # Strong-ref the Task so the GC doesn't reap it
                        # mid-flight; the done-callback removes it on completion.
                        task = asyncio.ensure_future(_safe_async_callback(cb, event))
                        self._on_event_tasks.add(task)
                        task.add_done_callback(self._on_event_tasks.discard)
                    else:
                        cb(event)
                except Exception:
                    logger.exception("Event callback %r failed on %s", cb, event.type)

        if self._extension_manager is None:
            await self._init_extensions(session, cancel_event)

        # Keep the extension context in sync with the live session so that
        # extension slash-commands (e.g. /inspect) see current data.
        if self._extension_manager is not None:
            self._extension_manager.update_session(session)

        session = await run_loop(
            session=session,
            provider=self.provider,
            tool_executor=self.executor,
            config=self.config,
            on_event=_dispatch if self._on_event else None,
            cancel_event=cancel_event,
            extension_manager=self._extension_manager,
        )

        return session

    async def compact(
        self,
        session: Session,
        instructions: str = "",
    ) -> CompactionResult | None:
        """Summarize the earlier messages of *session* now (``/compact``).

        Works whatever ``context_strategy`` is configured: the last
        ``compaction.keep_recent_tokens`` (at least the latest turn) stay
        verbatim, everything before becomes one summary message. *instructions*
        tells the summary what to focus on. Emits
        :class:`~agent.core.events.CompactionEvent` to the event callbacks and
        records it on the session.

        Returns ``None`` when there is nothing to compact yet. Exceptions from
        the summary call are raised after a ``failed`` event.
        """
        from agent.core.compaction import compact_session, estimate_overhead_tokens
        from agent.core.loop_helpers import reasoning_for_history

        self.last_session = session
        # What the loop sends besides the messages: the estimate counts it, and
        # a summary inside the conversation needs the identical request.
        tool_schemas = self.registry.to_provider_schemas() or None
        return await compact_session(
            session,
            self.provider,
            self.config.effective_context_window(),
            self.config.compaction,
            force=True,
            instructions=instructions,
            emit=self.emit,
            include_reasoning=reasoning_for_history(self.provider),
            overhead_tokens=estimate_overhead_tokens(self.config.system_prompt, tool_schemas),
            system_prompt=self.config.system_prompt,
            tool_schemas=tool_schemas,
        )

    async def chat(
        self,
        prompt: str | list[ContentBlock],
        session: Session | None = None,
    ) -> str:
        """Convenience method: run and return just the final assistant text.

        Args:
            prompt: The user's message — either a plain string or a list of
                :class:`~agent.core.events.ContentBlock` objects for multimodal
                (text + image) input.
            session: Optional existing session to continue.

        Returns:
            The last assistant message text, or an empty string.
        """
        session = await self.run(prompt, session)
        # Find the last assistant message
        from agent.core.events import AssistantMessage

        for event in reversed(session.events):
            if isinstance(event, AssistantMessage) and event.content:
                return event.content
        return ""
