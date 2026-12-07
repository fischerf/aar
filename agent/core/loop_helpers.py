"""Event, budget, and misc helpers for the core loop.

Extracted from :mod:`agent.core.loop` to keep the main runtime thin. Nothing
here understands the loop's control flow — each helper does one small thing
so it can be reused or tested in isolation.
"""

from __future__ import annotations

import json
from dataclasses import replace
from typing import Any

from agent.core.config import AgentConfig
from agent.core.events import ErrorEvent, StopReason, ToolCall
from agent.core.session import Session
from agent.core.state import AgentState
from agent.providers.base import ProviderResponse


def reasoning_for_history(provider: Any) -> bool | str:
    """The ``include_reasoning`` value the loop builds the history with.

    ``False`` unless the provider declares ``sends_reasoning``; then ``"turn"``
    when its ``reasoning_history`` is ``"turn"``, else ``True`` (all of it).
    ``is True`` / ``== "turn"`` keep duck-typed and mocked providers off.
    """
    if getattr(provider, "sends_reasoning", False) is not True:
        return False
    return "turn" if getattr(provider, "reasoning_history", "all") == "turn" else True


def emit(session: Session, on_event, event) -> None:
    """Append an event to the session and fire the optional callback."""
    session.append(event)
    if on_event:
        on_event(event)


def emit_provider_observation(
    session: Session,
    on_event,
    response: ProviderResponse,
    provider_ms: float,
) -> None:
    """Emit metadata and reasoning blocks for a provider response."""
    if response.meta:
        response.meta.duration_ms = provider_ms
        emit(session, on_event, response.meta)

    for rb in response.reasoning:
        emit(session, on_event, rb)


def apply_usage_and_budget(
    session: Session,
    on_event,
    response: ProviderResponse,
    config: AgentConfig,
) -> bool:
    """Update usage totals and stop when a hard budget is exceeded.

    Returns *True* if the loop should exit (budget blown).
    """
    if not response.meta or not response.meta.usage:
        return False

    from agent.core.tokens import TokenUsage, calculate_cost, get_pricing

    usage = TokenUsage.from_dict(response.meta.usage)
    session.total_input_tokens += usage.input_tokens
    session.total_output_tokens += usage.output_tokens

    pricing = get_pricing(config.resolve_provider().model)
    if pricing:
        session.total_cost += calculate_cost(usage, pricing)

    _token_budget = config.effective_token_budget()
    if _token_budget > 0 and session.total_tokens >= _token_budget:
        session.state = AgentState.BUDGET_EXCEEDED
        emit(
            session,
            on_event,
            ErrorEvent(
                message=f"Token budget exceeded ({session.total_tokens}/{_token_budget})",
                recoverable=False,
            ),
        )
        return True

    _cost_limit = config.effective_cost_limit()
    if _cost_limit > 0 and session.total_cost >= _cost_limit:
        session.state = AgentState.BUDGET_EXCEEDED
        emit(
            session,
            on_event,
            ErrorEvent(
                message=(f"Cost limit exceeded (${session.total_cost:.4f}/${_cost_limit:.4f})"),
                recoverable=False,
            ),
        )
        return True

    return False


def append_internal_user_message(
    session: Session,
    on_event,
    content: str,
    *,
    reason: str,
) -> None:
    """Add a synthetic user message for loop-internal recovery flows."""
    message = session.add_user_message(content)
    message.data["internal"] = True
    message.data["reason"] = reason
    if on_event:
        on_event(message)


def parse_stop(reason: str) -> StopReason:
    """Parse a provider stop-reason string, falling back to ``END_TURN``."""
    try:
        return StopReason(reason)
    except ValueError:
        return StopReason.END_TURN


def format_refusal(stop_details: dict[str, Any] | None) -> str:
    """Render a provider refusal into one human-readable line.

    ``stop_details`` is the provider's structured reason (Anthropic supplies
    ``category`` and often ``explanation``); it may be absent entirely, in
    which case the caller still gets a usable message.
    """
    if not stop_details:
        return "no reason supplied by the provider"
    category = str(stop_details.get("category") or "").strip()
    explanation = str(stop_details.get("explanation") or "").strip()
    if category and explanation:
        return f"{category} — {explanation}"
    return category or explanation or "no reason supplied by the provider"


def detect_truncated_tool_call(
    response: ProviderResponse,
    max_tokens: int,
) -> tuple[ToolCall, str] | None:
    """Detect a ``max_tokens``-induced tool-argument truncation.

    Some providers (notably Anthropic) return ``stop_reason="tool_use"`` —
    *not* ``"max_tokens"`` — when a ``tool_use`` block's argument JSON is cut
    off because the response hit the configured ``max_tokens`` cap. The
    arguments come back as a partial, unparsable JSON string, which the tool
    dispatcher then rejects with ``invalid_arguments``. The model retries the
    same call, hits the same cap, and the loop spins.

    Returns ``(tool_call, raw_payload)`` when **all** of the following hold:

    1. The response contains at least one tool-use block.
    2. ``usage.output_tokens >= max_tokens`` (i.e. the cap was reached).
    3. The tool-call arguments cannot be parsed as JSON.

    Returns ``None`` otherwise. The check is deliberately defensive about
    missing ``meta``/``usage`` fields so it works with any provider, including
    streaming collectors that surface the unparsable payload as
    ``arguments={"raw": <partial JSON>}``.
    """
    if max_tokens <= 0:
        return None
    if not response.tool_calls:
        return None
    if not response.meta or not response.meta.usage:
        return None

    output_tokens = response.meta.usage.get("output_tokens", 0) or 0
    if output_tokens < max_tokens:
        return None

    for tc in response.tool_calls:
        args = tc.arguments
        if not isinstance(args, dict):
            continue

        # Streaming-collector fallback: both Anthropic and OpenAI adapters
        # store the raw partial JSON under a single ``"raw"`` key when the
        # accumulated argument string fails ``json.loads``. A well-formed
        # tool call never produces this shape, so seeing it is a strong
        # signal that the JSON was truncated mid-stream.
        if set(args.keys()) == {"raw"}:
            raw = args.get("raw")
            if isinstance(raw, str):
                try:
                    json.loads(raw)
                except (ValueError, TypeError):
                    return tc, raw
                # Parseable raw payload — the model legitimately maxed out
                # while emitting valid JSON; not a truncation event.
                continue

        # Some providers may stash the unparsed payload on event metadata.
        truncated_raw = tc.data.get("truncated_arguments") if tc.data else None
        if isinstance(truncated_raw, str):
            try:
                json.loads(truncated_raw)
            except (ValueError, TypeError):
                return tc, truncated_raw

    return None


# How often in a row the loop compacts and retries after the provider ran out
# of context; a further overflow is reported as an error.
MAX_OVERFLOW_RECOVERIES = 2


def response_hit_context_limit(response: ProviderResponse, context_window: int) -> bool:
    """True when the response stopped at the context window, cut off mid-way.

    Some servers (llama.cpp-style engines) end generation silently once input
    plus output fill the window, returning a tool call without its arguments
    or an empty answer. A finished text answer that happens to end near the
    limit is kept.
    """
    if context_window <= 0 or not response.meta or not response.meta.usage:
        return False
    usage = response.meta.usage
    used = (
        usage.get("input_tokens", 0)
        + usage.get("cache_read_tokens", 0)
        + usage.get("cache_write_tokens", 0)
        + usage.get("output_tokens", 0)
    )
    if used < context_window - max(256, context_window // 64):
        return False
    return (
        bool(response.tool_calls)
        or not response.content.strip()
        or response.stop_reason == StopReason.MAX_TOKENS.value
    )


async def compact_for_overflow(
    session: Session,
    provider: Any,
    config: AgentConfig,
    on_event,
    *,
    include_reasoning: bool | str,
    overhead_tokens: int,
    log,
    log_extra: dict[str, str],
) -> bool:
    """Compact after the provider ran out of context; True when the step can be retried.

    Needs ``compaction.enabled``. Cuts inside the latest turn if it has to
    (``compact_session(overflow=True)``).
    """
    if not config.compaction.enabled:
        return False
    from agent.core.compaction.compaction import compact_session

    try:
        result = await compact_session(
            session,
            provider,
            config.effective_context_window(),
            config.compaction,
            overflow=True,
            emit=lambda e: emit(session, on_event, e),
            include_reasoning=include_reasoning,
            overhead_tokens=overhead_tokens,
        )
    except Exception:
        log.exception("Compaction after a context overflow failed", extra=log_extra)
        return False
    if result is None:
        log.warning("Context overflow, but there is nothing left to compact", extra=log_extra)
        return False
    log.info(
        "Compacted after a context overflow: %d tokens before, %d events removed",
        result.tokens_before,
        result.events_removed,
        extra=log_extra,
    )
    return True


async def retry_cut_off_response(
    session: Session,
    provider: Any,
    response: ProviderResponse,
    provider_ms: float,
    config: AgentConfig,
    on_event,
    *,
    include_reasoning: bool | str,
    overhead_tokens: int,
    log,
    log_extra: dict[str, str],
) -> tuple[str, ProviderResponse]:
    """Drop a response cut off at the context window and compact for a retry.

    Returns ``("accept", response)`` for a response that fit the window;
    ``("retry", response)`` after the cut-off response was recorded (usage
    only, no reasoning or tool calls) and the session compacted — run the step
    again; ``("stop", response)`` when its usage blew the budget; and
    ``("keep", response)`` when nothing could be compacted — the caller goes
    on with *response*, whose usage is already recorded (``meta`` is ``None``).
    """
    if not response_hit_context_limit(response, config.effective_context_window()):
        return "accept", response
    log.warning(
        "Response cut off at the context window at step %d (%s)",
        session.step_count,
        response.meta.usage if response.meta else {},
        extra=log_extra,
    )
    emit_provider_observation(session, on_event, replace(response, reasoning=[]), provider_ms)
    if apply_usage_and_budget(session, on_event, response, config):
        return "stop", response
    emit(
        session,
        on_event,
        ErrorEvent(
            message="Response cut off at the context limit — compacting and retrying",
            recoverable=True,
        ),
    )
    if await compact_for_overflow(
        session,
        provider,
        config,
        on_event,
        include_reasoning=include_reasoning,
        overhead_tokens=overhead_tokens,
        log=log,
        log_extra=log_extra,
    ):
        return "retry", response
    return "keep", replace(response, meta=None)
