"""Session management — owns conversation history and metadata."""

from __future__ import annotations

import uuid
from typing import Any

from pydantic import BaseModel, Field, PrivateAttr

from agent.core.events import (
    AssistantMessage,
    ContentBlock,
    Event,
    ReasoningBlock,
    TextBlock,
    ToolCall,
    ToolResult,
    UserMessage,
)
from agent.core.state import AgentState

# Rough tokens per image for context estimates (a ~1280x720 screenshot costs
# about 1 200 tokens on Anthropic; other providers are in the same range).
IMAGE_TOKEN_ESTIMATE = 1200


class Session(BaseModel):
    """Serializable session that tracks the full conversation lifecycle."""

    session_id: str = Field(default_factory=lambda: uuid.uuid4().hex[:16])
    run_id: str = Field(default_factory=lambda: uuid.uuid4().hex[:12])
    trace_id: str = Field(default_factory=lambda: uuid.uuid4().hex[:12])
    state: AgentState = AgentState.IDLE
    events: list[Event] = Field(default_factory=list)
    step_count: int = 0
    metadata: dict[str, Any] = Field(default_factory=dict)
    total_input_tokens: int = 0
    total_output_tokens: int = 0
    total_cost: float = 0.0
    # Events a compaction removed and SessionStore has not archived yet.
    _removed_events: list[Event] = PrivateAttr(default_factory=list)

    @property
    def removed_events(self) -> list[Event]:
        """Events removed since the last save; ``SessionStore.save`` archives them."""
        return self._removed_events

    def remove_events_before(self, index: int) -> list[Event]:
        """Take the events before *index* out of the session and return them.

        They stay in :attr:`removed_events` until the session is saved, so the
        full log is not lost.
        """
        removed, self.events = self.events[:index], self.events[index:]
        self._removed_events.extend(removed)
        return removed

    @property
    def total_tokens(self) -> int:
        """Total tokens consumed across all steps."""
        return self.total_input_tokens + self.total_output_tokens

    def append(self, event: Event | list[Event]) -> None:
        """Append one or more events to the session."""
        if isinstance(event, list):
            self.events.extend(event)
        else:
            self.events.append(event)

    def add_user_message(self, content: str | list[ContentBlock]) -> UserMessage:
        """Add a user message to the session.

        *content* may be a plain string (text-only) or a list of
        :class:`~agent.core.events.ContentBlock` objects (text + images).
        When a list is provided, a plain-text summary derived from the
        :class:`~agent.core.events.TextBlock` parts is stored in
        ``UserMessage.content`` for logging and display, while the full
        block list is stored in ``UserMessage.parts`` for the provider
        adapters.
        """
        if isinstance(content, str):
            msg = UserMessage(content=content)
        else:
            text_summary = " ".join(b.text for b in content if isinstance(b, TextBlock))
            msg = UserMessage(content=text_summary, parts=content)
        self.append(msg)
        return msg

    def add_assistant_message(self, content: str, **kwargs: Any) -> AssistantMessage:
        msg = AssistantMessage(content=content, **kwargs)
        self.append(msg)
        return msg

    def add_tool_call(self, **kwargs: Any) -> ToolCall:
        tc = ToolCall(**kwargs)
        self.append(tc)
        return tc

    def add_tool_result(self, **kwargs: Any) -> ToolResult:
        tr = ToolResult(**kwargs)
        self.append(tr)
        return tr

    def increment_step(self) -> int:
        self.step_count += 1
        return self.step_count

    def to_messages(self, include_reasoning: bool = False) -> list[dict[str, Any]]:
        """Convert session events to a provider-friendly message list.

        Returns a list of message dicts with role/content structure,
        grouping tool calls and results into the appropriate messages.
        Multimodal user messages emit a content *list* instead of a plain
        string so that every provider adapter receives properly structured
        image blocks.  See :func:`events_to_messages` for *include_reasoning*.
        """
        return events_to_messages(self.events, include_reasoning=include_reasoning)

    def apply_compaction(
        self, cut_event_index: int, summary_content: str, compaction_id: str = ""
    ) -> None:
        """Replace events before *cut_event_index* with a summary UserMessage.

        This is called by the compaction module after generating a
        structured summary of older conversation messages.  The session's
        event list is modified in-place so subsequent ``to_messages()``
        calls return the compacted context. *compaction_id* is stored in the
        summary's ``data`` so transports can show it as a compaction, not as
        something the user typed.
        """
        summary_event = UserMessage(content=summary_content)
        if compaction_id:
            summary_event.data["compaction_id"] = compaction_id
        self.remove_events_before(cut_event_index)
        self.events.insert(0, summary_event)


def events_to_messages(
    events: list[Event], include_reasoning: bool = False
) -> list[dict[str, Any]]:
    """Convert a list of events to a provider-friendly message list.

    Standalone version of :meth:`Session.to_messages` — accepts an
    arbitrary event list so the compaction module can convert a subset
    of events without constructing a full Session.

    With *include_reasoning*, the reasoning of each model response (its
    ``ReasoningBlock`` events) is attached to the assistant message it belongs
    to as a top-level ``"reasoning_content"`` key.  Only providers that
    declare :attr:`~agent.providers.base.Provider.sends_reasoning` ask for it:
    local servers (Qwen-style chat templates) re-render the reasoning of the
    current turn, and only an identical history lets them reuse their KV cache.
    ``True`` or ``"all"`` attaches the reasoning of every response; ``"turn"``
    only that of the responses after the last user message (internal nudges
    and the compaction summary count too), which is what the Qwen3 chat
    templates render (see :attr:`~agent.providers.base.Provider.reasoning_history`).
    """
    messages: list[dict[str, Any]] = []
    pending_tool_calls: list[ToolCall] = []
    pending_tool_results: list[ToolResult] = []
    pending_reasoning: list[str] = []
    # Reasoning is attached to responses from this event index on.
    reasoning_from = 0 if include_reasoning else len(events) + 1
    if include_reasoning == "turn":
        reasoning_from = next(
            (i for i in range(len(events) - 1, -1, -1) if isinstance(events[i], UserMessage)),
            0,
        )
    index = 0

    def _with_reasoning(msg: dict[str, Any]) -> dict[str, Any]:
        if pending_reasoning and index >= reasoning_from:
            msg["reasoning_content"] = "\n".join(pending_reasoning)
        pending_reasoning.clear()
        return msg

    for index, event in enumerate(events):
        if isinstance(event, ReasoningBlock):
            if event.content:
                pending_reasoning.append(event.content)

        elif isinstance(event, UserMessage):
            pending_reasoning.clear()
            # Flush any pending tool results first
            if pending_tool_results:
                messages.append(_tool_results_message(pending_tool_results))
                pending_tool_results = []
            if event.is_multimodal:
                messages.append(
                    {
                        "role": "user",
                        "content": [p.model_dump(exclude_none=True) for p in event.parts],
                    }
                )
            else:
                messages.append({"role": "user", "content": event.content})

        elif isinstance(event, AssistantMessage):
            # Flush pending tool results before the next assistant message
            if pending_tool_results:
                messages.append(_tool_results_message(pending_tool_results))
                pending_tool_results = []

            if pending_tool_calls:
                # Assistant message with tool calls
                content_blocks: list[dict[str, Any]] = []
                if event.content:
                    content_blocks.append({"type": "text", "text": event.content})
                for tc in pending_tool_calls:
                    block = {
                        "type": "tool_use",
                        "id": tc.tool_call_id,
                        "name": tc.tool_name,
                        "input": tc.arguments,
                    }
                    if tc.data:
                        block["data"] = tc.data
                    content_blocks.append(block)
                messages.append(_with_reasoning({"role": "assistant", "content": content_blocks}))
                pending_tool_calls = []
            else:
                messages.append(_with_reasoning({"role": "assistant", "content": event.content}))

        elif isinstance(event, ToolCall):
            pending_tool_calls.append(event)

        elif isinstance(event, ToolResult):
            pending_tool_results.append(event)

    # Flush remaining
    if pending_tool_calls:
        content_blocks: list[dict[str, Any]] = []
        for tc in pending_tool_calls:
            block = {
                "type": "tool_use",
                "id": tc.tool_call_id,
                "name": tc.tool_name,
                "input": tc.arguments,
            }
            if tc.data:
                block["data"] = tc.data
            content_blocks.append(block)
        messages.append(_with_reasoning({"role": "assistant", "content": content_blocks}))

    if pending_tool_results:
        messages.append(_tool_results_message(pending_tool_results))

    return messages


def estimate_token_count(messages: list[dict[str, Any]]) -> int:
    """Rough token estimate: ~4 chars per token for English text.

    This is a fast heuristic, not an exact count.  It's used to decide
    whether to trim context, not for billing.
    """
    total_chars = 0
    for msg in messages:
        content = msg.get("content", "")
        if isinstance(content, str):
            total_chars += len(content)
        elif isinstance(content, list):
            for block in content:
                if isinstance(block, dict):
                    total_chars += len(str(block.get("text", "")))
                    total_chars += len(str(block.get("content", "")))
                    total_chars += len(str(block.get("input", "")))
                    # Tool-result images: a flat per-image cost, not the
                    # base64 length (which would overstate it ~100x).
                    total_chars += IMAGE_TOKEN_ESTIMATE * 4 * len(block.get("images") or [])
    return total_chars // 4


def trim_to_token_budget(
    messages: list[dict[str, Any]],
    max_tokens: int,
) -> list[dict[str, Any]]:
    """Drop oldest messages (keeping the first user message) until under budget.

    Preserves the most recent messages.  If even the last message exceeds
    the budget, returns it alone — we never return an empty list.
    """
    if max_tokens <= 0 or estimate_token_count(messages) <= max_tokens:
        return messages

    # Always try to keep the last N messages that fit
    result: list[dict[str, Any]] = []
    budget = max_tokens
    for msg in reversed(messages):
        msg_tokens = estimate_token_count([msg])
        if budget - msg_tokens < 0 and result:
            break
        result.insert(0, msg)
        budget -= msg_tokens

    return result


def compact_to_token_budget(
    messages: list[dict[str, Any]],
    max_tokens: int,
) -> list[dict[str, Any]]:
    """Compress older messages to fit within the token budget.

    Unlike :func:`trim_to_token_budget` which simply drops the oldest
    messages, this strategy preserves the **first message** (system
    context) and the **last N messages** that fit within 75% of the
    budget.  Dropped middle messages are replaced with a single synthetic
    user message summarizing what was removed.

    If messages already fit within *max_tokens*, they are returned as-is.
    """
    if max_tokens <= 0 or estimate_token_count(messages) <= max_tokens:
        return messages

    if len(messages) <= 2:
        return messages

    # Reserve 75% of the budget for the tail messages
    tail_budget = int(max_tokens * 0.75)

    # Always keep the first message
    first_msg = messages[0]

    # Collect tail messages that fit within the tail budget
    tail: list[dict[str, Any]] = []
    tail_tokens = 0
    for msg in reversed(messages[1:]):
        msg_tokens = estimate_token_count([msg])
        if tail_tokens + msg_tokens > tail_budget and tail:
            break
        tail.insert(0, msg)
        tail_tokens += msg_tokens

    # Determine how many middle messages were dropped
    kept_tail_count = len(tail)
    dropped_messages = messages[1 : len(messages) - kept_tail_count]
    n_dropped = len(dropped_messages)

    if n_dropped == 0:
        return messages

    dropped_tokens = estimate_token_count(dropped_messages)

    marker: dict[str, Any] = {
        "role": "user",
        "content": (
            f"[Earlier conversation truncated \u2014 {n_dropped} messages comprising "
            f"approximately {dropped_tokens} tokens were removed to fit context window]"
        ),
    }

    return [first_msg, marker] + tail


def truncate_old_tool_results(
    messages: list[dict[str, Any]],
    keep_recent: int = 6,
    max_chars: int = 500,
) -> list[dict[str, Any]]:
    """Truncate tool result content in older messages to reduce context size.

    Tool results in the last *keep_recent* user-role messages (containing
    tool_result blocks) are preserved in full. Older tool results are
    truncated to *max_chars* with a note showing the original size.

    Truncation only activates when there are more than *keep_recent + 2*
    tool-result messages total, preventing premature truncation in short
    sessions where early reads are still needed.

    This operates on the provider message format returned by
    :func:`events_to_messages` and returns a new list — the input is not
    mutated.
    """
    # Identify indices of messages containing tool_result blocks
    tool_result_indices: list[int] = []
    for i, msg in enumerate(messages):
        content = msg.get("content")
        if isinstance(content, list) and any(
            isinstance(block, dict) and block.get("type") == "tool_result" for block in content
        ):
            tool_result_indices.append(i)

    # Don't truncate until there are enough messages to justify it.
    # This prevents early file reads from being truncated in short sessions.
    if len(tool_result_indices) <= keep_recent + 2:
        return messages  # nothing to truncate

    # Indices to truncate = all except the last `keep_recent`
    indices_to_truncate = set(tool_result_indices[:-keep_recent])

    result = []
    for i, msg in enumerate(messages):
        if i not in indices_to_truncate:
            result.append(msg)
            continue

        # Deep-copy and truncate this message's tool_result blocks
        new_content = []
        for block in msg["content"]:
            if isinstance(block, dict) and block.get("type") == "tool_result":
                original = block.get("content", "")
                if isinstance(original, str) and len(original) > max_chars:
                    truncated = (
                        original[:max_chars]
                        + f"\n... [truncated: {len(original)} chars \u2192 {max_chars}]"
                    )
                    new_block = {**block, "content": truncated}
                else:
                    new_block = block
                new_content.append(new_block)
            else:
                new_content.append(block)
        result.append({**msg, "content": new_content})

    return result


def _tool_results_message(results: list[ToolResult]) -> dict[str, Any]:
    """Build a user message containing tool result blocks."""
    content = []
    for tr in results:
        block: dict[str, Any] = {
            "type": "tool_result",
            "tool_use_id": tr.tool_call_id,
            "content": tr.output,
            "is_error": tr.is_error,
        }
        if tr.images:
            # Internal key: each provider adapter moves these into its own
            # wire format (or drops them, see strip_tool_result_images).
            block["images"] = [img.model_dump(exclude_none=True) for img in tr.images]
        content.append(block)
    return {"role": "user", "content": content}


_NO_VISION_NOTE = "[{n} image(s) not shown: the active model does not accept images]"


def strip_tool_result_images(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Remove tool-result images for a provider without vision.

    Each affected tool result gets a short note so the model knows an image
    existed. Returns a new list; *messages* is not mutated.
    """
    result: list[dict[str, Any]] = []
    for msg in messages:
        content = msg.get("content")
        if not isinstance(content, list) or not any(
            isinstance(b, dict) and b.get("type") == "tool_result" and b.get("images")
            for b in content
        ):
            result.append(msg)
            continue
        new_content = []
        for block in content:
            if (
                isinstance(block, dict)
                and block.get("type") == "tool_result"
                and block.get("images")
            ):
                note = _NO_VISION_NOTE.format(n=len(block["images"]))
                text = block.get("content", "")
                block = {k: v for k, v in block.items() if k != "images"}
                block["content"] = f"{text}\n{note}" if text else note
            new_content.append(block)
        result.append({**msg, "content": new_content})
    return result


def prune_tool_result_images(events: list[Event], keep: int) -> int:
    """Drop image data from all but the *keep* most recent image tool results.

    Only used with a ``tools.keep_recent_images`` limit: every drop changes an
    earlier message, so the provider's prompt cache is lost from there on. The
    pruned result keeps its text placeholder plus a note. Returns the number
    of images dropped.
    """
    with_images = [e for e in events if isinstance(e, ToolResult) and e.images]
    stale = with_images[: max(0, len(with_images) - max(0, keep))]
    dropped = 0
    for tr in stale:
        n = len(tr.images)
        tr.images = []
        tr.output += f"\n[{n} image(s) dropped from history; call the tool again to see it]"
        dropped += n
    return dropped
