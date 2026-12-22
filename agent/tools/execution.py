"""Tool executor — validates, permission-checks, and runs tools with safety."""

from __future__ import annotations

import asyncio
import inspect
import logging
import time

from agent.core.config import SafetyConfig, ToolConfig
from agent.core.events import ImageURLBlock, ToolCall, ToolResult
from agent.core.multimodal import check_tool_image
from agent.safety.permissions import ApprovalCallback, PermissionManager
from agent.safety.policy import PolicyConfig, PolicyDecision, SafetyPolicy
from agent.safety.sandbox import (
    LinuxSandbox,
    LocalSandbox,
    Sandbox,
    WindowsSubprocessSandbox,
    WslDistroSandbox,
    resolve_sandbox_mode,
)
from agent.tools.registry import ToolRegistry
from agent.tools.schema import SideEffect, ToolOutput, ToolSpec

logger = logging.getLogger(__name__)

# Side effects that cannot change what a sibling call in the same batch observes.
# EXTERNAL (MCP) is deliberately absent: the bridge cannot tell a read from a write.
_CONCURRENT_SAFE = frozenset({SideEffect.NONE, SideEffect.READ, SideEffect.NETWORK})

# Tools that run their commands through ``self.sandbox``.
_SANDBOX_SHELL_TOOLS = frozenset({"bash", "powershell"})
# Name of the approval asked before the ``windows`` sandbox marks its folder.
SANDBOX_FOLDER_APPROVAL = "windows_sandbox_folder"

# S7 — Resolve jsonschema once at import time and surface a loud one-shot
# warning if it isn't installed. Previously ``_validate_arguments`` swallowed
# the ImportError with ``except Exception: pass`` so every tool call ran
# unvalidated and the operator never knew.
try:
    import jsonschema as _jsonschema  # type: ignore[import-untyped]

    _JSONSCHEMA_AVAILABLE = True
except ImportError:  # pragma: no cover - exercised via mock in tests
    _jsonschema = None  # type: ignore[assignment]
    _JSONSCHEMA_AVAILABLE = False

_JSONSCHEMA_WARNED = False


class ToolExecutor:
    """Executes tool calls with policy enforcement, permission gates, and sandboxing."""

    def __init__(
        self,
        registry: ToolRegistry,
        tool_config: ToolConfig,
        safety_config: SafetyConfig | None = None,
        approval_callback: ApprovalCallback | None = None,
    ) -> None:
        self.registry = registry
        self.tool_config = tool_config

        # Build safety policy from config
        sc = safety_config or SafetyConfig()
        # Resolve "auto" to the actual platform mode so the policy can make
        # accurate decisions (e.g. forced bash approval on non-isolating modes).
        _raw_mode = resolve_sandbox_mode(sc.sandbox.mode)
        policy_kwargs: dict = dict(
            read_only=sc.read_only,
            require_approval_for_writes=sc.require_approval_for_writes,
            require_approval_for_execute=sc.require_approval_for_execute,
            denied_paths=sc.denied_paths,
            allowed_paths=sc.allowed_paths,
            sandbox_mode=_raw_mode,
            log_all_commands=sc.log_all_commands,
        )
        if sc.denied_commands is not None:
            policy_kwargs["denied_commands"] = sc.denied_commands
        if sc.denied_command_patterns is not None:
            policy_kwargs["denied_command_patterns"] = sc.denied_command_patterns
        if sc.denied_powershell_patterns is not None:
            policy_kwargs["denied_powershell_patterns"] = sc.denied_powershell_patterns
        policy_cfg = PolicyConfig(**policy_kwargs)
        self.policy = SafetyPolicy(policy_cfg)
        self.permissions = PermissionManager(approval_callback)
        self.sandbox = _create_sandbox(sc)
        self._folder_lock = asyncio.Lock()

    async def execute(self, tool_calls: list[ToolCall], parallel: bool = True) -> list[ToolResult]:
        """Execute a batch of tool calls and return results.

        Args:
            tool_calls: The tool calls to execute.
            parallel: If True and multiple calls are present, execute concurrently —
                unless one of them writes or executes, in which case the batch runs in
                the order the model issued it.
        """
        if parallel and len(tool_calls) > 1 and self._can_run_concurrently(tool_calls):
            return await asyncio.gather(*(self._execute_one(tc) for tc in tool_calls))
        results = []
        for tc in tool_calls:
            result = await self._execute_one(tc)
            results.append(result)
        return results

    async def _confirm_sandbox_folder(self, tc: ToolCall) -> str | None:
        """Ask before the ``windows`` sandbox marks its folder the first time.

        The Low integrity label changes Windows permissions of the folder and of
        everything inside it, and it outlives aar — so it is never applied
        silently, even when commands themselves need no approval. The question
        goes through the normal approval callback as a ``windows_sandbox_folder``
        call (terminal prompt / ACP permission card). Returns an error text when
        the command must not run.
        """
        sb = self.sandbox
        if (
            tc.tool_name not in _SANDBOX_SHELL_TOOLS
            or not isinstance(sb, WindowsSubprocessSandbox)
            or not sb.confirm_workspace_label
        ):
            return None
        async with self._folder_lock:
            if sb._workspace_prepared:
                return sb._workspace_problem  # decided earlier (declined, refused or ready)
            folder = sb.workspace_label_pending()
            if folder is None:
                return None  # nothing to change, or refused (the command explains)
            from agent.safety.win_integrity import LABEL_EFFECT

            spec = ToolSpec(
                name=SANDBOX_FOLDER_APPROVAL,
                description=LABEL_EFFECT,
                side_effects=[SideEffect.WRITE],
            )
            call = ToolCall(
                tool_name=SANDBOX_FOLDER_APPROVAL,
                tool_call_id=f"{tc.tool_call_id}-folder",
                arguments={"folder": folder, "effect": LABEL_EFFECT},
            )
            if await self.permissions.request_approval(spec, call) == PolicyDecision.DENY:
                sb.decline_workspace_label()
            return sb._prepare_workspace()

    def _can_run_concurrently(self, tool_calls: list[ToolCall]) -> bool:
        """True if no call in the batch can change what another one observes.

        A model may emit dependent calls in one step — ``write_file`` then a ``bash``
        that reads it, or ``image_generate`` then an ``image_edit`` of its output.
        Run concurrently, the second races the first and fails on a file that does
        not exist yet.  Only pure reads (and network fetches) are safe to overlap.
        """
        for tc in tool_calls:
            spec = self.registry.get(tc.tool_name)
            if spec and not set(spec.side_effects) <= _CONCURRENT_SAFE:
                return False
        return True

    async def _execute_one(self, tc: ToolCall) -> ToolResult:
        spec = self.registry.get(tc.tool_name)
        if not spec:
            return _error_result(tc, "unknown_tool", f"unknown tool '{tc.tool_name}'")

        if not spec.handler:
            return _error_result(tc, "no_handler", f"tool '{tc.tool_name}' has no handler")

        # --- Input validation against schema ---
        if spec.input_schema:
            tc = _drop_null_optionals(tc, spec.input_schema)
            validation_error = _validate_arguments(tc.arguments, spec.input_schema)
            if validation_error:
                return _error_result(
                    tc,
                    "invalid_arguments",
                    f"invalid arguments for '{tc.tool_name}': {validation_error}",
                )

        # --- Safety policy check ---
        decision = self.policy.check_tool(spec, tc.arguments)

        if decision == PolicyDecision.DENY:
            return _error_result(tc, "blocked", "blocked by safety policy")

        if decision == PolicyDecision.ASK:
            approval = await self.permissions.request_approval(spec, tc)
            if approval == PolicyDecision.DENY:
                return _error_result(tc, "denied", "tool call denied by user")

        # --- First Windows permission change of the ``windows`` sandbox ---
        refusal = await self._confirm_sandbox_folder(tc)
        if refusal:
            return _error_result(tc, "denied", refusal)

        # --- Execute ---
        # ``None`` disables the outer guard entirely; ``wait_for(timeout=None)``
        # simply awaits. Passing 0 here would cancel the handler on its first
        # suspension, which is what ``command_timeout = 0`` used to do despite
        # being documented as "disables the outer guard".
        timeout = spec.timeout_s if spec.timeout_s is not None else self.tool_config.command_timeout
        timeout = timeout if timeout and timeout > 0 else None

        t_start = time.monotonic()
        try:
            if inspect.iscoroutinefunction(spec.handler):
                output = await asyncio.wait_for(spec.handler(**tc.arguments), timeout=timeout)
            else:
                output = await asyncio.wait_for(
                    asyncio.to_thread(spec.handler, **tc.arguments),
                    timeout=timeout,
                )
            images = list(output.images) if isinstance(output, ToolOutput) else []
            output_str = str(output)
            limit = self.tool_config.max_output_chars
            if spec.command_output and self.tool_config.max_command_output_chars:
                limit = min(limit, self.tool_config.max_command_output_chars)
            output_str = _shorten_output(output_str, limit)
            images, notes = _guard_images(images, self.tool_config.max_image_bytes)
            if notes:
                output_str = "\n".join([output_str, *notes]) if output_str else "\n".join(notes)
            return ToolResult(
                tool_call_id=tc.tool_call_id,
                tool_name=tc.tool_name,
                output=output_str,
                images=images,
                duration_ms=(time.monotonic() - t_start) * 1000,
            )
        except asyncio.TimeoutError:
            return _error_result(
                tc,
                "timeout",
                f"tool '{tc.tool_name}' timed out after {timeout}s",
                duration_ms=(time.monotonic() - t_start) * 1000,
            )
        except Exception as e:
            logger.debug("Tool execution error: %s", tc.tool_name, exc_info=True)
            return _error_result(
                tc,
                "exception",
                f"{type(e).__name__}: {e}",
                duration_ms=(time.monotonic() - t_start) * 1000,
            )


# Stable machine-readable categories for ToolResult.output on the error path.
# Format: ``Error [<category>]: <message>``. Clients (ACP, TUI, tests) can
# pattern-match on the bracketed category without parsing free-form text.
_ERROR_CATEGORIES = frozenset(
    {
        "unknown_tool",
        "no_handler",
        "invalid_arguments",
        "blocked",
        "denied",
        "timeout",
        "exception",
    }
)


def _error_result(
    tc: ToolCall,
    category: str,
    message: str,
    *,
    duration_ms: float | None = None,
) -> ToolResult:
    assert category in _ERROR_CATEGORIES, f"unknown error category: {category}"
    kwargs: dict = {
        "tool_call_id": tc.tool_call_id,
        "tool_name": tc.tool_name,
        "output": f"Error [{category}]: {message}",
        "is_error": True,
    }
    if duration_ms is not None:
        kwargs["duration_ms"] = duration_ms
    return ToolResult(**kwargs)


def _guard_images(
    images: list[ImageURLBlock], max_bytes: int
) -> tuple[list[ImageURLBlock], list[str]]:
    """Keep the images a model can take; explain each dropped one in a note."""
    kept: list[ImageURLBlock] = []
    notes: list[str] = []
    for block in images:
        reason = check_tool_image(block, max_bytes)
        if reason is None:
            kept.append(block)
        else:
            notes.append(f"[image omitted: {reason}]")
    return kept, notes


def _shorten_output(text: str, limit: int) -> str:
    """Cut the middle out of *text* so that about *limit* characters remain.

    The start gets 30 %, the end 70 %: a build or test run reports what failed
    at the end. A cut moves to the next line break unless that costs a large
    part of the text (one very long line).
    """
    if len(text) <= limit:
        return text
    head_len = limit * 3 // 10
    head = text[:head_len]
    tail = text[len(text) - (limit - head_len) :]
    end = head.rfind("\n") + 1
    if end > len(head) * 3 // 4:
        head = head[:end]
    start = tail.find("\n") + 1
    if start < len(tail) // 4:
        tail = tail[start:]
    left_out = len(text) - len(head) - len(tail)
    gap = "" if head.endswith("\n") else "\n"
    return f"{head}{gap}... (truncated: {left_out} characters left out here) ...\n{tail}"


def _allows_null(prop: dict) -> bool:
    types = prop.get("type")
    if types == "null" or (isinstance(types, list) and "null" in types):
        return True
    return any(_allows_null(p) for p in prop.get("anyOf", []) + prop.get("oneOf", []))


def _drop_null_optionals(tc: ToolCall, schema: dict) -> ToolCall:
    """Treat ``null`` for an optional, non-nullable parameter as "not given".

    Small local models routinely send ``"negative_prompt": null`` for arguments
    they mean to omit.  Rejecting that costs a whole model turn for a retry that
    changes nothing, so the key is dropped and the handler's default applies.
    Required parameters and ones whose schema allows ``null`` are left alone.
    """
    props = schema.get("properties") or {}
    required = set(schema.get("required") or [])
    drop = [
        k
        for k, v in tc.arguments.items()
        if v is None and k in props and k not in required and not _allows_null(props[k])
    ]
    if not drop:
        return tc
    kept = {k: v for k, v in tc.arguments.items() if k not in drop}
    return tc.model_copy(update={"arguments": kept})


def _validate_arguments(arguments: dict, schema: dict) -> str | None:
    """Validate tool arguments against the JSON schema. Return error message or None.

    S7 — If ``jsonschema`` isn't installed we log once and skip validation;
    we no longer swallow the ImportError silently. When the schema declares
    ``type: object`` without an explicit ``additionalProperties``, we inject
    ``additionalProperties: false`` on a shallow copy so extra kwargs from a
    misbehaving provider don't reach the handler. The original schema dict
    is never mutated — it's shared with the provider's tool listing and the
    registry keeps references to it.
    """
    global _JSONSCHEMA_WARNED
    if not _JSONSCHEMA_AVAILABLE:
        if not _JSONSCHEMA_WARNED:
            _JSONSCHEMA_WARNED = True
            logger.warning(
                "jsonschema not installed; tool argument validation is DISABLED. "
                "Install with: pip install jsonschema"
            )
        return None

    # S7 — Tighten the schema on a copy to forbid undeclared properties when
    # the tool author didn't pick a stance. Mutating ``schema`` directly would
    # surface to the provider's tool listing and to any other caller holding
    # a reference to the same dict.
    effective_schema = schema
    if schema.get("type") == "object" and "additionalProperties" not in schema:
        effective_schema = dict(schema)
        effective_schema["additionalProperties"] = False

    try:
        _jsonschema.validate(instance=arguments, schema=effective_schema)  # type: ignore[union-attr]
    except _jsonschema.ValidationError as e:  # type: ignore[union-attr]
        return e.message
    except _jsonschema.SchemaError as e:  # type: ignore[union-attr]
        # Author error in the tool schema itself — log and let the call through
        # so a broken schema doesn't completely block the tool.
        logger.warning("Invalid tool schema (skipping validation): %s", e)
    return None


def _create_sandbox(config: SafetyConfig) -> Sandbox:
    sb = config.sandbox
    mode = resolve_sandbox_mode(sb.mode)

    # H2 — the deny-list is shared by every backend so widening a mode's
    # ``allowed_env_vars`` can't accidentally re-expose provider credentials.
    denylist = sb.env_denylist_patterns

    if mode == "wsl":
        return WslDistroSandbox(
            distro_name=sb.wsl.distro,
            workspace=sb.wsl.workspace,
            shell=sb.wsl.shell,
            wsl_user=sb.wsl.wsl_user,
            restrict_to_workspace=sb.wsl.restrict_to_workspace,
            env_denylist_patterns=denylist,
        )
    if mode == "linux":
        return LinuxSandbox(
            workspace=sb.linux.workspace,
            max_memory_mb=sb.linux.max_memory_mb,
            allowed_env_vars=sb.linux.allowed_env_vars,
            env_denylist_patterns=denylist,
        )
    if mode == "windows":
        return WindowsSubprocessSandbox(
            workspace=sb.windows.workspace,
            max_memory_mb=sb.windows.max_memory_mb,
            max_processes=sb.windows.max_processes,
            use_low_integrity=sb.windows.use_low_integrity,
            allow_existing_workspace=sb.windows.allow_existing_workspace,
            confirm_workspace_label=sb.windows.confirm_workspace_label,
            allowed_env_vars=sb.windows.allowed_env_vars,
            env_denylist_patterns=denylist,
        )
    return LocalSandbox(
        restricted_env=sb.local.restricted_env,
        allowed_env_vars=sb.local.allowed_env_vars,
        env_denylist_patterns=denylist,
    )
