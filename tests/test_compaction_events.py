"""Compaction lifecycle: CompactionEvent, manual /compact (force), Agent.compact."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest

from agent.core.agent import Agent
from agent.core.compaction.compaction import compact_session
from agent.core.config import AgentConfig, CompactionConfig, ProviderConfig, ToolConfig
from agent.core.events import CompactionEvent, UserMessage, deserialize_event
from agent.core.session import Session
from tests.conftest import MockProvider


def _long_session(turns: int = 10, size: int = 1000) -> Session:
    session = Session()
    for i in range(turns):
        session.add_user_message(f"msg{i} " + "x" * size)
        session.add_assistant_message(f"reply{i} " + "y" * size)
    return session


def _summarizer(text: str = "## Goal\nKeep going") -> AsyncMock:
    provider = AsyncMock()
    provider.complete = AsyncMock(return_value=MagicMock(content=text))
    return provider


class TestCompactionEvents:
    @pytest.mark.asyncio
    async def test_in_progress_then_completed_with_one_id(self):
        session = _long_session()
        events: list[CompactionEvent] = []
        config = CompactionConfig(enabled=True, reserve_tokens=200, keep_recent_tokens=500)

        result = await compact_session(
            session, _summarizer(), context_window=2000, config=config, emit=events.append
        )

        assert [e.status for e in events] == ["in_progress", "completed"]
        assert events[0].compaction_id == events[1].compaction_id == result.compaction_id
        done = events[1]
        assert done.trigger == "auto"
        assert done.events_removed == result.events_removed > 0
        assert done.context_window == 2000
        assert 0 < done.tokens_after < done.tokens_before
        assert "Keep going" in done.summary
        # The summary message that replaced the old events carries the same id.
        assert isinstance(session.events[0], UserMessage)
        assert session.events[0].data["compaction_id"] == result.compaction_id

    @pytest.mark.asyncio
    async def test_failure_emits_failed_and_raises(self):
        session = _long_session()
        provider = AsyncMock()
        provider.complete = AsyncMock(side_effect=RuntimeError("model gone"))
        events: list[CompactionEvent] = []
        before = list(session.events)

        with pytest.raises(RuntimeError):
            await compact_session(
                session,
                provider,
                context_window=2000,
                config=CompactionConfig(reserve_tokens=200, keep_recent_tokens=500),
                emit=events.append,
            )

        assert [e.status for e in events] == ["in_progress", "failed"]
        assert events[1].error == "model gone"
        assert session.events == before

    @pytest.mark.asyncio
    async def test_empty_summary_counts_as_failure(self):
        events: list[CompactionEvent] = []
        with pytest.raises(RuntimeError, match="empty summary"):
            await compact_session(
                _long_session(),
                _summarizer("   "),
                context_window=2000,
                config=CompactionConfig(reserve_tokens=200, keep_recent_tokens=500),
                emit=events.append,
            )
        assert events[-1].status == "failed"

    @pytest.mark.asyncio
    async def test_cancel_emits_cancelled(self):
        provider = AsyncMock()
        provider.complete = AsyncMock(side_effect=asyncio.CancelledError())
        events: list[CompactionEvent] = []
        with pytest.raises(asyncio.CancelledError):
            await compact_session(
                _long_session(),
                provider,
                context_window=2000,
                config=CompactionConfig(reserve_tokens=200, keep_recent_tokens=500),
                emit=events.append,
            )
        assert [e.status for e in events] == ["in_progress", "cancelled"]

    def test_event_round_trips(self):
        event = CompactionEvent(compaction_id="c1", status="completed", summary="s")
        again = deserialize_event(event.model_dump())
        assert isinstance(again, CompactionEvent)
        assert again.compaction_id == "c1"


class TestForcedCompaction:
    @pytest.mark.asyncio
    async def test_force_ignores_threshold_and_keeps_latest_turn(self):
        session = _long_session(turns=3, size=100)
        events: list[CompactionEvent] = []

        result = await compact_session(
            session,
            _summarizer(),
            context_window=0,
            config=CompactionConfig(keep_recent_tokens=20_000),
            force=True,
            emit=events.append,
        )

        assert result is not None
        assert events[-1].trigger == "manual"
        messages = session.to_messages()
        assert "Keep going" in messages[0]["content"]
        assert messages[1]["content"].startswith("msg2")

    @pytest.mark.asyncio
    async def test_force_with_a_single_turn_does_nothing(self):
        session = _long_session(turns=1, size=100)
        provider = _summarizer()
        events: list[CompactionEvent] = []

        result = await compact_session(
            session, provider, 0, CompactionConfig(), force=True, emit=events.append
        )

        assert result is None
        assert events == []
        provider.complete.assert_not_called()

    @pytest.mark.asyncio
    async def test_instructions_reach_the_summary_prompt(self):
        provider = _summarizer()
        await compact_session(
            _long_session(turns=3, size=100),
            provider,
            0,
            CompactionConfig(),
            force=True,
            instructions="keep the API decisions",
        )
        prompt = provider.complete.await_args.kwargs["messages"][0]["content"]
        assert "keep the API decisions" in prompt

    @pytest.mark.asyncio
    async def test_second_compaction_does_not_resend_old_summary(self):
        session = _long_session(turns=3, size=100)
        await compact_session(
            session, _summarizer("FIRST SUMMARY"), 0, CompactionConfig(), force=True
        )
        session.add_user_message("next")
        session.add_assistant_message("ok")
        provider = _summarizer("SECOND")

        await compact_session(session, provider, 0, CompactionConfig(), force=True)

        prompt = provider.complete.await_args.kwargs["messages"][0]["content"]
        assert prompt.count("FIRST SUMMARY") == 1  # only inside <previous-summary>
        assert "<previous-summary>" in prompt


class TestAgentCompact:
    @pytest.mark.asyncio
    async def test_agent_compact_emits_and_records(self):
        provider = MockProvider()
        provider.enqueue_text("## Goal\nSummary")
        agent = Agent(config=AgentConfig(tools=ToolConfig(enabled_builtins=[])), provider=provider)
        seen: list = []
        agent.on_event(seen.append)
        session = _long_session(turns=3, size=100)

        result = await agent.compact(session, "focus on tests")

        assert result is not None
        statuses = [e.status for e in seen if isinstance(e, CompactionEvent)]
        assert statuses == ["in_progress", "completed"]
        assert [e.status for e in session.events if isinstance(e, CompactionEvent)] == statuses
        assert "focus on tests" in provider.call_history[0]["messages"][0]["content"]

    @pytest.mark.asyncio
    async def test_loop_compacts_automatically(self):
        provider = MockProvider(ProviderConfig(name="mock", model="mock-1", context_window=2000))
        provider.enqueue_text("## Goal\nAuto summary")  # the summary call
        provider.enqueue_text("answer")  # the turn itself
        config = AgentConfig(
            provider=ProviderConfig(name="mock", model="mock-1", context_window=2000),
            context_strategy="summarize",
            compaction=CompactionConfig(enabled=True, reserve_tokens=200, keep_recent_tokens=500),
            tools=ToolConfig(enabled_builtins=[]),
        )
        agent = Agent(config=config, provider=provider)
        seen: list = []
        agent.on_event(seen.append)

        session = await agent.run("go on", _long_session())

        done = [e for e in seen if isinstance(e, CompactionEvent) and e.status == "completed"]
        assert len(done) == 1 and done[0].trigger == "auto"
        assert session.events[0].data.get("compaction_id") == done[0].compaction_id


class TestCompactCommand:
    def _agent(self, provider: MockProvider) -> Agent:
        return Agent(config=AgentConfig(tools=ToolConfig(enabled_builtins=[])), provider=provider)

    @pytest.mark.asyncio
    async def test_no_session_yet(self):
        from agent.core.compaction.command import compact_command

        result = await compact_command(self._agent(MockProvider()), None)
        assert not result.changed and not result.error
        assert "not started" in result.text

    @pytest.mark.asyncio
    async def test_compacts(self):
        from agent.core.compaction.command import compact_command

        provider = MockProvider()
        provider.enqueue_text("## Goal\nSummary")
        result = await compact_command(self._agent(provider), _long_session(turns=3), " focus ")
        assert result.changed
        assert result.text.startswith("Context compacted: summarized")

    @pytest.mark.asyncio
    async def test_failure_is_an_error_result(self):
        from agent.core.compaction.command import compact_command

        provider = MockProvider()
        provider.complete = AsyncMock(side_effect=RuntimeError("down"))
        result = await compact_command(self._agent(provider), _long_session(turns=3))
        assert result.error and "down" in result.text
