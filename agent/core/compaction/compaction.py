"""Context compaction for long sessions.

When conversations grow large, this module detects the threshold, calls
the LLM to generate a structured summary of older messages, and replaces
them with the summary so the context stays within the model's window.

Pure functions for compaction logic.  The session manager handles I/O;
after compaction the session events are updated in-place.
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Callable

from agent.core.compaction.utils import (
    SUMMARIZATION_SYSTEM_PROMPT,
    compute_file_lists,
    create_file_ops,
    extract_file_ops_from_message,
    fit_conversation,
    format_file_operations,
    serialize_conversation,
)
from agent.core.events import (
    AssistantMessage,
    CompactionEvent,
    Event,
    ProviderMeta,
    ReasoningBlock,
    StopReason,
    ToolCall,
    ToolResult,
    UserMessage,
)
from agent.providers.errors import is_context_overflow

if TYPE_CHECKING:
    from agent.core.config import CompactionConfig
    from agent.core.session import Session
    from agent.providers.base import Provider

logger = logging.getLogger(__name__)


# ── Token Estimation ─────────────────────────────────────────────────────

# Bounds for the calibration factor between the chars/4 estimate and the
# provider's real token count. German text, code and JSON run at ~3 chars per
# token, so real counts are often 1.3-2x the estimate; the cap keeps one odd
# reading (a tiny history next to a large system prompt) from running away.
MIN_CONTEXT_SCALE = 1.0
MAX_CONTEXT_SCALE = 4.0


def estimate_message_tokens(message: dict[str, Any]) -> int:
    """Estimate token count for a single provider message dict (chars / 4).

    This is a fast heuristic, not an exact count; :func:`context_scale`
    calibrates it against the provider's real counts. Reasoning sent back as
    ``reasoning_content`` (see ``Provider.sends_reasoning``) counts too.
    """
    chars = 0
    content = message.get("content", "")
    if isinstance(content, str):
        chars = len(content)
    elif isinstance(content, list):
        for block in content:
            if not isinstance(block, dict):
                continue
            btype = block.get("type", "")
            if btype == "text":
                chars += len(block.get("text", ""))
            elif btype == "tool_use":
                chars += len(block.get("name", ""))
                chars += len(str(block.get("input", {})))
            elif btype == "tool_result":
                chars += len(str(block.get("content", "")))
                chars += 4800 * len(block.get("images") or [])
            elif btype in ("image", "image_url"):
                chars += 4800  # ~1 200 tokens per image
    reasoning = message.get("reasoning_content")
    if isinstance(reasoning, str):
        chars += len(reasoning)
    return max(1, chars // 4)


def estimate_event_tokens(event: Event, *, include_reasoning: bool = False) -> int:
    """Estimate tokens for a single session event (chars / 4).

    A :class:`ReasoningBlock` counts only with *include_reasoning* — when the
    provider gets it back with the history.
    """
    if isinstance(event, UserMessage):
        if event.is_multimodal:
            chars = sum(len(getattr(p, "text", "")) for p in event.parts)
        else:
            chars = len(event.content)
    elif isinstance(event, AssistantMessage):
        chars = len(event.content)
    elif isinstance(event, ToolCall):
        chars = len(event.tool_name) + len(str(event.arguments))
    elif isinstance(event, ToolResult):
        chars = len(event.output) + 4800 * len(event.images)
    elif isinstance(event, ReasoningBlock) and include_reasoning:
        chars = len(event.content)
    else:
        return 0
    return max(1, chars // 4)


def estimate_overhead_tokens(
    system_prompt: str = "", tool_schemas: list[dict] | None = None
) -> int:
    """Estimate (chars / 4) of what every request carries besides the messages."""
    chars = len(system_prompt or "")
    if tool_schemas:
        chars += len(json.dumps(tool_schemas, ensure_ascii=False))
    return chars // 4


def estimate_context_tokens(
    messages: list[dict[str, Any]],
    last_usage: dict[str, int] | None = None,
) -> int:
    """Estimate total context tokens.

    When *last_usage* is provided (from the most recent
    :class:`~agent.core.events.ProviderMeta`), real usage data is
    preferred.  Otherwise falls back to the chars/4 heuristic.
    """
    if last_usage:
        total = _usage_total(last_usage)
        if total > 0:
            return total
    return sum(estimate_message_tokens(m) for m in messages)


def _usage_input(usage: dict[str, int]) -> int:
    return (
        usage.get("input_tokens", 0)
        + usage.get("cache_read_tokens", 0)
        + usage.get("cache_write_tokens", 0)
    )


def _usage_total(usage: dict[str, int]) -> int:
    return _usage_input(usage) + usage.get("output_tokens", 0)


def _reasoning_from(events: list[Event], include_reasoning: bool | str) -> int:
    """Index from which ReasoningBlocks go back to the model (``len`` = none)."""
    if not include_reasoning:
        return len(events)
    if include_reasoning == "turn":
        for i in range(len(events) - 1, -1, -1):
            if isinstance(events[i], UserMessage):
                return i
    return 0


def _last_fresh_usage(events: list[Event]) -> tuple[int, dict[str, int]] | None:
    """Index and usage of the latest request made since the last compaction.

    Usage reported before a compaction describes a context that no longer
    exists, so it is ignored.
    """
    for i in range(len(events) - 1, -1, -1):
        event = events[i]
        if isinstance(event, CompactionEvent) and event.status == "completed":
            return None
        if isinstance(event, ProviderMeta) and event.usage and _usage_input(event.usage) > 0:
            return i, event.usage
    return None


def context_scale(
    session: "Session",
    *,
    include_reasoning: bool | str = False,
    overhead_tokens: int = 0,
) -> float:
    """Factor between the chars/4 estimate and the provider's real token count.

    Compares the real input of the latest request with the estimate of what was
    sent then (messages plus *overhead_tokens* for system prompt and tool
    schemas). The value is kept in ``session.metadata["context_scale"]`` for the
    steps right after a compaction, when no fresh count exists yet.
    """
    from agent.core.session import events_to_messages

    stored = session.metadata.get("context_scale", MIN_CONTEXT_SCALE)
    try:
        stored = min(MAX_CONTEXT_SCALE, max(MIN_CONTEXT_SCALE, float(stored)))
    except (TypeError, ValueError):
        stored = MIN_CONTEXT_SCALE
    fresh = _last_fresh_usage(session.events)
    if fresh is None:
        return stored
    index, usage = fresh
    sent = events_to_messages(session.events[:index], include_reasoning=include_reasoning)
    estimate = overhead_tokens + sum(estimate_message_tokens(m) for m in sent)
    if estimate <= 0:
        return stored
    scale = min(MAX_CONTEXT_SCALE, max(MIN_CONTEXT_SCALE, _usage_input(usage) / estimate))
    session.metadata["context_scale"] = round(scale, 3)
    return scale


def estimate_session_context(
    session: "Session",
    *,
    include_reasoning: bool | str = False,
    overhead_tokens: int = 0,
    messages: list[dict[str, Any]] | None = None,
) -> int:
    """Tokens the next request will carry, as close to the provider's count as possible.

    With a request since the last compaction: its real input and output plus
    the estimate of what came after it (tool results, user messages), scaled
    by :func:`context_scale`. Otherwise the scaled estimate of *messages*
    (default: the session's) plus *overhead_tokens*.
    """
    scale = context_scale(
        session, include_reasoning=include_reasoning, overhead_tokens=overhead_tokens
    )
    events = session.events
    fresh = _last_fresh_usage(events)
    if fresh is not None:
        index, usage = fresh
        added = sum(
            estimate_event_tokens(e)
            for e in events[index + 1 :]
            if isinstance(e, (ToolResult, UserMessage))
        )
        return _usage_total(usage) + int(added * scale)
    if messages is None:
        messages = session.to_messages(include_reasoning=include_reasoning)
    estimate = overhead_tokens + sum(estimate_message_tokens(m) for m in messages)
    return int(estimate * scale)


# ── Compaction Trigger ───────────────────────────────────────────────────


def should_compact(
    context_tokens: int,
    context_window: int,
    reserve_tokens: int,
) -> bool:
    """Return True when context has grown past the compaction threshold."""
    if context_window <= 0:
        return False
    return context_tokens > context_window - reserve_tokens


def effective_keep_recent(config: "CompactionConfig", context_window: int) -> int:
    """``keep_recent_tokens``, at most half of what fits below the threshold.

    Otherwise a compaction can leave the context above the threshold — e.g.
    ``keep_recent_tokens`` 24 000 next to a 65 536 window with 32 768 reserved.
    """
    keep = config.keep_recent_tokens
    if context_window > 0:
        keep = min(keep, max(1, (context_window - config.reserve_tokens) // 2))
    return keep


# ── Cut-point Detection ─────────────────────────────────────────────────


def step_boundaries(events: list[Event]) -> list[int]:
    """Indexes where the event list can be cut without breaking a tool exchange.

    A cut at ``j`` is safe when every tool call before ``j`` has its result
    before ``j`` too — then neither side starts with an orphaned tool result
    or ends with a tool call that has none. Index 0 is never a boundary.
    """
    boundaries: list[int] = []
    pending: set[str] = set()
    for j, event in enumerate(events):
        if j > 0 and not pending and not isinstance(event, ToolResult):
            boundaries.append(j)
        if isinstance(event, ToolCall):
            pending.add(event.tool_call_id)
        elif isinstance(event, ToolResult):
            pending.discard(event.tool_call_id)
    return boundaries


def find_event_cut_point(
    events: list[Event],
    keep_recent_tokens: int,
    *,
    include_reasoning: bool | str = False,
    scale: float = 1.0,
) -> int:
    """Find the event index from which to start keeping events.

    Walks backwards through events, accumulating estimated tokens (times
    *scale*, see :func:`context_scale`; reasoning counts when it goes back to
    the model). Once ``keep_recent_tokens`` is reached it cuts at the nearest
    user message at or after that point (the start of a turn). Inside the
    latest turn, which has no later user message, it cuts at the nearest step
    boundary instead (see :func:`step_boundaries`), and when even the latest
    step is larger, before that step — never inside a tool-call/result exchange.

    Returns 0 when everything fits (nothing to compact).
    """
    if len(events) <= 2:
        return 0

    reasoning_from = _reasoning_from(events, include_reasoning)
    accumulated = 0.0

    for i in range(len(events) - 1, -1, -1):
        accumulated += scale * estimate_event_tokens(
            events[i], include_reasoning=i >= reasoning_from
        )

        if accumulated >= keep_recent_tokens:
            for j in range(max(i, 1), len(events)):
                if isinstance(events[j], UserMessage):
                    return j
            boundaries = step_boundaries(events)
            later = [j for j in boundaries if j >= i]
            if later:
                return later[0]
            return boundaries[-1] if boundaries else 0

    return 0  # everything fits


def latest_step_boundary(events: list[Event]) -> int:
    """The last safe cut: everything before the latest step (0 if none)."""
    boundaries = step_boundaries(events)
    return boundaries[-1] if boundaries else 0


# ── Summarization Prompts ────────────────────────────────────────────────

_INITIAL_PROMPT = """\
The messages above are a conversation to summarize. Create a structured \
context checkpoint summary that another LLM will use to continue the work.

Use this EXACT format:

## Goal
[What is the user trying to accomplish?]

## Constraints & Preferences
- [Any constraints, preferences, or requirements mentioned by user]
- [Or "(none)" if none were mentioned]

## Progress
### Done
- [x] [Completed tasks/changes]

### In Progress
- [ ] [Current work]

### Blocked
- [Issues preventing progress, if any]

## Key Decisions
- **[Decision]**: [Brief rationale]

## Next Steps
1. [Ordered list of what should happen next]

## Critical Context
- [Any data, examples, or references needed to continue]
- [Or "(none)" if not applicable]

Keep each section concise. Preserve exact file paths, function names, \
and error messages."""

_UPDATE_PROMPT = """\
The messages above are NEW conversation messages to incorporate into the \
existing summary provided in <previous-summary> tags.

Update the existing structured summary with new information. RULES:
- PRESERVE all existing information from the previous summary
- ADD new progress, decisions, and context from the new messages
- UPDATE the Progress section: move items from "In Progress" to "Done" \
when completed
- UPDATE "Next Steps" based on what was accomplished
- PRESERVE exact file paths, function names, and error messages
- If something is no longer relevant, you may remove it

Use the same structured format as the previous summary.

Keep each section concise. Preserve exact file paths, function names, \
and error messages."""


_IN_CONVERSATION_INTRO = """\
Stop working on the task for a moment. To free up context, the \
older part of the conversation above will be replaced by the summary you write \
now, and another LLM continues the work with it. The latest messages stay \
available word for word, so cover those only briefly.

Do NOT call any tools, do NOT continue the task and do NOT answer open \
questions. Do not deliberate at length: the format is fixed, just fill it in. \
ONLY output the structured summary."""

_IN_CONVERSATION_PREVIOUS = """\
The conversation starts with the summary of an even earlier part, which will be \
gone as well. Carry over everything in it that is still relevant."""

_CONVERSATION_ABOVE = "The messages above are a conversation to summarize. "


# ── Summary Generation ───────────────────────────────────────────────────


@dataclass
class CompactionResult:
    """Outcome of a successful compaction."""

    summary: str
    tokens_before: int
    events_removed: int
    read_files: list[str] = field(default_factory=list)
    modified_files: list[str] = field(default_factory=list)
    tokens_after: int = 0
    compaction_id: str = ""
    messages_summarized: int = 0


async def generate_summary(
    messages_to_summarize: list[dict[str, Any]],
    provider: "Provider",
    reserve_tokens: int = 16_384,
    previous_summary: str | None = None,
    instructions: str = "",
    max_chars: int = 0,
) -> str:
    """Call the LLM to produce a structured summary of the given messages.

    *instructions* is extra guidance from the user (``/compact <focus>``).
    *max_chars* (0 = no limit) caps the serialized conversation so the summary
    request itself fits the context window; the middle is shortened first.
    """
    conversation_text = serialize_conversation(messages_to_summarize)
    if max_chars > 0:
        conversation_text = fit_conversation(conversation_text, max_chars)

    prompt_parts = [f"<conversation>\n{conversation_text}\n</conversation>\n"]
    if previous_summary:
        prompt_parts.append(f"<previous-summary>\n{previous_summary}\n</previous-summary>\n")
        prompt_parts.append(_UPDATE_PROMPT)
    else:
        prompt_parts.append(_INITIAL_PROMPT)
    if instructions.strip():
        prompt_parts.append(
            "\nThe user asked for this compaction with these instructions; follow them "
            f"when deciding what to keep:\n{instructions.strip()}"
        )

    response = await provider.complete(
        messages=[{"role": "user", "content": "\n".join(prompt_parts)}],
        tools=None,
        system=SUMMARIZATION_SYSTEM_PROMPT,
    )
    return response.content


async def generate_summary_in_conversation(
    messages: list[dict[str, Any]],
    provider: "Provider",
    *,
    system_prompt: str,
    tool_schemas: list[dict[str, Any]] | None = None,
    has_previous_summary: bool = False,
    instructions: str = "",
) -> str | None:
    """Ask for the summary as the next message of the running conversation.

    *messages*, *system_prompt* and *tool_schemas* must be what the loop sends:
    then the server finds the whole conversation in its prompt (KV) cache and
    reads only the instructions. The reasoning effort stays as it is, because
    chat templates may put it at the start of the prompt.

    Returns ``None`` when the model gave no usable summary (a tool call, an
    empty or cut-off answer, or the prompt did not fit) — the caller then uses
    :func:`generate_summary`.
    """
    prompt_parts = [_IN_CONVERSATION_INTRO]
    if has_previous_summary:
        prompt_parts.append(_IN_CONVERSATION_PREVIOUS)
    prompt_parts.append(_INITIAL_PROMPT.removeprefix(_CONVERSATION_ABOVE))
    if instructions.strip():
        prompt_parts.append(
            "The user asked for this compaction with these instructions; follow them "
            f"when deciding what to keep:\n{instructions.strip()}"
        )
    request = {"role": "user", "content": "\n\n".join(prompt_parts)}
    try:
        response = await provider.complete(
            messages=[*messages, request], tools=tool_schemas or None, system=system_prompt
        )
    except Exception as exc:
        if is_context_overflow(exc):
            logger.info("The summary request does not fit behind the conversation: %s", exc)
            return None
        raise
    if (
        response.tool_calls
        or not response.content.strip()
        or response.stop_reason == StopReason.MAX_TOKENS.value
    ):
        logger.info(
            "No usable summary from the running conversation (stop reason %r, %d tool calls)",
            response.stop_reason,
            len(response.tool_calls),
        )
        return None
    return response.content


def request_messages(
    messages: list[dict[str, Any]], provider: "Provider", config: "CompactionConfig"
) -> list[dict[str, Any]]:
    """*messages* as the loop sends them: old tool results shortened, no unusable images.

    Shared by the loop and the summary request, which reuses the server's
    prompt cache only when both render the history identically.
    """
    from agent.core.session import strip_tool_result_images, truncate_old_tool_results

    # Age old tool results to reduce context growth
    if config.truncate_old_results:
        messages = truncate_old_tool_results(
            messages,
            keep_recent=config.truncate_keep_recent,
            max_chars=config.truncate_max_chars,
        )
    # Tool-result images only go to a model that can see them; the
    # others get the text placeholder plus a note.
    if not provider.supports_vision:
        messages = strip_tool_result_images(messages)
    return messages


# ── Session-level Compaction ─────────────────────────────────────────────

# Tokens set aside for the summary prompt and system prompt of the summary call.
_SUMMARY_PROMPT_TOKENS = 2_000


# Longest verbatim user request carried into a summary.
_REQUEST_MAX_CHARS = 8_000


def _is_user_request(event: Event) -> bool:
    """A message the user typed (not a compaction summary or an internal nudge)."""
    return (
        isinstance(event, UserMessage)
        and not event.data.get("compaction_id")
        and not event.data.get("internal")
    )


def _cut_off_request(session: "Session", cut_index: int) -> str:
    """The user's current request when the cut falls inside its turn, else ``""``.

    It stays verbatim next to the summary, so a long turn compacted in the
    middle keeps the exact task. Without a request in the events (an earlier
    compaction already took it) the stored one carries over.
    """
    events = session.events
    for i in range(len(events) - 1, -1, -1):
        event = events[i]
        if isinstance(event, UserMessage) and _is_user_request(event):
            if i >= cut_index:
                return ""
            text = event.content or "\n".join(
                t for t in (getattr(p, "text", "") for p in event.parts) if t
            )
            return text[:_REQUEST_MAX_CHARS]
    return str(session.metadata.get("compaction_request", ""))


def _last_turn_start(events: list[Event]) -> int:
    """Index of the latest UserMessage that is not a compaction summary, else 0."""
    for i in range(len(events) - 1, 0, -1):
        event = events[i]
        if isinstance(event, UserMessage) and not event.data.get("compaction_id"):
            return i
    return 0


def _summary_max_chars(
    provider: "Provider",
    context_window: int,
    config: "CompactionConfig",
    scale: float,
    previous_summary: str | None,
) -> int:
    """Characters of conversation the summary request can carry (0 = no limit)."""
    if context_window <= 0:
        return 0
    max_tokens = getattr(getattr(provider, "config", None), "max_tokens", 0)
    output = max(config.reserve_tokens, max_tokens if isinstance(max_tokens, int) else 0)
    budget = context_window - output - _SUMMARY_PROMPT_TOKENS
    budget -= int(len(previous_summary or "") / 4 * scale)
    # Real tokens -> chars: the estimate is chars / 4, real tokens are scale * that.
    return max(8_000, int(budget * 4 / scale * 0.9))


def _room_for_summary(ctx_tokens: int, context_window: int, config: "CompactionConfig") -> bool:
    """Whether half the reserve is still free for a summary behind the conversation."""
    if context_window <= 0:
        return True
    return ctx_tokens + _SUMMARY_PROMPT_TOKENS + config.reserve_tokens // 2 <= context_window


async def compact_session(
    session: "Session",
    provider: "Provider",
    context_window: int,
    config: "CompactionConfig",
    *,
    force: bool = False,
    overflow: bool = False,
    instructions: str = "",
    emit: Callable[[Event], None] | None = None,
    include_reasoning: bool | str = False,
    overhead_tokens: int = 0,
    system_prompt: str | None = None,
    tool_schemas: list[dict[str, Any]] | None = None,
) -> CompactionResult | None:
    """Check if compaction is needed and apply it to the session.

    Estimates the context the next request carries (the provider's real count
    of the latest request plus what came after it, see
    :func:`estimate_session_context`) and — above ``context_window -
    reserve_tokens`` — generates an LLM summary of older messages and replaces
    them in ``session.events``. When the latest ``keep_recent_tokens`` alone
    are already too much, it keeps only the latest step.

    *force* compacts regardless of the threshold (``/compact``): it keeps the
    last ``keep_recent_tokens`` verbatim, or at least the latest turn.
    *overflow* is the loop's recovery after the provider rejected the request
    as too long (or cut a response off at the window): like *force*, but it
    may cut inside the latest turn. *include_reasoning* and *overhead_tokens*
    describe the requests the loop sends (see ``Provider.sends_reasoning``,
    :func:`estimate_overhead_tokens`).
    *system_prompt* and *tool_schemas* are those of the loop's requests; with
    ``config.summarize_in_conversation`` the summary is then asked for inside
    the running conversation (:func:`generate_summary_in_conversation`), else
    — or when that gives no summary — in a request of its own.
    *instructions* is passed on to the summary prompt. *emit* receives a
    :class:`~agent.core.events.CompactionEvent` when the compaction starts and
    one when it ends (``completed``, ``failed`` or ``cancelled``); on failure
    the exception is re-raised after the event.

    Returns a :class:`CompactionResult` when compaction was performed,
    or ``None`` when there was nothing to compact.
    """
    from agent.core.session import events_to_messages

    messages = session.to_messages(include_reasoning=include_reasoning)
    scale = context_scale(
        session, include_reasoning=include_reasoning, overhead_tokens=overhead_tokens
    )
    ctx_tokens = estimate_session_context(
        session,
        include_reasoning=include_reasoning,
        overhead_tokens=overhead_tokens,
        messages=messages,
    )

    over = should_compact(ctx_tokens, context_window, config.reserve_tokens)
    if not (force or overflow or over):
        return None

    # Find where to cut in the event list
    cut_index = find_event_cut_point(
        session.events,
        effective_keep_recent(config, context_window),
        include_reasoning=include_reasoning,
        scale=scale,
    )
    if cut_index <= 0 and (force or overflow):
        cut_index = _last_turn_start(session.events)
    if cut_index <= 0 and (overflow or over):
        # Over the window by the provider's count although the latest messages
        # fit in keep_recent_tokens by the estimate: keep only the latest step.
        cut_index = latest_step_boundary(session.events)
        if cut_index > 0:
            logger.warning(
                "Context at %d of %d tokens, but the recent messages fit in "
                "keep_recent_tokens: compacting all but the latest step",
                ctx_tokens,
                context_window,
            )
    if cut_index <= 0:
        if over:
            logger.warning(
                "Context at %d of %d tokens, but there is nothing to compact",
                ctx_tokens,
                context_window,
            )
        return None

    # Retrieve previous summary for iterative update
    previous_summary: str | None = session.metadata.get("compaction_summary")

    # Convert events-before-cut to messages for the summarization LLM. The old
    # summary message is left out when its text goes in as <previous-summary>.
    events_to_summarize = [
        e
        for e in session.events[:cut_index]
        if not (previous_summary and e.data.get("compaction_id"))
    ]
    messages_to_summarize = events_to_messages(events_to_summarize)
    if not messages_to_summarize:
        return None

    compaction_id = uuid.uuid4().hex[:12]
    trigger = "manual" if force else "auto"

    def _emit(status: str, **fields: Any) -> None:
        if emit is not None:
            emit(
                CompactionEvent(
                    compaction_id=compaction_id,
                    status=status,
                    trigger=trigger,
                    tokens_before=ctx_tokens,
                    context_window=context_window,
                    **fields,
                )
            )

    logger.info(
        "Compacting: %d events (%d messages) → summary + %d kept events",
        cut_index,
        len(messages_to_summarize),
        len(session.events) - cut_index,
    )
    _emit("in_progress")

    try:
        # Generate structured summary via LLM
        summary: str | None = None
        if (
            config.summarize_in_conversation
            and system_prompt is not None
            and not overflow
            and _room_for_summary(ctx_tokens, context_window, config)
        ):
            summary = await generate_summary_in_conversation(
                request_messages(messages, provider, config),
                provider,
                system_prompt=system_prompt,
                tool_schemas=tool_schemas,
                has_previous_summary=previous_summary is not None,
                instructions=instructions,
            )
        if summary is None:
            summary = await generate_summary(
                messages_to_summarize,
                provider,
                reserve_tokens=config.reserve_tokens,
                previous_summary=previous_summary,
                instructions=instructions,
                max_chars=_summary_max_chars(
                    provider, context_window, config, scale, previous_summary
                ),
            )
        if not summary.strip():
            raise RuntimeError("the model returned an empty summary")
    except asyncio.CancelledError:
        _emit("cancelled")
        raise
    except Exception as exc:
        _emit("failed", error=str(exc) or type(exc).__name__)
        raise

    # File operation tracking
    file_ops = create_file_ops()
    for msg in messages_to_summarize:
        extract_file_ops_from_message(msg, file_ops)
    read_files, modified_files = compute_file_lists(file_ops)
    summary += format_file_operations(read_files, modified_files)

    # Apply compaction to the session. The cut index refers to session.events
    # as it was before the in_progress event was appended at the end.
    events_removed = cut_index
    request = _cut_off_request(session, cut_index)
    summary_content = (
        f"[Context from earlier conversation — "
        f"{ctx_tokens} estimated tokens compacted]\n\n"
        f"{summary}"
    )
    if request:
        summary_content += f"\n\n## Current user request (verbatim)\n{request}"
    session.apply_compaction(cut_index, summary_content, compaction_id=compaction_id)
    session.metadata["compaction_summary"] = summary
    session.metadata["compaction_request"] = request
    # ctx_tokens may be the provider's real count (system prompt and tool
    # schemas included); take off only what the messages shrank by.
    saved = sum(estimate_message_tokens(m) for m in messages) - sum(
        estimate_message_tokens(m) for m in session.to_messages(include_reasoning=include_reasoning)
    )
    tokens_after = max(0, ctx_tokens - int(saved * scale))

    logger.info(
        "Compaction complete: %d events removed, summary stored",
        events_removed,
    )
    _emit(
        "completed",
        tokens_after=tokens_after,
        events_removed=events_removed,
        messages_summarized=len(messages_to_summarize),
        summary=summary,
    )

    return CompactionResult(
        summary=summary,
        tokens_before=ctx_tokens,
        events_removed=events_removed,
        read_files=read_files,
        modified_files=modified_files,
        tokens_after=tokens_after,
        compaction_id=compaction_id,
        messages_summarized=len(messages_to_summarize),
    )
