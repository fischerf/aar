"""Provider interface — all LLM adapters implement this."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, AsyncIterator

from agent.core.config import ProviderConfig
from agent.core.events import ProviderMeta, ReasoningBlock, StopReason, ToolCall

# Keys in ``ProviderConfig.extra`` consumed by the framework, extensions, or
# adapter constructors.  These must **never** be forwarded to an upstream API
# call.  Individual providers may extend this set, but every provider should
# at least strip these.
FRAMEWORK_EXTRA_KEYS: frozenset[str] = frozenset(
    {
        "auth_header",
        "include_thoughts",
        "keep_alive",
        "prompt_caching",
        "quota",
        "read_timeout",
        "reasoning_history",
        "reasoning_levels",
        "supports_audio",
        "supports_reasoning",
        "supports_tools",
        "supports_vision",
        "thinking_budget",
        "timeout",
    }
)


@dataclass
class ProviderResponse:
    """Normalized response from any provider."""

    content: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    stop_reason: str = ""
    reasoning: list[ReasoningBlock] = field(default_factory=list)
    meta: ProviderMeta | None = None
    # Structured detail for a terminal stop the caller may want to explain to
    # the user — currently only populated for ``stop_reason="refusal"``
    # (keys: ``category``, ``explanation``).
    stop_details: dict[str, Any] | None = None


@dataclass
class StreamDelta:
    """A single streaming chunk."""

    text: str = ""
    tool_call_delta: dict[str, Any] | None = None
    reasoning_delta: str = ""
    done: bool = False
    meta: ProviderMeta | None = None
    # Set by providers on the terminal (``done=True``) delta so the real stop
    # reason survives streaming. When empty the runner falls back to inferring
    # it from whether tool calls arrived.
    stop_reason: str = ""
    stop_details: dict[str, Any] | None = None


def stream_stop_reason(stop_reason: str, has_tool_calls: bool) -> str:
    """The ``stop_reason`` for the terminal :class:`StreamDelta`.

    Passes on the reasons the runner cannot infer (``max_tokens``, ``refusal``).
    Everything else stays empty, so the runner decides by whether tool calls
    arrived: servers report ``stop`` next to tool calls and the reverse.
    """
    if has_tool_calls or stop_reason not in {
        StopReason.MAX_TOKENS.value,
        StopReason.REFUSAL.value,
    }:
        return ""
    return stop_reason


@dataclass
class ReasoningLevels:
    """The reasoning-effort levels a model accepts (see ``/effort``).

    ``levels`` is empty when the model cannot reason at all. ``"off"`` and
    ``"on"`` stand for switching thinking off and on without a level.
    ``default`` is the level the model uses when none is set, if known.
    """

    levels: list[str] = field(default_factory=list)
    default: str | None = None


def configured_reasoning_levels(config: ProviderConfig) -> ReasoningLevels | None:
    """Levels declared in the profile as ``extra.reasoning_levels``, if any."""
    raw = config.extra.get("reasoning_levels")
    if not isinstance(raw, list):
        return None
    return ReasoningLevels(levels=[str(v) for v in raw if str(v)])


def reasoning_fields_enabled(config: ProviderConfig) -> bool:
    """Whether an OpenAI-compatible adapter reads ``reasoning_content`` / ``reasoning``.

    These response fields are unambiguous — servers that do not reason never
    send them — so they are read unless the profile sets
    ``extra.supports_reasoning: false``. Splitting ``<think>`` tags out of the
    text stays opt-in (``supports_reasoning: true``): plain text could contain them.
    """
    return config.extra.get("supports_reasoning") is not False


#: Values of ``extra.reasoning_history``: which earlier reasoning goes back to
#: the model (see :attr:`Provider.reasoning_history`).
REASONING_HISTORY_MODES: tuple[str, ...] = ("all", "turn", "none")


def configured_reasoning_history(config: ProviderConfig) -> str:
    """``extra.reasoning_history`` of the profile: ``"all"``, ``"turn"`` or ``"none"``.

    ``false`` means ``"none"`` and ``true`` means ``"all"``; anything missing or
    unknown is ``"all"``, the behaviour before the setting existed.
    """
    raw = config.extra.get("reasoning_history", "all")
    if raw is False:
        return "none"
    value = str(raw).strip().lower()
    return value if value in REASONING_HISTORY_MODES else "all"


@dataclass
class ProviderCapabilities:
    """Introspectable summary of what a provider supports."""

    name: str = ""
    tools: bool = True
    reasoning: bool = False
    streaming: bool = True
    structured_output: bool = False
    vision: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "tools": self.tools,
            "reasoning": self.reasoning,
            "streaming": self.streaming,
            "structured_output": self.structured_output,
            "vision": self.vision,
        }


class Provider(ABC):
    """Abstract base for LLM providers."""

    def __init__(self, config: ProviderConfig) -> None:
        self.config = config

    @property
    @abstractmethod
    def name(self) -> str: ...

    @property
    def supports_tools(self) -> bool:
        return True

    @property
    def supports_reasoning(self) -> bool:
        return False

    @property
    def sends_reasoning(self) -> bool:
        """True when earlier reasoning goes back to the model with the history.

        The loop then builds messages with ``include_reasoning=True``: each
        assistant message carries its reasoning as ``"reasoning_content"``,
        and the adapter must forward (or drop) that key itself.
        :attr:`reasoning_history` says which of it.
        """
        return False

    @property
    def reasoning_history(self) -> str:
        """Which earlier reasoning goes back when :attr:`sends_reasoning` is on.

        ``"all"`` — every response's reasoning (DeepSeek's API with tools
        requires it; Qwen3.6 ``preserve_thinking`` is trained on it).
        ``"turn"`` — only the responses since the last user message, as the
        Qwen3/Qwen3.5 chat templates render it; saves context on servers whose
        template keeps everything. ``"none"`` — nothing (``sends_reasoning``
        is then off). Set per profile as ``extra.reasoning_history``.
        """
        return configured_reasoning_history(self.config)

    @property
    def supports_reasoning_effort(self) -> bool:
        """True when ``extra.reasoning_effort`` reaches the model (``/effort``)."""
        return False

    async def reasoning_levels(self) -> ReasoningLevels | None:
        """The effort levels this model accepts, or ``None`` when unknown.

        The base implementation only knows levels declared in the profile as
        ``extra.reasoning_levels``; providers that can ask the model override it.
        """
        return configured_reasoning_levels(self.config)

    @property
    def supports_streaming(self) -> bool:
        return True

    @property
    def supports_structured_output(self) -> bool:
        return False

    @property
    def supports_vision(self) -> bool:
        """Return True when this provider/model accepts image content blocks."""
        return False

    @property
    def supports_audio(self) -> bool:
        """Return True when this provider/model accepts audio content blocks."""
        return False

    def capabilities(self) -> ProviderCapabilities:
        """Return a snapshot of this provider's capabilities."""
        return ProviderCapabilities(
            name=self.name,
            tools=self.supports_tools,
            reasoning=self.supports_reasoning,
            streaming=self.supports_streaming,
            structured_output=self.supports_structured_output,
            vision=self.supports_vision,
        )

    @abstractmethod
    async def complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        system: str = "",
    ) -> ProviderResponse:
        """Send messages and return a complete response."""
        ...

    async def stream(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        system: str = "",
    ) -> AsyncIterator[StreamDelta]:
        """Stream response deltas.

        Default fallback for providers that don't implement real streaming:
        calls ``complete()`` and replays the full response as a short sequence
        of deltas so the consumer sees text, tool calls, reasoning and the
        terminal ``done=True``/``meta`` just like a native stream would emit.
        """
        response = await self.complete(messages, tools, system)

        if response.content:
            yield StreamDelta(text=response.content)

        for block in response.reasoning:
            if block.content:
                yield StreamDelta(reasoning_delta=block.content)

        for tc in response.tool_calls:
            yield StreamDelta(
                tool_call_delta={
                    "tool_name": tc.tool_name,
                    "tool_call_id": tc.tool_call_id,
                    "arguments": tc.arguments,
                    "data": tc.data,
                }
            )

        yield StreamDelta(
            done=True,
            meta=response.meta,
            stop_reason=stream_stop_reason(response.stop_reason, bool(response.tool_calls)),
            stop_details=response.stop_details,
        )
