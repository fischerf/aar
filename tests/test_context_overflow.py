"""Context that outgrows the window: calibrated estimates, cuts inside a turn,
compact-and-retry after a "prompt too long" error or a response cut off at the window."""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from agent.core.compaction.compaction import (
    compact_session,
    context_scale,
    effective_keep_recent,
    estimate_event_tokens,
    estimate_message_tokens,
    estimate_session_context,
    find_event_cut_point,
    step_boundaries,
)
from agent.core.compaction.utils import fit_conversation, serialize_conversation
from agent.core.config import (
    AgentConfig,
    CompactionConfig,
    ProviderConfig,
    SafetyConfig,
    ToolConfig,
)
from agent.core.events import (
    CompactionEvent,
    ErrorEvent,
    ProviderMeta,
    ReasoningBlock,
    ToolCall,
    ToolResult,
    UserMessage,
)
from agent.core.loop import run_loop
from agent.core.session import Session
from agent.core.state import AgentState
from agent.providers.base import ProviderResponse
from agent.providers.errors import (
    ContextOverflow,
    RateLimited,
    classify_provider_exception,
    is_context_overflow,
)
from agent.tools.execution import ToolExecutor
from tests.conftest import MockProvider

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _meta(input_tokens: int, output_tokens: int = 100) -> ProviderMeta:
    return ProviderMeta(
        provider="mock",
        model="mock-1",
        usage={"input_tokens": input_tokens, "output_tokens": output_tokens},
    )


def _tool_step(session: Session, n: int, reasoning: str = "", result: str = "ok") -> None:
    """One agent step in loop order: meta, reasoning, tool call, assistant, result."""
    session.append(_meta(1000))
    if reasoning:
        session.append(ReasoningBlock(content=reasoning))
    session.add_tool_call(tool_name="read_file", tool_call_id=f"tc_{n}", arguments={"path": "a"})
    session.add_assistant_message("", stop_reason="tool_use")
    session.add_tool_result(tool_call_id=f"tc_{n}", tool_name="read_file", output=result)


def _one_long_turn(steps: int = 6, reasoning_chars: int = 8000) -> Session:
    session = Session()
    session.add_user_message("Build the taskbar widget")
    for n in range(steps):
        _tool_step(session, n, reasoning="r" * reasoning_chars, result="x" * 400)
    return session


def _summarizer(text: str = "## Goal\nBuild the widget") -> AsyncMock:
    provider = AsyncMock()
    provider.complete = AsyncMock(return_value=MagicMock(content=text))
    provider.config = ProviderConfig(name="mock", model="m", max_tokens=1000)
    return provider


def _assert_tool_pairs_intact(session: Session) -> None:
    calls = {e.tool_call_id for e in session.events if isinstance(e, ToolCall)}
    results = {e.tool_call_id for e in session.events if isinstance(e, ToolResult)}
    assert calls == results


# ---------------------------------------------------------------------------
# 1. Estimates count reasoning and follow the provider's real count
# ---------------------------------------------------------------------------


class TestEstimates:
    def test_message_estimate_counts_reasoning_content(self):
        plain = {"role": "assistant", "content": "x" * 400}
        with_reasoning = {**plain, "reasoning_content": "r" * 4000}
        assert estimate_message_tokens(with_reasoning) == estimate_message_tokens(plain) + 1000

    def test_event_estimate_counts_reasoning_only_when_sent(self):
        block = ReasoningBlock(content="r" * 400)
        assert estimate_event_tokens(block) == 0
        assert estimate_event_tokens(block, include_reasoning=True) == 100

    def test_scale_from_real_input(self):
        session = Session()
        session.add_user_message("x" * 4000)  # estimate 1000
        session.append(_meta(input_tokens=2500))
        assert context_scale(session) == pytest.approx(2.5)
        assert session.metadata["context_scale"] == pytest.approx(2.5)

    def test_scale_includes_overhead_and_is_clamped(self):
        session = Session()
        session.add_user_message("x" * 4000)  # estimate 1000
        session.append(_meta(input_tokens=3000))
        assert context_scale(session, overhead_tokens=1000) == pytest.approx(1.5)
        session.append(_meta(input_tokens=500_000))
        assert context_scale(session) == 4.0  # capped
        session.append(_meta(input_tokens=10))
        assert context_scale(session) == 1.0  # never below the plain estimate

    def test_usage_before_a_compaction_is_ignored(self):
        session = Session()
        session.add_user_message("x" * 4000)
        session.append(_meta(input_tokens=60_000))
        session.append(CompactionEvent(compaction_id="c", status="completed"))
        session.metadata["context_scale"] = 2.0
        assert context_scale(session) == 2.0  # stored value, not 60 000 / 1 000
        assert estimate_session_context(session) == 2000  # 1000 estimated * 2.0

    def test_session_context_is_last_usage_plus_new_results(self):
        session = Session()
        session.add_user_message("x" * 4000)  # estimate 1000
        session.append(_meta(input_tokens=2000, output_tokens=300))  # scale 2.0
        session.add_tool_call(tool_name="grep", tool_call_id="t1", arguments={})
        session.add_assistant_message("", stop_reason="tool_use")
        session.add_tool_result(tool_call_id="t1", tool_name="grep", output="y" * 4000)
        assert estimate_session_context(session) == 2000 + 300 + 2000

    def test_the_reported_session_shape(self):
        """aar.log of the bug: estimate ~21k while the server counted 65k.

        One turn whose reasoning (sent back) the estimate did not see.
        """
        session = Session()
        session.add_user_message("mach weiter")
        _tool_step(session, 0, reasoning="r" * 74_000)
        session.append(_meta(input_tokens=65_095, output_tokens=438))
        ctx = estimate_session_context(session, include_reasoning=True)
        assert ctx >= 65_095


# ---------------------------------------------------------------------------
# 2. Cut points: inside a long turn, never inside a tool exchange
# ---------------------------------------------------------------------------


class TestCutPoints:
    def test_boundaries_never_split_a_tool_exchange(self):
        session = _one_long_turn(steps=3)
        events = session.events
        for j in step_boundaries(events):
            before, after = events[:j], events[j:]
            calls_before = {e.tool_call_id for e in before if isinstance(e, ToolCall)}
            results_after = {e.tool_call_id for e in after if isinstance(e, ToolResult)}
            assert not calls_before & results_after
            assert not isinstance(events[j], ToolResult)

    def test_cut_inside_the_latest_turn(self):
        session = _one_long_turn(steps=6, reasoning_chars=8000)
        cut = find_event_cut_point(session.events, 5000, include_reasoning=True)
        assert cut > 1  # not before the user message: inside the turn
        assert cut in step_boundaries(session.events)

    def test_prefers_the_start_of_a_turn(self):
        session = Session()
        for i in range(4):
            session.add_user_message(f"q{i} " + "x" * 2000)
            session.add_assistant_message("a" * 2000)
        cut = find_event_cut_point(session.events, 1500)
        assert isinstance(session.events[cut], UserMessage)

    def test_without_reasoning_the_estimate_keeps_everything(self):
        # The bug: reasoning not counted, so "everything fits".
        session = _one_long_turn(steps=6, reasoning_chars=20_000)  # 30 000 tokens of it
        assert find_event_cut_point(session.events, 24_000) == 0
        assert find_event_cut_point(session.events, 24_000, include_reasoning=True) > 0

    def test_keep_recent_is_capped_below_the_threshold(self):
        config = CompactionConfig(reserve_tokens=32_768, keep_recent_tokens=24_000)
        assert effective_keep_recent(config, 65_536) == 16_384
        assert effective_keep_recent(config, 0) == 24_000


class TestCompactSession:
    @pytest.mark.asyncio
    async def test_real_count_over_threshold_compacts_a_single_turn(self):
        """The reported bug: should_compact fired, the cut point found nothing."""
        session = _one_long_turn(steps=6, reasoning_chars=8000)
        session.append(_meta(input_tokens=60_000, output_tokens=500))
        config = CompactionConfig(enabled=True, reserve_tokens=16_384, keep_recent_tokens=24_000)

        result = await compact_session(
            session, _summarizer(), 65_536, config, include_reasoning=True
        )

        assert result is not None and result.events_removed > 1
        _assert_tool_pairs_intact(session)
        summary = session.events[0]
        assert isinstance(summary, UserMessage)
        assert "## Current user request (verbatim)\nBuild the taskbar widget" in summary.content
        assert session.metadata["compaction_request"] == "Build the taskbar widget"

    @pytest.mark.asyncio
    async def test_request_carries_over_to_the_next_compaction(self):
        session = _one_long_turn(steps=6, reasoning_chars=8000)
        session.append(_meta(input_tokens=60_000))
        config = CompactionConfig(enabled=True, reserve_tokens=16_384, keep_recent_tokens=4_000)
        await compact_session(session, _summarizer(), 65_536, config, include_reasoning=True)
        for n in range(10, 16):
            _tool_step(session, n, reasoning="r" * 8000)
        session.append(_meta(input_tokens=60_000))

        await compact_session(session, _summarizer(), 65_536, config, include_reasoning=True)

        assert "Build the taskbar widget" in session.events[0].content

    @pytest.mark.asyncio
    async def test_overflow_forces_a_cut_inside_the_turn(self):
        session = _one_long_turn(steps=4, reasoning_chars=200)
        result = await compact_session(session, _summarizer(), 0, CompactionConfig(), overflow=True)
        assert result is not None
        _assert_tool_pairs_intact(session)

    @pytest.mark.asyncio
    async def test_manual_compact_of_one_turn_still_does_nothing(self):
        session = _one_long_turn(steps=4, reasoning_chars=200)
        provider = _summarizer()
        assert await compact_session(session, provider, 0, CompactionConfig(), force=True) is None
        provider.complete.assert_not_called()

    @pytest.mark.asyncio
    async def test_summary_request_fits_the_window(self):
        session = Session()
        for i in range(30):
            session.add_user_message(f"q{i} " + "x" * 6000)
            session.add_assistant_message("a" * 6000)
        session.append(_meta(input_tokens=95_000))
        provider = _summarizer()
        config = CompactionConfig(enabled=True, reserve_tokens=8_000, keep_recent_tokens=2_000)

        await compact_session(session, provider, 32_768, config)

        prompt = provider.complete.await_args.kwargs["messages"][0]["content"]
        assert len(prompt) < (32_768 - 8_000) * 4
        assert "characters of the conversation left out" in prompt


class TestSerialization:
    def test_fit_keeps_start_and_end(self):
        text = "START" + "m" * 10_000 + "END"
        fitted = fit_conversation(text, 1000)
        assert fitted.startswith("START") and fitted.endswith("END")
        assert len(fitted) < 1100

    def test_long_tool_arguments_are_shortened(self):
        msgs = [
            {
                "role": "assistant",
                "content": [
                    {"type": "tool_use", "name": "write_file", "input": {"content": "z" * 9000}}
                ],
            }
        ]
        assert len(serialize_conversation(msgs)) < 3000


# ---------------------------------------------------------------------------
# 4. "Prompt too long" errors
# ---------------------------------------------------------------------------


class TestOverflowErrors:
    @pytest.mark.parametrize(
        "message",
        [
            "Prompt length exceeds engine max_ctx",
            "This model's maximum context length is 32768 tokens. However, you requested 40000",
            "prompt is too long: 210000 tokens > 200000 maximum",
            "the request exceeds the available context size, try increasing it",
            "The input token count (1200000) exceeds the maximum number of tokens allowed",
            "Error code: 413 - {'error': {'type': 'request_too_large', 'message': "
            "'Request exceeds the maximum size'}}",
            "413 Request Entity Too Large",
            "At least one of the image dimensions exceed max allowed size for many-image "
            "requests: 2000 pixels",
        ],
    )
    def test_recognised(self, message):
        assert is_context_overflow(Exception(message))
        assert isinstance(classify_provider_exception(Exception(message)), ContextOverflow)

    def test_cause_chain(self):
        try:
            try:
                raise ValueError("Prompt length exceeds engine max_ctx")
            except ValueError as inner:
                raise RuntimeError("stream failed") from inner
        except RuntimeError as outer:
            assert is_context_overflow(outer)

    def test_unrelated_errors_are_not_overflow(self):
        assert not is_context_overflow(Exception("invalid api key"))
        assert not is_context_overflow(RateLimited("too many tokens per minute, context size"))


# ---------------------------------------------------------------------------
# 4 + 5. The loop compacts and retries
# ---------------------------------------------------------------------------


class _ScriptedProvider(MockProvider):
    """MockProvider whose queue may hold exceptions to raise."""

    def __init__(self, items: list[Any], window: int = 0) -> None:
        super().__init__(ProviderConfig(name="mock", model="mock-1", context_window=window))
        self._items = list(items)

    async def complete(self, messages, tools=None, system=""):
        self.call_history.append({"messages": messages, "tools": tools, "system": system})
        item = self._items.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item


def _text(content: str, input_tokens: int = 10, output_tokens: int = 5) -> ProviderResponse:
    return ProviderResponse(
        content=content, stop_reason="end_turn", meta=_meta(input_tokens, output_tokens)
    )


def _loop_config(window: int = 4096, enabled: bool = True) -> AgentConfig:
    return AgentConfig(
        provider=ProviderConfig(name="mock", model="mock-1", context_window=window),
        max_steps=10,
        timeout=30.0,
        context_strategy="summarize",
        compaction=CompactionConfig(enabled=enabled, reserve_tokens=512, keep_recent_tokens=100),
    )


def _history(session: Session) -> None:
    for i in range(3):
        session.add_user_message(f"earlier question {i} " + "x" * 400)
        session.add_assistant_message("earlier answer " + "y" * 400)
    session.add_user_message("now this")


@pytest.mark.asyncio
async def test_overflow_error_compacts_and_retries(tool_registry):
    provider = _ScriptedProvider(
        [
            Exception("Prompt length exceeds engine max_ctx"),
            _text("## Goal\nsummary"),  # the compaction's summary call
            _text("answer"),
        ]
    )
    session = Session()
    _history(session)
    executor = ToolExecutor(tool_registry, ToolConfig(), SafetyConfig())

    await run_loop(session, provider, executor, _loop_config())

    assert session.state == AgentState.COMPLETED
    assert any(isinstance(e, CompactionEvent) and e.status == "completed" for e in session.events)
    assert session.events[0].data.get("compaction_id")
    assert not [e for e in session.events if isinstance(e, ErrorEvent) and not e.recoverable]


@pytest.mark.asyncio
async def test_overflow_without_compaction_is_an_error(tool_registry):
    provider = _ScriptedProvider([Exception("Prompt length exceeds engine max_ctx")])
    session = Session()
    _history(session)
    executor = ToolExecutor(tool_registry, ToolConfig(), SafetyConfig())

    await run_loop(session, provider, executor, _loop_config(enabled=False))

    assert session.state == AgentState.ERROR
    errors = [e for e in session.events if isinstance(e, ErrorEvent)]
    assert "max_ctx" in errors[-1].message


@pytest.mark.asyncio
async def test_repeated_overflow_gives_up(tool_registry):
    overflow = Exception("Prompt length exceeds engine max_ctx")
    provider = _ScriptedProvider(
        [overflow, _text("## Goal\ns1"), overflow, _text("## Goal\ns2"), overflow]
    )
    session = Session()
    _history(session)
    for i in range(3):
        session.add_user_message(f"more {i} " + "x" * 400)
        session.add_assistant_message("more " + "y" * 400)
    session.add_user_message("go")
    executor = ToolExecutor(tool_registry, ToolConfig(), SafetyConfig())

    await run_loop(session, provider, executor, _loop_config())

    assert session.state == AgentState.ERROR


@pytest.mark.asyncio
async def test_response_cut_off_at_the_window_is_dropped_and_retried(tool_registry):
    cut_off = ProviderResponse(
        content="",
        tool_calls=[ToolCall(tool_name="echo", tool_call_id="cut", arguments={})],
        stop_reason="tool_use",
        reasoning=[ReasoningBlock(content="long thought")],
        meta=_meta(input_tokens=3900, output_tokens=190),  # 4090 of 4096
    )
    provider = _ScriptedProvider([cut_off, _text("## Goal\nsummary"), _text("answer")])
    session = Session()
    _history(session)
    executor = ToolExecutor(tool_registry, ToolConfig(), SafetyConfig())

    await run_loop(session, provider, executor, _loop_config(window=4096))

    assert session.state == AgentState.COMPLETED
    # The cut-off tool call never ran and its reasoning is not in the history.
    assert not [e for e in session.events if isinstance(e, ToolCall)]
    assert not [e for e in session.events if isinstance(e, ToolResult)]
    assert not [e for e in session.events if isinstance(e, ReasoningBlock)]
    # Its usage still counts.
    assert session.total_input_tokens >= 3900
    notes = [e.message for e in session.events if isinstance(e, ErrorEvent)]
    assert any("cut off at the context limit" in m for m in notes)


@pytest.mark.asyncio
async def test_finished_answer_near_the_window_is_kept(tool_registry):
    provider = _ScriptedProvider([_text("complete answer", input_tokens=3900, output_tokens=190)])
    session = Session()
    session.add_user_message("q")
    executor = ToolExecutor(tool_registry, ToolConfig(), SafetyConfig())

    await run_loop(session, provider, executor, _loop_config(window=4096))

    assert session.state == AgentState.COMPLETED
    assert len(provider.call_history) == 1
