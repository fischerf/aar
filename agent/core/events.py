"""Typed internal event model for the agent runtime."""

from __future__ import annotations

import time
import uuid
from enum import Enum
from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field, model_validator

# ---------------------------------------------------------------------------
# Content block models (for multimodal / image input)
# ---------------------------------------------------------------------------


class TextBlock(BaseModel):
    """A plain-text content block in a multimodal user message."""

    type: Literal["text"] = "text"
    text: str


class ImageURL(BaseModel):
    """Points to an image by HTTP/HTTPS URL or a ``data:`` URI."""

    url: str
    detail: str | None = None  # OpenAI vision detail hint ("auto" | "low" | "high")


class ImageURLBlock(BaseModel):
    """An image content block, identified by URL or base-64 data URI."""

    type: Literal["image_url"] = "image_url"
    image_url: ImageURL


class AudioData(BaseModel):
    """Points to audio by URL or base-64 data URI."""

    url: str  # HTTP/HTTPS URL or data:<mime>;base64,<payload>
    format: str = ""  # e.g. "wav", "mp3", "ogg" — empty = auto-detect


class AudioBlock(BaseModel):
    """An audio content block for speech/sound input (max ~30 s for Gemma 4)."""

    type: Literal["audio"] = "audio"
    audio: AudioData


class VideoData(BaseModel):
    """Points to video by URL or base-64 data URI.

    Video support is **prepared but not yet implemented** at the provider
    level.  The block type exists so callers can start building multimodal
    pipelines; actual provider adapters will raise ``NotImplementedError``
    until a backend supports it end-to-end.
    """

    url: str
    format: str = ""  # e.g. "mp4", "webm"


class VideoBlock(BaseModel):
    """A video content block (prepared, not yet implemented in providers)."""

    type: Literal["video"] = "video"
    video: VideoData


# Pydantic v2 discriminated union dispatched on the ``type`` field.
ContentBlock = Annotated[
    TextBlock | ImageURLBlock | AudioBlock | VideoBlock,
    Field(discriminator="type"),
]


# ---------------------------------------------------------------------------
# Core event types
# ---------------------------------------------------------------------------


class EventType(str, Enum):
    USER_MESSAGE = "user_message"
    ASSISTANT_MESSAGE = "assistant_message"
    STREAM_CHUNK = "stream_chunk"
    TOOL_CALL = "tool_call"
    TOOL_RESULT = "tool_result"
    REASONING = "reasoning"
    PROVIDER_META = "provider_meta"
    ERROR = "error"
    SESSION = "session"
    PROVIDER_SWITCH = "provider_switch"
    CONTEXT_WINDOW = "context_window"
    SUBAGENT = "subagent"
    COMPACTION = "compaction"


class StopReason(str, Enum):
    END_TURN = "end_turn"
    TOOL_USE = "tool_use"
    MAX_TOKENS = "max_tokens"
    # A provider safety classifier declined the request (Anthropic returns
    # ``stop_reason="refusal"`` on Claude Opus 4.7+; OpenAI ``content_filter``).
    # Terminal: retrying the same prompt cannot succeed.
    REFUSAL = "refusal"
    TIMEOUT = "timeout"
    MAX_STEPS = "max_steps"
    BUDGET_EXCEEDED = "budget_exceeded"
    CANCELLED = "cancelled"
    ERROR = "error"


class Event(BaseModel):
    """Base event — every event in the system inherits from this."""

    id: str = Field(default_factory=lambda: uuid.uuid4().hex[:12])
    type: EventType
    timestamp: float = Field(default_factory=time.time)
    data: dict[str, Any] = Field(default_factory=dict)

    model_config = {"frozen": False}


class UserMessage(Event):
    type: EventType = EventType.USER_MESSAGE
    content: str = ""
    # Non-empty when the message carries image or mixed content.
    parts: list[ContentBlock] = Field(default_factory=list)

    @property
    def is_multimodal(self) -> bool:
        """Return True when this message contains image, audio, video, or other non-text blocks."""
        return bool(self.parts)


class AssistantMessage(Event):
    type: EventType = EventType.ASSISTANT_MESSAGE
    content: str = ""
    stop_reason: StopReason | None = None


class StreamChunk(Event):
    """A single token-level streaming chunk emitted during generation."""

    type: EventType = EventType.STREAM_CHUNK
    text: str = ""
    reasoning_text: str = ""
    finished: bool = False


class ToolCall(Event):
    type: EventType = EventType.TOOL_CALL
    tool_name: str = ""
    tool_call_id: str = ""
    arguments: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _ensure_tool_call_id(self) -> "ToolCall":
        # Guarantee a stable id at construction — providers usually supply one
        # (e.g. Anthropic block.id, OpenAI tc.id), but a missing/empty value
        # previously caused transports to lazily assign it, which races when
        # the ToolCall object is read concurrently (e.g. on_event vs the
        # permission callback). Generating here removes the race.
        if not self.tool_call_id:
            self.tool_call_id = str(uuid.uuid4())
        return self


class ToolResult(Event):
    type: EventType = EventType.TOOL_RESULT
    tool_call_id: str = ""
    tool_name: str = ""
    output: str = ""
    is_error: bool = False
    duration_ms: float = 0.0
    # Images the tool returned (``data:`` URIs). ``output`` always carries a
    # text placeholder for each, so a model without vision still sees one.
    # They stay until compaction, unless ``tools.keep_recent_images`` sets a limit.
    images: list[ImageURLBlock] = Field(default_factory=list)


class ReasoningBlock(Event):
    type: EventType = EventType.REASONING
    content: str = ""


class ProviderMeta(Event):
    type: EventType = EventType.PROVIDER_META
    provider: str = ""
    model: str = ""
    usage: dict[str, int] = Field(default_factory=dict)
    request_id: str = ""
    duration_ms: float = 0.0


class ErrorEvent(Event):
    type: EventType = EventType.ERROR
    message: str = ""
    recoverable: bool = True


class SessionEvent(Event):
    type: EventType = EventType.SESSION
    action: str = ""  # "started", "resumed", "paused", "ended"


class ProviderSwitchEvent(Event):
    type: EventType = EventType.PROVIDER_SWITCH
    from_provider: str = ""
    from_model: str = ""
    to_provider: str = ""
    to_model: str = ""


class SubAgentEvent(Event):
    """Emitted by the ``spawn_agent`` tool around a nested agent run.

    The child's own events live in its own session (persisted separately);
    this is the parent-side record of the spawn, so a transcript shows that a
    sub-agent ran, which profile, and what it cost.
    """

    type: EventType = EventType.SUBAGENT
    agent_name: str = ""
    task: str = ""
    status: str = ""  # "queued" | "started" | "completed" | "failed" | "timeout"
    child_session_id: str = ""
    # How many further levels of nesting the spawned child was allowed.
    depth_remaining: int = 0
    steps: int = 0
    duration_ms: float | None = None
    error: str = ""


class ContextWindowEvent(Event):
    """Emitted once per loop turn after context-management trimming.

    Carries the current context fill so transports can render a live
    progress indicator without needing direct access to the message list.
    """

    type: EventType = EventType.CONTEXT_WINDOW
    ctx_tokens: int = 0  # estimated tokens in the (possibly trimmed) window
    ctx_window: int = 0  # hard token limit (effective_context_window)
    msgs_before: int = 0  # message count *before* any trimming this turn
    msgs_after: int = 0  # message count *after* trimming
    msgs_dropped: int = 0  # msgs_before - msgs_after  (0 when nothing was dropped)
    strategy: str = ""  # "sliding_window" | "compact" | "summarize" | "none"


class CompactionEvent(Event):
    """Emitted around an LLM summary of earlier messages (context compaction).

    One compaction sends ``in_progress`` and then exactly one terminal status:
    ``completed``, ``failed`` or ``cancelled``. All events of one compaction
    share ``compaction_id``; the summary message that replaces the older events
    carries the same id in ``data["compaction_id"]``.
    """

    type: EventType = EventType.COMPACTION
    compaction_id: str = ""
    status: str = ""  # "in_progress" | "completed" | "failed" | "cancelled"
    trigger: str = "auto"  # "auto" (context nearly full) | "manual" (/compact)
    tokens_before: int = 0  # estimated context tokens before compaction
    tokens_after: int = 0  # estimated context tokens after (completed only)
    context_window: int = 0  # the model's context window, 0 when unknown
    events_removed: int = 0
    messages_summarized: int = 0  # provider messages that went into the summary
    summary: str = ""  # completed only
    error: str = ""  # failed only


# Union type for type-safe event handling
AnyEvent = (
    UserMessage
    | AssistantMessage
    | StreamChunk
    | ToolCall
    | ToolResult
    | ReasoningBlock
    | ProviderMeta
    | ErrorEvent
    | SessionEvent
    | ProviderSwitchEvent
    | ContextWindowEvent
    | SubAgentEvent
    | CompactionEvent
)

EVENT_TYPE_MAP: dict[EventType, type[Event]] = {
    EventType.USER_MESSAGE: UserMessage,
    EventType.ASSISTANT_MESSAGE: AssistantMessage,
    EventType.STREAM_CHUNK: StreamChunk,
    EventType.TOOL_CALL: ToolCall,
    EventType.TOOL_RESULT: ToolResult,
    EventType.REASONING: ReasoningBlock,
    EventType.PROVIDER_META: ProviderMeta,
    EventType.ERROR: ErrorEvent,
    EventType.SESSION: SessionEvent,
    EventType.PROVIDER_SWITCH: ProviderSwitchEvent,
    EventType.CONTEXT_WINDOW: ContextWindowEvent,
    EventType.SUBAGENT: SubAgentEvent,
    EventType.COMPACTION: CompactionEvent,
}


def deserialize_event(data: dict[str, Any]) -> Event:
    """Reconstruct a typed event from a dict."""
    event_type = EventType(data["type"])
    cls = EVENT_TYPE_MAP[event_type]
    return cls.model_validate(data)
