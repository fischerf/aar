"""Core loop tests — termination, tool handling, timeout, cancellation, errors."""

from __future__ import annotations

import asyncio

import pytest

from agent.core.config import AgentConfig, ProviderConfig, SafetyConfig, ToolConfig
from agent.core.events import (
    AssistantMessage,
    ErrorEvent,
    EventType,
    ProviderMeta,
    ReasoningBlock,
    StopReason,
    StreamChunk,
    ToolCall,
    ToolResult,
    UserMessage,
)
from agent.core.loop import run_loop
from agent.core.session import Session
from agent.core.state import AgentState
from agent.providers.base import ProviderResponse, StreamDelta
from agent.tools.execution import ToolExecutor
from tests.conftest import MockProvider, StreamingMockProvider

# ---------------------------------------------------------------------------
# Loop termination
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_loop_terminates_on_end_turn(mock_provider, tool_registry, default_config):
    """Loop should stop when provider returns end_turn stop reason."""
    mock_provider.enqueue_text("Hello!", stop="end_turn")
    session = Session()
    session.add_user_message("Hi")

    executor = ToolExecutor(tool_registry, ToolConfig(), SafetyConfig())
    result = await run_loop(session, mock_provider, executor, default_config)

    assert result.state == AgentState.COMPLETED
    assert result.step_count == 1
    assistant_msgs = [e for e in result.events if isinstance(e, AssistantMessage)]
    assert len(assistant_msgs) == 1
    assert assistant_msgs[0].content == "Hello!"


@pytest.mark.asyncio
async def test_loop_continues_after_max_tokens(mock_provider, tool_registry, default_config):
    """Loop should inject a continuation prompt after max_tokens instead of stopping."""
    mock_provider.enqueue_text("Truncated response", stop="max_tokens")
    mock_provider.enqueue_text("continued and complete", stop="end_turn")
    session = Session()
    session.add_user_message("Tell me a long story")

    executor = ToolExecutor(tool_registry, ToolConfig(), SafetyConfig())
    result = await run_loop(session, mock_provider, executor, default_config)

    assert result.state == AgentState.COMPLETED
    assert result.step_count == 2
    assistant_msgs = [e for e in result.events if isinstance(e, AssistantMessage)]
    assert assistant_msgs[0].stop_reason == StopReason.MAX_TOKENS
    assert assistant_msgs[-1].content == "continued and complete"
    internal_messages = [
        e for e in result.events if isinstance(e, UserMessage) and e.data.get("internal")
    ]
    assert len(internal_messages) == 1
    assert internal_messages[0].data["reason"] == "max_tokens_recovery"


@pytest.mark.asyncio
async def test_loop_enforces_max_steps(mock_provider, tool_registry):
    """Loop should stop after max_steps even if provider keeps going."""
    from agent.core.guardrails import GuardrailsConfig

    config = AgentConfig(
        provider=ProviderConfig(name="mock"),
        max_steps=3,
        timeout=30.0,
        guardrails=GuardrailsConfig(max_repeated_tool_steps=10),
    )
    # Enqueue tool calls that never resolve to a final answer
    for i in range(5):
        mock_provider.enqueue_tool_call("echo", {"message": f"step {i}"}, f"tc_{i}")
    mock_provider.enqueue_text("final")

    session = Session()
    session.add_user_message("Loop forever")

    executor = ToolExecutor(tool_registry, ToolConfig(), SafetyConfig())
    result = await run_loop(session, mock_provider, executor, config)

    assert result.step_count == 3
    errors = [e for e in result.events if isinstance(e, ErrorEvent)]
    assert any("max steps" in e.message.lower() for e in errors)


@pytest.mark.asyncio
async def test_loop_enforces_timeout(tool_registry):
    """Loop should stop when timeout is exceeded.

    The timeout is checked at the top of each iteration. We make the
    provider slow (0.15s) so that after the first call completes,
    elapsed > timeout on the second iteration's check.
    We queue tool-call responses (not end_turn) so the loop doesn't
    exit on the first step.
    """
    from tests.conftest import MockProvider

    class SlowMockProvider(MockProvider):
        async def complete(self, messages, tools=None, system=""):
            await asyncio.sleep(0.15)  # Each call takes 150ms
            return await super().complete(messages, tools, system)

    provider = SlowMockProvider()
    # Queue tool calls so the loop continues (no end_turn to stop it)
    for i in range(10):
        provider.enqueue_tool_call("echo", {"message": f"step {i}"}, f"tc_{i}")

    config = AgentConfig(
        provider=ProviderConfig(name="mock"),
        max_steps=100,
        timeout=0.05,  # 50ms — fires on second iteration check (after 150ms elapsed)
    )

    session = Session()
    session.add_user_message("Hi")

    executor = ToolExecutor(tool_registry, ToolConfig(), SafetyConfig())
    result = await run_loop(session, provider, executor, config)

    assert result.state == AgentState.TIMED_OUT
    errors = [e for e in result.events if isinstance(e, ErrorEvent)]
    assert any("timed out" in e.message.lower() for e in errors)


# ---------------------------------------------------------------------------
# Tool-call handling
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_loop_executes_tool_call(mock_provider, tool_registry, default_config):
    """Loop should execute tool calls and continue with the result."""
    # Step 1: provider requests a tool call
    mock_provider.enqueue_tool_call("echo", {"message": "test"}, "tc_1")
    # Step 2: after seeing the result, provider gives final answer
    mock_provider.enqueue_text("Done: echo: test")

    session = Session()
    session.add_user_message("Call echo")

    executor = ToolExecutor(tool_registry, ToolConfig(), SafetyConfig())
    result = await run_loop(session, mock_provider, executor, default_config)

    assert result.state == AgentState.COMPLETED
    assert result.step_count == 2

    # Verify tool call and result events exist
    tool_calls = [e for e in result.events if isinstance(e, ToolCall)]
    tool_results = [e for e in result.events if isinstance(e, ToolResult)]
    assert len(tool_calls) == 1
    assert tool_calls[0].tool_name == "echo"
    assert len(tool_results) == 1
    assert tool_results[0].output == "echo: test"
    assert not tool_results[0].is_error


@pytest.mark.asyncio
async def test_loop_handles_unknown_tool(mock_provider, tool_registry, default_config):
    """Unknown tool calls should produce an error result, not crash."""
    mock_provider.enqueue_tool_call("nonexistent_tool", {"x": 1}, "tc_1")
    mock_provider.enqueue_text("Tool failed")

    session = Session()
    session.add_user_message("Call unknown tool")

    executor = ToolExecutor(tool_registry, ToolConfig(), SafetyConfig())
    result = await run_loop(session, mock_provider, executor, default_config)

    tool_results = [e for e in result.events if isinstance(e, ToolResult)]
    assert len(tool_results) == 1
    assert tool_results[0].is_error
    assert "unknown tool" in tool_results[0].output.lower()


@pytest.mark.asyncio
async def test_loop_detects_repetition_and_stops(mock_provider, tool_registry):
    """Loop should stop when the same tool-call pattern repeats too many times."""
    from agent.core.guardrails import GuardrailsConfig

    config = AgentConfig(
        provider=ProviderConfig(name="mock", model="mock-1"),
        max_steps=20,
        timeout=30.0,
        guardrails=GuardrailsConfig(max_repeated_tool_steps=3),
    )
    # Enqueue 4 identical tool calls: 1st is the initial, 2nd-4th are repeats.
    # The guard fires when repeated_tool_steps reaches 3 (on the 4th identical call).
    for _ in range(4):
        mock_provider.enqueue_tool_call("echo", {"message": "same"}, "tc_repeat")
    mock_provider.enqueue_text("Should not reach this")

    session = Session()
    session.add_user_message("Keep echoing")

    executor = ToolExecutor(tool_registry, ToolConfig(), SafetyConfig())
    result = await run_loop(session, mock_provider, executor, config)

    assert result.state == AgentState.ERROR
    errors = [e for e in result.events if isinstance(e, ErrorEvent)]
    assert any("stuck" in e.message.lower() or "loop" in e.message.lower() for e in errors)


@pytest.mark.asyncio
async def test_loop_allows_same_tool_with_different_args(mock_provider, tool_registry):
    """Calling the same tool with different arguments should NOT trigger the repetition guard."""
    from agent.core.guardrails import GuardrailsConfig

    config = AgentConfig(
        provider=ProviderConfig(name="mock", model="mock-1"),
        max_steps=20,
        timeout=30.0,
        guardrails=GuardrailsConfig(max_repeated_tool_steps=3),
    )
    # Same tool, different argument values each time — should NOT be considered repetition
    mock_provider.enqueue_tool_call("echo", {"message": "alpha"}, "tc_1")
    mock_provider.enqueue_tool_call("echo", {"message": "beta"}, "tc_2")
    mock_provider.enqueue_tool_call("echo", {"message": "gamma"}, "tc_3")
    mock_provider.enqueue_tool_call("echo", {"message": "delta"}, "tc_4")
    mock_provider.enqueue_text("All done")

    session = Session()
    session.add_user_message("Echo different things")

    executor = ToolExecutor(tool_registry, ToolConfig(), SafetyConfig())
    result = await run_loop(session, mock_provider, executor, config)

    assert result.state == AgentState.COMPLETED
    assert result.step_count == 5


@pytest.mark.asyncio
async def test_loop_stops_after_max_tokens_recovery_exhausted(mock_provider, tool_registry):
    """Loop should stop when max_tokens recoveries are exhausted."""
    from agent.core.guardrails import GuardrailsConfig

    config = AgentConfig(
        provider=ProviderConfig(name="mock", model="mock-1"),
        max_steps=20,
        timeout=30.0,
        guardrails=GuardrailsConfig(max_tokens_recoveries=1),
    )
    # First max_tokens → recovery → second max_tokens → no more recoveries → stop
    mock_provider.enqueue_text("Part 1", stop="max_tokens")
    mock_provider.enqueue_text("Part 2", stop="max_tokens")

    session = Session()
    session.add_user_message("Write something long")

    executor = ToolExecutor(tool_registry, ToolConfig(), SafetyConfig())
    result = await run_loop(session, mock_provider, executor, config)

    assert result.state == AgentState.COMPLETED
    assert result.step_count == 2
    assistant_msgs = [e for e in result.events if isinstance(e, AssistantMessage)]
    assert len(assistant_msgs) == 2
    assert assistant_msgs[0].stop_reason == StopReason.MAX_TOKENS
    assert assistant_msgs[1].stop_reason == StopReason.MAX_TOKENS
    # Only one internal recovery message (the second max_tokens is not recovered)
    internal_messages = [
        e for e in result.events if isinstance(e, UserMessage) and e.data.get("internal")
    ]
    assert len(internal_messages) == 1


@pytest.mark.asyncio
async def test_loop_handles_multiple_tool_calls(mock_provider, tool_registry, default_config):
    """Loop should handle multiple tool calls in a single response."""
    mock_provider._responses.append(
        ProviderResponse(
            content="Calling two tools",
            tool_calls=[
                ToolCall(tool_name="echo", tool_call_id="tc_1", arguments={"message": "first"}),
                ToolCall(tool_name="echo", tool_call_id="tc_2", arguments={"message": "second"}),
            ],
            stop_reason="tool_use",
            meta=ProviderMeta(
                provider="mock", model="mock-1", usage={"input_tokens": 10, "output_tokens": 20}
            ),
        )
    )
    mock_provider.enqueue_text("Got both results")

    session = Session()
    session.add_user_message("Call two tools")

    executor = ToolExecutor(tool_registry, ToolConfig(), SafetyConfig())
    result = await run_loop(session, mock_provider, executor, default_config)

    tool_results = [e for e in result.events if isinstance(e, ToolResult)]
    assert len(tool_results) == 2
    assert tool_results[0].output == "echo: first"
    assert tool_results[1].output == "echo: second"


# ---------------------------------------------------------------------------
# Error handling
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_loop_handles_provider_error(error_provider, tool_registry, default_config):
    """Provider errors should be caught and recorded, not crash."""
    session = Session()
    session.add_user_message("Hi")

    executor = ToolExecutor(tool_registry, ToolConfig(), SafetyConfig())
    result = await run_loop(session, error_provider, executor, default_config)

    assert result.state == AgentState.ERROR
    errors = [e for e in result.events if isinstance(e, ErrorEvent)]
    assert len(errors) == 1
    assert "Provider error" in errors[0].message


@pytest.mark.asyncio
async def test_loop_handles_tool_execution_error(
    mock_provider, failing_tool_registry, default_config
):
    """Tool execution errors should produce error results, not crash the loop."""
    mock_provider.enqueue_tool_call("bad_tool", {}, "tc_1")
    mock_provider.enqueue_text("Tool error handled")

    session = Session()
    session.add_user_message("Run bad tool")

    executor = ToolExecutor(failing_tool_registry, ToolConfig(), SafetyConfig())
    result = await run_loop(session, mock_provider, executor, default_config)

    assert result.state == AgentState.COMPLETED
    tool_results = [e for e in result.events if isinstance(e, ToolResult)]
    assert len(tool_results) == 1
    assert tool_results[0].is_error
    assert "something went wrong" in tool_results[0].output.lower()


# ---------------------------------------------------------------------------
# Reasoning blocks
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_loop_records_reasoning_blocks(mock_provider, tool_registry, default_config):
    """Reasoning blocks from the provider should be recorded in the session."""
    mock_provider._responses.append(
        ProviderResponse(
            content="The answer is 42",
            stop_reason="end_turn",
            reasoning=[ReasoningBlock(content="Let me think about this...")],
            meta=ProviderMeta(
                provider="mock", model="mock-1", usage={"input_tokens": 10, "output_tokens": 5}
            ),
        )
    )

    session = Session()
    session.add_user_message("What is the answer?")

    executor = ToolExecutor(tool_registry, ToolConfig(), SafetyConfig())
    result = await run_loop(session, mock_provider, executor, default_config)

    reasoning = [e for e in result.events if isinstance(e, ReasoningBlock)]
    assert len(reasoning) == 1
    assert "think about this" in reasoning[0].content


# ---------------------------------------------------------------------------
# Event callback
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_loop_fires_event_callback(mock_provider, tool_registry, default_config):
    """The on_event callback should fire for every event."""
    mock_provider.enqueue_tool_call("echo", {"message": "hi"}, "tc_1")
    mock_provider.enqueue_text("Done")

    collected: list = []
    session = Session()
    session.add_user_message("Test")

    executor = ToolExecutor(tool_registry, ToolConfig(), SafetyConfig())
    await run_loop(session, mock_provider, executor, default_config, on_event=collected.append)

    types = [e.type for e in collected]
    # Should have: provider_meta, assistant_message (tool_use), tool_call, tool_result,
    #              provider_meta, assistant_message (end_turn)
    assert EventType.PROVIDER_META in types
    assert EventType.ASSISTANT_MESSAGE in types
    assert EventType.TOOL_CALL in types
    assert EventType.TOOL_RESULT in types


# ---------------------------------------------------------------------------
# Cancellation
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_loop_respects_cancel_event(mock_provider, tool_registry, default_config):
    """Setting cancel_event before the loop starts should cancel immediately."""
    mock_provider.enqueue_text("Should not be reached")

    session = Session()
    session.add_user_message("Run forever")

    cancel_event = asyncio.Event()
    cancel_event.set()  # already set before the loop starts

    executor = ToolExecutor(tool_registry, ToolConfig(), SafetyConfig())
    result = await run_loop(
        session, mock_provider, executor, default_config, cancel_event=cancel_event
    )

    assert result.state == AgentState.CANCELLED
    errors = [e for e in result.events if isinstance(e, ErrorEvent)]
    assert any("cancelled" in e.message.lower() for e in errors)
    # Provider should never have been called
    assert len(mock_provider.call_history) == 0


@pytest.mark.asyncio
async def test_loop_cancel_event_mid_run(tool_registry, default_config):
    """Setting cancel_event between steps should stop the loop cleanly."""
    cancel_event = asyncio.Event()

    class CancellingProvider(MockProvider):
        async def complete(self, messages, tools=None, system=""):
            # Cancel after the first call
            cancel_event.set()
            return await super().complete(messages, tools, system)

    provider = CancellingProvider()
    # First step: tool call so the loop continues; cancel fires, second step is skipped
    provider.enqueue_tool_call("echo", {"message": "hi"}, "tc_1")
    provider.enqueue_text("Should not be reached")

    session = Session()
    session.add_user_message("Go")

    executor = ToolExecutor(tool_registry, ToolConfig(), SafetyConfig())
    result = await run_loop(session, provider, executor, default_config, cancel_event=cancel_event)

    assert result.state == AgentState.CANCELLED


@pytest.mark.asyncio
async def test_loop_handles_asyncio_cancelled_error(tool_registry, default_config):
    """asyncio task cancellation should set state to CANCELLED and re-raise."""

    class SlowProvider(MockProvider):
        async def complete(self, messages, tools=None, system=""):
            await asyncio.sleep(10)  # will be cancelled here
            return await super().complete(messages, tools, system)

    provider = SlowProvider()
    provider.enqueue_text("unreachable")

    session = Session()
    session.add_user_message("Hi")

    executor = ToolExecutor(tool_registry, ToolConfig(), SafetyConfig())

    task = asyncio.create_task(run_loop(session, provider, executor, default_config))
    await asyncio.sleep(0.01)  # let the task start
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task

    assert session.state == AgentState.CANCELLED


# ---------------------------------------------------------------------------
# ContextWindowEvent emission
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_loop_emits_context_window_event(mock_provider, tool_registry):
    """Loop should emit one ContextWindowEvent per turn when context_window is set."""
    from agent.core.events import ContextWindowEvent

    mock_provider.enqueue_text("Hello", stop="end_turn")
    session = Session()
    session.add_user_message("Hi")

    config = AgentConfig(
        provider=ProviderConfig(name="mock", model="mock-1"),
        max_steps=10,
        timeout=30.0,
        context_window=8192,
        context_strategy="sliding_window",
    )

    collected: list = []
    executor = ToolExecutor(tool_registry, ToolConfig(), SafetyConfig())
    await run_loop(session, mock_provider, executor, config, on_event=collected.append)

    ctx_events = [e for e in collected if isinstance(e, ContextWindowEvent)]
    assert len(ctx_events) == 1
    ev = ctx_events[0]
    assert ev.ctx_window == 8192
    assert ev.strategy == "sliding_window"
    assert ev.ctx_tokens >= 0
    assert ev.msgs_before >= 1
    assert ev.msgs_dropped == 0  # small conversation — nothing trimmed


@pytest.mark.asyncio
async def test_loop_context_window_event_dropped_messages(mock_provider, tool_registry):
    """msgs_dropped should be non-zero when the context window forces trimming."""
    from agent.core.events import ContextWindowEvent

    mock_provider.enqueue_text("Done", stop="end_turn")
    session = Session()
    # 15 user + 15 assistant = 30 history messages, each ~100 tokens
    for _ in range(15):
        session.events.append(UserMessage(content="x" * 400))
        session.events.append(AssistantMessage(content="y" * 400))
    session.add_user_message("Final question")

    config = AgentConfig(
        provider=ProviderConfig(name="mock", model="mock-1"),
        max_steps=10,
        timeout=30.0,
        context_window=100,  # tiny: only ~1 message fits
        context_strategy="sliding_window",
        # Counts toward ctx_tokens; the default one grows with .agent/rules.md of the checkout.
        system_prompt="You are a test agent.",
    )

    collected: list = []
    executor = ToolExecutor(tool_registry, ToolConfig(), SafetyConfig())
    await run_loop(session, mock_provider, executor, config, on_event=collected.append)

    ctx_events = [e for e in collected if isinstance(e, ContextWindowEvent)]
    assert len(ctx_events) == 1
    ev = ctx_events[0]
    assert ev.msgs_dropped > 0
    assert ev.msgs_after < ev.msgs_before
    assert ev.ctx_tokens <= ev.ctx_window


@pytest.mark.asyncio
async def test_loop_no_context_window_event_when_window_zero(mock_provider, tool_registry):
    """No ContextWindowEvent should be emitted when context_window is 0 (unset)."""
    from agent.core.events import ContextWindowEvent

    mock_provider.enqueue_text("Hello", stop="end_turn")
    session = Session()
    session.add_user_message("Hi")

    # default config has context_window=0 — no window management
    config = AgentConfig(
        provider=ProviderConfig(name="mock", model="mock-1"),
        max_steps=10,
        timeout=30.0,
    )

    collected: list = []
    executor = ToolExecutor(tool_registry, ToolConfig(), SafetyConfig())
    await run_loop(session, mock_provider, executor, config, on_event=collected.append)

    ctx_events = [e for e in collected if isinstance(e, ContextWindowEvent)]
    assert len(ctx_events) == 0


@pytest.mark.asyncio
async def test_provider_meta_has_duration(mock_provider, tool_registry, default_config):
    """ProviderMeta events should carry a non-negative duration_ms after the loop."""
    mock_provider.enqueue_text("Hi")

    session = Session()
    session.add_user_message("Hello")

    executor = ToolExecutor(tool_registry, ToolConfig(), SafetyConfig())
    result = await run_loop(session, mock_provider, executor, default_config)

    metas = [e for e in result.events if isinstance(e, ProviderMeta)]
    assert len(metas) == 1
    assert metas[0].duration_ms >= 0.0


@pytest.mark.asyncio
async def test_tool_result_has_duration(mock_provider, tool_registry, default_config):
    """ToolResult events should carry a non-negative duration_ms."""
    mock_provider.enqueue_tool_call("echo", {"message": "ping"}, "tc_1")
    mock_provider.enqueue_text("Done")

    session = Session()
    session.add_user_message("Call echo")

    executor = ToolExecutor(tool_registry, ToolConfig(), SafetyConfig())
    result = await run_loop(session, mock_provider, executor, default_config)

    tool_results = [e for e in result.events if isinstance(e, ToolResult)]
    assert len(tool_results) == 1
    assert tool_results[0].duration_ms >= 0.0


# ---------------------------------------------------------------------------
# Retry on recoverable errors
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_loop_retries_on_recoverable_error(tool_registry):
    """Loop should retry on recoverable errors and succeed when the provider recovers."""

    class FlakyProvider(MockProvider):
        def __init__(self):
            super().__init__()
            self._attempt = 0

        async def complete(self, messages, tools=None, system=""):
            self._attempt += 1
            if self._attempt == 1:
                raise ConnectionError("temporary network glitch")
            return await super().complete(messages, tools, system)

    provider = FlakyProvider()
    provider.enqueue_text("Recovered!")

    config = AgentConfig(
        provider=ProviderConfig(name="mock"),
        max_steps=10,
        timeout=30.0,
        max_retries=3,
    )

    session = Session()
    session.add_user_message("Hi")

    executor = ToolExecutor(tool_registry, ToolConfig(), SafetyConfig())
    result = await run_loop(session, provider, executor, config)

    assert result.state == AgentState.COMPLETED
    msgs = [e for e in result.events if isinstance(e, AssistantMessage)]
    assert msgs[0].content == "Recovered!"


@pytest.mark.asyncio
async def test_loop_gives_up_after_max_retries(tool_registry):
    """Loop should stop after exhausting retries on recoverable errors."""

    class AlwaysFailProvider(MockProvider):
        async def complete(self, messages, tools=None, system=""):
            raise ConnectionError("persistent network failure")

    provider = AlwaysFailProvider()

    config = AgentConfig(
        provider=ProviderConfig(name="mock"),
        max_steps=10,
        timeout=30.0,
        max_retries=2,
    )

    session = Session()
    session.add_user_message("Hi")

    executor = ToolExecutor(tool_registry, ToolConfig(), SafetyConfig())
    result = await run_loop(session, provider, executor, config)

    assert result.state == AgentState.ERROR
    errors = [e for e in result.events if isinstance(e, ErrorEvent)]
    assert len(errors) == 1


# ---------------------------------------------------------------------------
# State mapping: TIMED_OUT and MAX_STEPS
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_loop_max_steps_sets_max_steps_state(mock_provider, tool_registry):
    """Loop should set MAX_STEPS state when step limit is reached."""
    config = AgentConfig(
        provider=ProviderConfig(name="mock"),
        max_steps=2,
        timeout=30.0,
    )
    for i in range(5):
        mock_provider.enqueue_tool_call("echo", {"message": f"step {i}"}, f"tc_{i}")
    mock_provider.enqueue_text("final")

    session = Session()
    session.add_user_message("Loop")

    executor = ToolExecutor(tool_registry, ToolConfig(), SafetyConfig())
    result = await run_loop(session, mock_provider, executor, config)

    assert result.state == AgentState.MAX_STEPS


# ---------------------------------------------------------------------------
# Multiple event callbacks
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_agent_multiple_event_callbacks():
    """Agent.on_event should support multiple callbacks."""
    from agent.core.agent import Agent

    collected_a: list = []
    collected_b: list = []

    provider = MockProvider()
    provider.enqueue_text("Hello")

    agent = Agent(
        config=AgentConfig(provider=ProviderConfig(name="mock"), max_steps=5, timeout=10.0),
        provider=provider,
    )
    agent.on_event(collected_a.append)
    agent.on_event(collected_b.append)

    await agent.run("Hi")

    assert len(collected_a) > 0
    assert len(collected_a) == len(collected_b)


@pytest.mark.asyncio
async def test_agent_event_callback_error_isolation():
    """A failing callback must not prevent subsequent callbacks from firing."""
    from agent.core.agent import Agent

    collected: list = []

    def bad_callback(event):
        raise RuntimeError("boom")

    provider = MockProvider()
    provider.enqueue_text("Hello")

    agent = Agent(
        config=AgentConfig(provider=ProviderConfig(name="mock"), max_steps=5, timeout=10.0),
        provider=provider,
    )
    agent.on_event(bad_callback)
    agent.on_event(collected.append)

    await agent.run("Hi")

    # The second callback should still have received events despite the first one crashing
    assert len(collected) > 0


@pytest.mark.asyncio
async def test_agent_off_event():
    """off_event should remove a callback so it no longer fires."""
    from agent.core.agent import Agent

    collected: list = []

    provider = MockProvider()
    provider.enqueue_text("Hello")

    agent = Agent(
        config=AgentConfig(provider=ProviderConfig(name="mock"), max_steps=5, timeout=10.0),
        provider=provider,
    )
    agent.on_event(collected.append)
    agent.off_event(collected.append)

    await agent.run("Hi")

    assert len(collected) == 0


# ---------------------------------------------------------------------------
# Token-level streaming
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_streaming_emits_stream_chunks(streaming_mock_provider, tool_registry):
    """When streaming is enabled, the loop should emit StreamChunk events."""
    streaming_mock_provider.enqueue_stream(
        [
            StreamDelta(text="Hello"),
            StreamDelta(text=" world"),
            StreamDelta(text="!"),
            StreamDelta(done=True),
        ]
    )

    config = AgentConfig(
        provider=ProviderConfig(name="mock_stream"),
        max_steps=10,
        timeout=30.0,
        streaming=True,
    )

    session = Session()
    session.add_user_message("Hi")

    collected: list = []
    executor = ToolExecutor(tool_registry, ToolConfig(), SafetyConfig())
    result = await run_loop(
        session, streaming_mock_provider, executor, config, on_event=collected.append
    )

    assert result.state == AgentState.COMPLETED

    chunks = [e for e in collected if isinstance(e, StreamChunk)]
    # 3 text chunks + 1 finished chunk
    assert len(chunks) == 4
    assert chunks[0].text == "Hello"
    assert chunks[1].text == " world"
    assert chunks[2].text == "!"
    assert chunks[3].finished is True

    # Final assistant message should contain the full assembled text
    msgs = [e for e in collected if isinstance(e, AssistantMessage)]
    assert any(m.content == "Hello world!" for m in msgs)


@pytest.mark.asyncio
async def test_streaming_assembles_content(streaming_mock_provider, tool_registry):
    """Streaming should assemble fragmented tokens into a complete response."""
    streaming_mock_provider.enqueue_stream(
        [
            StreamDelta(text="The answer"),
            StreamDelta(text=" is 42"),
            StreamDelta(done=True),
        ]
    )

    config = AgentConfig(
        provider=ProviderConfig(name="mock_stream"),
        max_steps=10,
        timeout=30.0,
        streaming=True,
    )

    session = Session()
    session.add_user_message("What is the answer?")

    executor = ToolExecutor(tool_registry, ToolConfig(), SafetyConfig())
    result = await run_loop(session, streaming_mock_provider, executor, config)

    assert result.state == AgentState.COMPLETED
    msgs = [e for e in result.events if isinstance(e, AssistantMessage)]
    assert msgs[-1].content == "The answer is 42"


@pytest.mark.asyncio
async def test_streaming_with_tool_calls(streaming_mock_provider, tool_registry):
    """Streaming should handle tool call deltas and execute tools."""
    # First stream: tool call
    streaming_mock_provider.enqueue_stream(
        [
            StreamDelta(text="Let me check..."),
            StreamDelta(
                tool_call_delta={
                    "tool_call_id": "tc_stream_1",
                    "tool_name": "echo",
                    "arguments": {"message": "streamed"},
                    "data": {"provider_field": "value"},
                }
            ),
            StreamDelta(done=True),
        ]
    )
    # Second: final text (via complete fallback for simplicity)
    streaming_mock_provider.enqueue_stream(
        [
            StreamDelta(text="Done!"),
            StreamDelta(done=True),
        ]
    )

    config = AgentConfig(
        provider=ProviderConfig(name="mock_stream"),
        max_steps=10,
        timeout=30.0,
        streaming=True,
    )

    session = Session()
    session.add_user_message("Call echo")

    executor = ToolExecutor(tool_registry, ToolConfig(), SafetyConfig())
    result = await run_loop(session, streaming_mock_provider, executor, config)

    assert result.state == AgentState.COMPLETED
    tool_calls = [e for e in result.events if isinstance(e, ToolCall)]
    assert tool_calls[0].data["provider_field"] == "value"
    tool_results = [e for e in result.events if isinstance(e, ToolResult)]
    assert len(tool_results) == 1
    assert "echo: streamed" in tool_results[0].output


@pytest.mark.asyncio
async def test_streaming_with_reasoning(streaming_mock_provider, tool_registry):
    """Streaming should accumulate reasoning deltas into ReasoningBlock events."""
    streaming_mock_provider.enqueue_stream(
        [
            StreamDelta(reasoning_delta="Let me think"),
            StreamDelta(reasoning_delta=" about this..."),
            StreamDelta(text="The answer is 42"),
            StreamDelta(done=True),
        ]
    )

    config = AgentConfig(
        provider=ProviderConfig(name="mock_stream"),
        max_steps=10,
        timeout=30.0,
        streaming=True,
    )

    session = Session()
    session.add_user_message("Think hard")

    collected: list = []
    executor = ToolExecutor(tool_registry, ToolConfig(), SafetyConfig())
    result = await run_loop(
        session, streaming_mock_provider, executor, config, on_event=collected.append
    )

    assert result.state == AgentState.COMPLETED

    # Reasoning chunks were emitted as StreamChunks
    reasoning_chunks = [e for e in collected if isinstance(e, StreamChunk) and e.reasoning_text]
    assert len(reasoning_chunks) == 2

    # Reasoning block was assembled in the response and recorded
    reasoning_blocks = [e for e in result.events if isinstance(e, ReasoningBlock)]
    assert len(reasoning_blocks) == 1
    assert reasoning_blocks[0].content == "Let me think about this..."


@pytest.mark.asyncio
async def test_streaming_disabled_uses_complete(tool_registry):
    """When streaming=False, provider.stream() should not be called."""
    provider = StreamingMockProvider()
    provider.enqueue_text("Hello via complete")

    config = AgentConfig(
        provider=ProviderConfig(name="mock_stream"),
        max_steps=10,
        timeout=30.0,
        streaming=False,
    )

    session = Session()
    session.add_user_message("Hi")

    executor = ToolExecutor(tool_registry, ToolConfig(), SafetyConfig())
    result = await run_loop(session, provider, executor, config)

    assert result.state == AgentState.COMPLETED
    assert provider.stream_call_count == 0


@pytest.mark.asyncio
async def test_streaming_calls_stream_method(streaming_mock_provider, tool_registry):
    """When streaming=True, provider.stream() should be called."""
    streaming_mock_provider.enqueue_stream(
        [
            StreamDelta(text="Hi"),
            StreamDelta(done=True),
        ]
    )

    config = AgentConfig(
        provider=ProviderConfig(name="mock_stream"),
        max_steps=10,
        timeout=30.0,
        streaming=True,
    )

    session = Session()
    session.add_user_message("Hello")

    executor = ToolExecutor(tool_registry, ToolConfig(), SafetyConfig())
    await run_loop(session, streaming_mock_provider, executor, config)

    assert streaming_mock_provider.stream_call_count == 1


# ---------------------------------------------------------------------------
# H3: Stream teardown always emits finished=True
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_streaming_emits_finished_when_no_done_delta(streaming_mock_provider, tool_registry):
    """A stream that ends without done=True must still emit StreamChunk(finished=True).

    Without this, SSE/TUI consumers would block forever waiting for the end
    marker.
    """
    streaming_mock_provider.enqueue_stream(
        [
            StreamDelta(text="Partial"),
            StreamDelta(text=" content"),
            # Note: no done=True — provider closed the stream abruptly.
        ]
    )

    config = AgentConfig(
        provider=ProviderConfig(name="mock_stream"),
        max_steps=2,
        timeout=30.0,
        streaming=True,
    )

    session = Session()
    session.add_user_message("Hi")

    collected: list = []
    executor = ToolExecutor(tool_registry, ToolConfig(), SafetyConfig())
    await run_loop(session, streaming_mock_provider, executor, config, on_event=collected.append)

    finished = [e for e in collected if isinstance(e, StreamChunk) and e.finished]
    assert len(finished) >= 1, "stream must emit finished=True even without done delta"


@pytest.mark.asyncio
async def test_streaming_emits_finished_on_exception(tool_registry):
    """If the stream generator raises, the finished=True marker still fires."""
    from agent.core.config import ProviderConfig
    from agent.core.events import ErrorEvent
    from agent.providers.base import Provider

    class _BoomProvider(Provider):
        def __init__(self):
            super().__init__(ProviderConfig(name="boom", model="x"))

        @property
        def name(self):
            return "boom"

        @property
        def supports_streaming(self):
            return True

        async def complete(self, messages, tools=None, system=""):
            raise RuntimeError("unreachable")

        async def stream(self, messages, tools=None, system=""):
            yield StreamDelta(text="partial")
            raise RuntimeError("transport blew up")

    config = AgentConfig(
        provider=ProviderConfig(name="boom"),
        max_steps=1,
        timeout=30.0,
        streaming=True,
        max_retries=1,
    )

    session = Session()
    session.add_user_message("Hi")

    collected: list = []
    executor = ToolExecutor(tool_registry, ToolConfig(), SafetyConfig())
    await run_loop(session, _BoomProvider(), executor, config, on_event=collected.append)

    finished = [e for e in collected if isinstance(e, StreamChunk) and e.finished]
    assert len(finished) == 1, "stream-end marker must fire even on exception"

    # And the error should surface as an ErrorEvent (not silently swallow)
    errors = [e for e in collected if isinstance(e, ErrorEvent)]
    assert any(
        "transport blew up" in (e.message or "") or "Provider" in (e.message or "") for e in errors
    )


# ---------------------------------------------------------------------------
# Truncated tool-call detection (max_tokens-induced)
# ---------------------------------------------------------------------------


def _make_truncated_response(
    *,
    tool_name: str = "write_file",
    raw_payload: str = '{"path": "X',
    output_tokens: int = 10000,
    input_tokens: int = 10,
) -> ProviderResponse:
    """Mimic Anthropic returning ``stop_reason="tool_use"`` with truncated args.

    Streaming collectors (Anthropic + OpenAI) surface unparsable JSON as
    ``arguments={"raw": <partial JSON>}`` so the helper can spot it.
    """
    return ProviderResponse(
        content="",
        tool_calls=[
            ToolCall(
                tool_name=tool_name,
                tool_call_id="tc_truncated",
                arguments={"raw": raw_payload},
            )
        ],
        stop_reason="tool_use",
        meta=ProviderMeta(
            provider="mock",
            model="mock-1",
            usage={"input_tokens": input_tokens, "output_tokens": output_tokens},
        ),
    )


def test_detect_truncated_tool_call_positive():
    """Helper returns the offending tool call when JSON is truncated at the cap."""
    from agent.core.loop_helpers import detect_truncated_tool_call

    response = _make_truncated_response(output_tokens=10000)
    result = detect_truncated_tool_call(response, max_tokens=10000)

    assert result is not None
    tc, raw = result
    assert tc.tool_name == "write_file"
    assert raw == '{"path": "X'


def test_detect_truncated_tool_call_above_cap():
    """``output_tokens`` strictly above the cap also counts (defensive ``>=``)."""
    from agent.core.loop_helpers import detect_truncated_tool_call

    response = _make_truncated_response(output_tokens=10001)
    assert detect_truncated_tool_call(response, max_tokens=10000) is not None


def test_detect_truncated_tool_call_well_formed_at_cap():
    """Well-formed args with output_tokens at the cap must NOT be classified."""
    from agent.core.loop_helpers import detect_truncated_tool_call

    response = ProviderResponse(
        content="",
        tool_calls=[
            ToolCall(
                tool_name="write_file",
                tool_call_id="tc_ok",
                arguments={"path": "a.md", "content": "hi"},
            )
        ],
        stop_reason="tool_use",
        meta=ProviderMeta(
            provider="mock",
            model="mock-1",
            usage={"input_tokens": 10, "output_tokens": 10000},
        ),
    )

    assert detect_truncated_tool_call(response, max_tokens=10000) is None


def test_detect_truncated_tool_call_below_cap():
    """Even an unparsable raw payload below the cap is not a truncation event."""
    from agent.core.loop_helpers import detect_truncated_tool_call

    response = _make_truncated_response(output_tokens=500)
    assert detect_truncated_tool_call(response, max_tokens=10000) is None


def test_detect_truncated_tool_call_parseable_raw():
    """A ``{"raw": "<valid JSON>"}`` shape is not classified as truncated."""
    from agent.core.loop_helpers import detect_truncated_tool_call

    response = ProviderResponse(
        content="",
        tool_calls=[
            ToolCall(
                tool_name="write_file",
                tool_call_id="tc",
                arguments={"raw": '{"path": "a.md"}'},
            )
        ],
        stop_reason="tool_use",
        meta=ProviderMeta(
            provider="mock",
            model="mock-1",
            usage={"input_tokens": 10, "output_tokens": 10000},
        ),
    )

    assert detect_truncated_tool_call(response, max_tokens=10000) is None


def test_detect_truncated_tool_call_missing_usage():
    """No usage metadata ⇒ cannot detect truncation."""
    from agent.core.loop_helpers import detect_truncated_tool_call

    response = ProviderResponse(
        content="",
        tool_calls=[ToolCall(tool_name="x", tool_call_id="tc", arguments={"raw": "{"})],
        stop_reason="tool_use",
        meta=None,
    )
    assert detect_truncated_tool_call(response, max_tokens=10000) is None


def test_detect_truncated_tool_call_zero_max_tokens():
    """max_tokens<=0 means provider has no cap configured — short-circuit."""
    from agent.core.loop_helpers import detect_truncated_tool_call

    response = _make_truncated_response(output_tokens=10000)
    assert detect_truncated_tool_call(response, max_tokens=0) is None


@pytest.mark.asyncio
async def test_loop_recovers_from_truncated_tool_call(mock_provider, tool_registry):
    """Truncated tool call must trigger ``max_tokens`` recovery, not dispatch."""
    from agent.core.guardrails import GuardrailsConfig

    config = AgentConfig(
        provider=ProviderConfig(name="mock", model="mock-1", max_tokens=10000),
        max_steps=10,
        timeout=30.0,
        guardrails=GuardrailsConfig(max_tokens_recoveries=2),
    )

    # Step 1: truncated write_file (stop_reason="tool_use", output==max).
    mock_provider._responses.append(
        _make_truncated_response(
            tool_name="write_file",
            raw_payload='{"path": "FILTER_AND_NAVIGATE_DOC.md"',
            output_tokens=10000,
        )
    )
    # Step 2: model recovers and finishes cleanly.
    mock_provider.enqueue_text("all done", stop="end_turn")

    session = Session()
    session.add_user_message("write a 50KB file")

    executor = ToolExecutor(tool_registry, ToolConfig(), SafetyConfig())
    result = await run_loop(session, mock_provider, executor, config)

    assert result.state == AgentState.COMPLETED
    # Recovery counter incremented exactly once for the truncated call.
    assert result.metadata["guardrails"]["max_tokens_recovery_count"] == 1
    # The broken tool call must NOT have been dispatched.
    assert not any(isinstance(e, ToolCall) for e in result.events)
    assert not any(isinstance(e, ToolResult) for e in result.events)
    # An internal recovery user message was injected.
    internal = [e for e in result.events if isinstance(e, UserMessage) and e.data.get("internal")]
    assert len(internal) == 1
    assert internal[0].data["reason"] == "max_tokens_recovery"
    # The synthetic assistant message carries MAX_TOKENS stop reason.
    assistant_msgs = [e for e in result.events if isinstance(e, AssistantMessage)]
    assert assistant_msgs[0].stop_reason == StopReason.MAX_TOKENS


@pytest.mark.asyncio
async def test_loop_aborts_after_truncated_recoveries_exhausted(mock_provider, tool_registry):
    """After ``max_tokens_recoveries`` failures, surface a tool-named error."""
    from agent.core.guardrails import GuardrailsConfig

    config = AgentConfig(
        provider=ProviderConfig(name="mock", model="mock-1", max_tokens=10000),
        max_steps=10,
        timeout=30.0,
        guardrails=GuardrailsConfig(max_tokens_recoveries=1),
    )

    # Two consecutive truncated tool calls — second one exhausts recoveries.
    mock_provider._responses.append(
        _make_truncated_response(tool_name="write_file", output_tokens=10000)
    )
    mock_provider._responses.append(
        _make_truncated_response(tool_name="write_file", output_tokens=10000)
    )

    session = Session()
    session.add_user_message("write a giant file")

    executor = ToolExecutor(tool_registry, ToolConfig(), SafetyConfig())
    result = await run_loop(session, mock_provider, executor, config)

    assert result.state == AgentState.ERROR
    errors = [e for e in result.events if isinstance(e, ErrorEvent)]
    assert errors, "expected an ErrorEvent after exhausting recoveries"
    msg = errors[-1].message
    assert "write_file" in msg
    assert "truncated" in msg.lower()
    assert "max_tokens=10000" in msg
    # No tool dispatch ever happened.
    assert not any(isinstance(e, ToolCall) for e in result.events)
    assert not any(isinstance(e, ToolResult) for e in result.events)
    # Recovery counter saturated at the configured limit.
    assert result.metadata["guardrails"]["max_tokens_recovery_count"] == 1


# ---------------------------------------------------------------------------
# #2 — Extension-blocked tool calls must not corrupt provider message order
# ---------------------------------------------------------------------------


class TestBlockedToolCallMessageOrder:
    """Regression tests for #2 (review-2026-06-plan).

    When an extension ``BlockResult``s one of several tool calls, the
    blocked ``ToolCall`` + synthesized ``ToolResult`` must end up *after*
    the ``AssistantMessage`` in the event log. Otherwise
    ``events_to_messages`` flushes the blocked tool_result as a
    ``user(tool_result)`` block *before* the assistant's ``tool_use``,
    which Anthropic + OpenAI both reject with a 400 on the next call.
    """

    def _build_blocking_manager(self, blocked_tool_name: str):
        from agent.extensions.api import BlockResult, ExtensionAPI
        from agent.extensions.loader import ExtensionInfo
        from agent.extensions.manager import ExtensionManager

        def blocker(event, ctx):
            if getattr(event, "tool_name", None) == blocked_tool_name:
                return BlockResult(reason="nope")
            return None

        mgr = ExtensionManager()
        api = ExtensionAPI(name="blocker")
        api._event_handlers["tool_call"] = [blocker]
        info = ExtensionInfo(name="blocker", source="user", path=None, api=api)
        mgr._extensions = [info]
        # ExtensionContext is built lazily in ``initialize``; ``fire_event``
        # only passes ``self._context`` through. For these tests it's fine to
        # leave it as None — our blocker never touches it.
        return mgr

    @pytest.mark.asyncio
    async def test_partial_block_pairs_each_tool_result_with_tool_use(
        self, mock_provider, tool_registry, default_config
    ):
        """Mixed blocked + allowed: every tool_result must follow its tool_use."""
        from agent.core.session import events_to_messages

        # Two tool calls in one assistant turn: one blocked, one allowed.
        mock_provider.enqueue(
            ProviderResponse(
                content="calling tools",
                tool_calls=[
                    ToolCall(
                        tool_name="echo",
                        tool_call_id="tc_blocked",
                        arguments={"message": "blocked"},
                    ),
                    ToolCall(
                        tool_name="echo",
                        tool_call_id="tc_ok",
                        arguments={"message": "allowed"},
                    ),
                ],
                stop_reason="tool_use",
                meta=ProviderMeta(
                    provider="mock", model="mock-1", usage={"input_tokens": 5, "output_tokens": 5}
                ),
            )
        )
        # We synthetically inject the BlockResult via the manager below, but
        # the blocker matches by name — mark the first call as a separate
        # tool name so it can be blocked while the second runs. Easier: use a
        # second tool. Use ``failing`` as the blocked name.
        mock_provider.enqueue_text("done")

        session = Session()
        session.add_user_message("do work")
        executor = ToolExecutor(tool_registry, ToolConfig(), SafetyConfig())

        # Tweak the blocker to block tc_blocked by tool_call_id, since both
        # share the same tool name in this test. Build a custom blocker.
        from agent.extensions.api import BlockResult, ExtensionAPI
        from agent.extensions.loader import ExtensionInfo
        from agent.extensions.manager import ExtensionManager

        def blocker(event, ctx):
            if getattr(event, "tool_call_id", "") == "tc_blocked":
                return BlockResult(reason="nope")
            return None

        mgr = ExtensionManager()
        api = ExtensionAPI(name="blocker")
        api._event_handlers["tool_call"] = [blocker]
        mgr._extensions = [ExtensionInfo(name="blocker", source="user", path=None, api=api)]

        result = await run_loop(
            session,
            mock_provider,
            executor,
            default_config,
            extension_manager=mgr,
        )

        # Sanity: the assistant message exists exactly once for the tool-call turn.
        assistant_msgs = [e for e in result.events if isinstance(e, AssistantMessage)]
        assert assistant_msgs, "expected at least one AssistantMessage"

        # Inspect the event ordering: both ToolCalls must precede the
        # AssistantMessage, and both ToolResults (one blocked + one real)
        # must follow it.
        first_assistant_idx = next(
            i for i, e in enumerate(result.events) if isinstance(e, AssistantMessage)
        )
        tc_indices = [i for i, e in enumerate(result.events) if isinstance(e, ToolCall)]
        tr_indices = [i for i, e in enumerate(result.events) if isinstance(e, ToolResult)]
        assert all(i < first_assistant_idx for i in tc_indices[:2]), (
            "both ToolCalls (blocked + allowed) must appear BEFORE the AssistantMessage"
        )
        assert all(i > first_assistant_idx for i in tr_indices[:2]), (
            "both ToolResults (blocked + executed) must appear AFTER the AssistantMessage"
        )

        # Now build the provider message list and verify every tool_result
        # block is paired with a preceding tool_use of the same id.
        messages = events_to_messages(result.events)
        seen_tool_use_ids: set[str] = set()
        for msg in messages:
            content = msg.get("content", "")
            if isinstance(content, list):
                for block in content:
                    btype = block.get("type") if isinstance(block, dict) else None
                    if btype == "tool_use":
                        seen_tool_use_ids.add(block["id"])
                    elif btype == "tool_result":
                        assert block["tool_use_id"] in seen_tool_use_ids, (
                            f"tool_result {block['tool_use_id']!r} appeared before its tool_use; "
                            f"seen so far: {seen_tool_use_ids}"
                        )

        # Both tool_call_ids must show up as tool_use AND tool_result.
        assert "tc_blocked" in seen_tool_use_ids
        assert "tc_ok" in seen_tool_use_ids

        # The blocked tool was never actually executed — only the allowed one
        # should produce an "echo: allowed" output in the event log.
        results = [e for e in result.events if isinstance(e, ToolResult)]
        blocked = [r for r in results if r.tool_call_id == "tc_blocked"]
        executed = [r for r in results if r.tool_call_id == "tc_ok"]
        assert len(blocked) == 1
        assert blocked[0].is_error is True
        assert "Blocked by extension" in blocked[0].output
        assert len(executed) == 1
        assert executed[0].output == "echo: allowed"

    @pytest.mark.asyncio
    async def test_full_block_still_emits_tool_use_then_tool_result(
        self, mock_provider, tool_registry, default_config
    ):
        """When all tool calls are blocked, the assistant turn still must
        contain the tool_use block followed by its tool_result."""
        from agent.core.session import events_to_messages

        mock_provider.enqueue(
            ProviderResponse(
                content="",
                tool_calls=[
                    ToolCall(
                        tool_name="echo",
                        tool_call_id="tc_a",
                        arguments={"message": "x"},
                    ),
                ],
                stop_reason="tool_use",
                meta=ProviderMeta(
                    provider="mock", model="mock-1", usage={"input_tokens": 5, "output_tokens": 5}
                ),
            )
        )
        mock_provider.enqueue_text("giving up")

        session = Session()
        session.add_user_message("go")
        executor = ToolExecutor(tool_registry, ToolConfig(), SafetyConfig())
        mgr = self._build_blocking_manager("echo")

        result = await run_loop(
            session, mock_provider, executor, default_config, extension_manager=mgr
        )

        # The assistant message for the blocked turn must exist with the
        # tool_use block paired to a following tool_result.
        messages = events_to_messages(result.events)
        # Find the tool_use → tool_result pair for tc_a.
        seen_use = False
        for msg in messages:
            content = msg.get("content", "")
            if isinstance(content, list):
                for block in content:
                    btype = block.get("type") if isinstance(block, dict) else None
                    if btype == "tool_use" and block.get("id") == "tc_a":
                        seen_use = True
                    elif btype == "tool_result" and block.get("tool_use_id") == "tc_a":
                        assert seen_use, "tool_result for tc_a appeared before tool_use"

        # And the executor never actually ran the blocked tool: only one
        # ToolResult event, marked as error.
        results = [e for e in result.events if isinstance(e, ToolResult)]
        assert len(results) == 1
        assert results[0].is_error is True
        assert "Blocked by extension" in results[0].output


# ---------------------------------------------------------------------------
# Reasoning goes back with the history when the provider asks for it
# ---------------------------------------------------------------------------


class _ReasoningEchoProvider(MockProvider):
    """MockProvider that declares ``sends_reasoning``."""

    @property
    def sends_reasoning(self) -> bool:
        return True


def _tool_step_with_reasoning(reasoning: str) -> ProviderResponse:
    return ProviderResponse(
        content="",
        tool_calls=[ToolCall(tool_name="echo", tool_call_id="tc_r1", arguments={"message": "x"})],
        stop_reason="tool_use",
        reasoning=[ReasoningBlock(content=reasoning)],
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("sends", [True, False])
async def test_reasoning_sent_back_only_when_provider_asks(sends, tool_registry, default_config):
    provider = _ReasoningEchoProvider() if sends else MockProvider()
    provider.enqueue(_tool_step_with_reasoning("call echo first"))
    provider.enqueue_text("done")
    session = Session()
    session.add_user_message("go")

    executor = ToolExecutor(tool_registry, ToolConfig(), SafetyConfig())
    await run_loop(session, provider, executor, default_config)

    second_call = provider.call_history[1]["messages"]
    assistant = [m for m in second_call if m["role"] == "assistant"]
    assert len(assistant) == 1
    if sends:
        assert assistant[0]["reasoning_content"] == "call echo first"
    else:
        assert "reasoning_content" not in assistant[0]


class _TurnReasoningProvider(_ReasoningEchoProvider):
    """Declares ``reasoning_history = "turn"``."""

    @property
    def reasoning_history(self) -> str:
        return "turn"


@pytest.mark.asyncio
async def test_turn_reasoning_history_drops_earlier_turns(tool_registry, default_config):
    provider = _TurnReasoningProvider()
    provider.enqueue(_tool_step_with_reasoning("first turn plan"))
    provider.enqueue_text("done")
    provider.enqueue(_tool_step_with_reasoning("second turn plan"))
    provider.enqueue_text("done again")
    executor = ToolExecutor(tool_registry, ToolConfig(), SafetyConfig())

    session = Session()
    session.add_user_message("go")
    await run_loop(session, provider, executor, default_config)
    session.add_user_message("again")
    await run_loop(session, provider, executor, default_config)

    # Fourth request: second turn, after its tool step.
    last_call = provider.call_history[3]["messages"]
    reasoning = [m.get("reasoning_content") for m in last_call if m["role"] == "assistant"]
    assert reasoning == [None, None, "second turn plan"]
