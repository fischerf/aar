"""``compaction.summarize_in_conversation``: the summary request extends the loop's requests."""

from __future__ import annotations

import pytest

from agent.core.agent import Agent
from agent.core.compaction.compaction import (
    compact_session,
    estimate_overhead_tokens,
    estimate_session_context,
)
from agent.core.config import AgentConfig, CompactionConfig, ProviderConfig, ToolConfig
from agent.core.events import CompactionEvent, ProviderMeta, ReasoningBlock, ToolCall
from agent.core.session import Session
from agent.providers.base import ProviderResponse
from agent.providers.errors import ContextOverflow
from tests.conftest import MockProvider

TOOLS = [{"name": "read_file", "description": "d", "input_schema": {"type": "object"}}]
SUMMARY = "## Goal\nKeep going"


class ReasoningProvider(MockProvider):
    """Gets the reasoning back with the history, like a local Qwen server."""

    sends_reasoning = True


def _session(turns: int = 4) -> Session:
    session = Session()
    for i in range(turns):
        session.add_user_message(f"msg{i} " + "x" * 1000)
        session.append(ReasoningBlock(content=f"thought{i}"))
        call = f"tc_{i}"
        session.add_tool_call(tool_name="read_file", tool_call_id=call, arguments={"path": "a"})
        session.add_assistant_message("", stop_reason="tool_use")
        session.add_tool_result(tool_call_id=call, tool_name="read_file", output="o" * 3000)
        session.add_assistant_message(f"reply{i}")
    return session


def _config(**kwargs) -> CompactionConfig:
    kwargs = {"reserve_tokens": 2000, "keep_recent_tokens": 500, **kwargs}
    return CompactionConfig(enabled=True, summarize_in_conversation=True, **kwargs)


async def _compact(session, provider, config=None, window=0, **kwargs):
    kwargs = {"force": True, "system_prompt": "SYS", "tool_schemas": TOOLS, **kwargs}
    return await compact_session(
        session, provider, window, config or _config(), include_reasoning=True, **kwargs
    )


def _is_separate(call: dict) -> bool:
    return len(call["messages"]) == 1 and "<conversation>" in call["messages"][0]["content"]


class TestRequest:
    @pytest.mark.asyncio
    async def test_extends_the_conversation_unchanged(self):
        session, provider = _session(), MockProvider()
        sent = session.to_messages(include_reasoning=True)
        provider.enqueue_text(SUMMARY)

        result = await _compact(session, provider, instructions="keep the API decisions")

        assert result is not None and result.summary.startswith(SUMMARY)
        (call,) = provider.call_history
        assert call["messages"][:-1] == sent
        assert (call["system"], call["tools"]) == ("SYS", TOOLS)
        prompt = call["messages"][-1]["content"]
        assert "## Next Steps" in prompt and "keep the API decisions" in prompt
        assert "even earlier part" not in prompt
        # The recent messages are still kept word for word.
        assert session.to_messages()[-1]["content"] == "reply3"

    @pytest.mark.asyncio
    async def test_mentions_the_previous_summary(self):
        session, provider = _session(), MockProvider()
        provider.enqueue_text(SUMMARY)
        await _compact(session, provider)
        session.add_user_message("next")
        session.add_assistant_message("ok")
        provider.enqueue_text("## Goal\nSecond")

        await _compact(session, provider)

        messages = provider.call_history[1]["messages"]
        assert "Keep going" in messages[0]["content"]
        assert "even earlier part" in messages[-1]["content"]

    @pytest.mark.asyncio
    async def test_old_tool_results_are_shortened_as_in_the_loop(self):
        session, provider = _session(turns=6), MockProvider()
        provider.enqueue_text(SUMMARY)
        config = _config(truncate_old_results=True, truncate_keep_recent=1, truncate_max_chars=50)

        await _compact(session, provider, config)

        results = [
            m["content"][0]["content"]
            for m in provider.call_history[0]["messages"]
            if isinstance(m["content"], list) and m["content"][0]["type"] == "tool_result"
        ]
        assert "[truncated: 3000 chars" in results[0]
        assert results[-1] == "o" * 3000


class TestSeparateRequest:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "kwargs",
        [
            {"config": CompactionConfig(enabled=True, keep_recent_tokens=500)},
            {"system_prompt": None},
            {"force": False, "overflow": True},
            {"window": 6000, "config": _config(reserve_tokens=3000)},
        ],
        ids=["off", "no-system-prompt", "overflow", "no-room"],
    )
    async def test_used_directly(self, kwargs):
        session, provider = _session(), MockProvider()
        session.append(ProviderMeta(provider="mock", model="m", usage={"input_tokens": 5000}))
        provider.enqueue_text(SUMMARY)

        assert await _compact(session, provider, **kwargs) is not None

        assert [_is_separate(c) for c in provider.call_history] == [True]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "bad",
        [
            ProviderResponse(content="text", tool_calls=[ToolCall(tool_name="read_file")]),
            ProviderResponse(content="  "),
            ProviderResponse(content="## Go", stop_reason="max_tokens"),
        ],
        ids=["tool-call", "empty", "cut-off"],
    )
    async def test_fallback_for_an_unusable_answer(self, bad):
        session, provider = _session(), MockProvider()
        provider.enqueue(bad)
        provider.enqueue_text(SUMMARY)
        events: list[CompactionEvent] = []

        result = await _compact(session, provider, emit=events.append)

        assert result is not None and result.summary.startswith(SUMMARY)
        assert [_is_separate(c) for c in provider.call_history] == [False, True]
        assert [e.status for e in events] == ["in_progress", "completed"]

    @pytest.mark.asyncio
    async def test_fallback_when_the_prompt_does_not_fit(self):
        class Overflowing(MockProvider):
            async def complete(self, messages, tools=None, system=""):
                if len(messages) > 1:
                    raise ContextOverflow("prompt is too long")
                return await super().complete(messages, tools, system)

        provider = Overflowing()
        provider.enqueue_text(SUMMARY)
        assert await _compact(_session(), provider) is not None

    @pytest.mark.asyncio
    async def test_other_errors_are_raised_without_a_second_request(self):
        class Broken(MockProvider):
            calls = 0

            async def complete(self, messages, tools=None, system=""):
                self.calls += 1
                raise RuntimeError("model gone")

        provider = Broken()
        with pytest.raises(RuntimeError, match="model gone"):
            await _compact(_session(), provider)
        assert provider.calls == 1


class TestCallers:
    def _agent(self, provider: MockProvider, **kwargs) -> Agent:
        config = AgentConfig(
            provider=provider.config,
            context_strategy="summarize",
            compaction=_config(**kwargs),
            tools=ToolConfig(enabled_builtins=["read_file"]),
        )
        return Agent(config=config, provider=provider)

    @pytest.mark.asyncio
    async def test_loop_and_summary_send_the_same_prefix(self):
        """Compared with a run that has no compaction: same system, tools and history."""
        calls = []
        for window in (0, 20_000):
            cfg = ProviderConfig(name="mock", model="mock-1", context_window=window)
            provider = ReasoningProvider(cfg)
            if window:
                provider.enqueue_text(SUMMARY)
            provider.enqueue_text("answer")
            session = _session()
            session.metadata["context_scale"] = 1.0
            await self._agent(provider, reserve_tokens=17_000).run("go on", session)
            calls.append(provider.call_history)
        plain, (summary, _answer) = calls[0][0], calls[1]
        assert summary["messages"][:-1] == plain["messages"]
        assert any("reasoning_content" in m for m in plain["messages"])
        assert summary["system"] == plain["system"] and summary["tools"] == plain["tools"]
        assert summary["tools"]

    @pytest.mark.asyncio
    async def test_compact_command_sends_the_loop_request(self):
        provider = ReasoningProvider()
        provider.enqueue_text(SUMMARY)
        agent, session = self._agent(provider), _session()
        sent = session.to_messages(include_reasoning=True)

        assert await agent.compact(session) is not None

        (call,) = provider.call_history
        assert call["messages"][:-1] == sent
        assert call["system"] == agent.config.system_prompt
        assert call["tools"] == agent.registry.to_provider_schemas()

    @pytest.mark.asyncio
    async def test_compact_command_counts_system_prompt_and_tools(self):
        """Without a provider count the estimate covers the whole request."""
        provider = ReasoningProvider()
        provider.enqueue_text(SUMMARY)
        agent, session = self._agent(provider), _session()
        messages_only = estimate_session_context(session, include_reasoning=True)
        overhead = estimate_overhead_tokens(
            agent.config.system_prompt, agent.registry.to_provider_schemas()
        )
        assert overhead > 0

        result = await agent.compact(session)

        assert result is not None and result.tokens_before == messages_only + overhead
