"""ACP context compaction: /compact, compaction_update / notice / text, replay."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

pytest.importorskip("acp", reason="agent-client-protocol not installed")

from agent.core.config import (  # noqa: E402
    AgentConfig,
    CompactionConfig,
    ProviderConfig,
    SafetyConfig,
    ToolConfig,
)
from agent.core.events import CompactionEvent  # noqa: E402
from agent.core.session import Session  # noqa: E402
from agent.memory.session_store import SessionStore  # noqa: E402
from agent.transports.acp import AarAcpAgent  # noqa: E402
from agent.transports.acp.common import (  # noqa: E402
    _available_commands,
    client_session_capability,
    compaction_updates,
)
from tests.conftest import MockProvider  # noqa: E402

try:  # SDK >= 1.0
    from acp.schema import SessionUpdateCompactionUpdate, SessionUpdateNotice  # noqa: F401

    HAS_COMPACTION = True
except ImportError:
    HAS_COMPACTION = False

needs_sdk1 = pytest.mark.skipif(not HAS_COMPACTION, reason="needs agent-client-protocol >= 1.0")

COMPACTION_CLIENT = SimpleNamespace(session=SimpleNamespace(compaction={}, notices=None))
NOTICE_CLIENT = SimpleNamespace(session=SimpleNamespace(compaction=None, notices={}))


def _done(**kw) -> CompactionEvent:
    fields = dict(
        compaction_id="c1",
        status="completed",
        events_removed=30,
        messages_summarized=12,
        tokens_before=9000,
        tokens_after=1500,
        summary="## Goal\nship it",
    )
    fields.update(kw)
    return CompactionEvent(**fields)


def _kind(update) -> str:
    return update.model_dump(by_alias=True)["sessionUpdate"]


def _sdk_agent(tmp_path, provider: MockProvider, context_window: int | None = None) -> AarAcpAgent:
    config = AgentConfig(
        provider=ProviderConfig(name="mock", model="mock-1", context_window=context_window),
        session_dir=tmp_path,
        max_steps=5,
        safety=SafetyConfig(require_approval_for_writes=False, require_approval_for_execute=False),
        tools=ToolConfig(enabled_builtins=[]),
        compaction=CompactionConfig(keep_recent_tokens=20_000),
    )
    agent = AarAcpAgent(config=config, agent_name="test-agent")
    agent._PUSH_COMMANDS_DELAY = 0

    def make(session_id: str = "", approval_callback=None):
        from agent.core.agent import Agent

        return Agent(
            config=agent._config,
            provider=provider,
            approval_callback=approval_callback or agent._default_approval,
        )

    agent._make_aar_agent = make  # type: ignore[method-assign]
    agent._conn = AsyncMock()
    return agent


def _stored_session(tmp_path, turns: int = 3) -> Session:
    session = Session()
    for i in range(turns):
        session.add_user_message(f"msg{i} " + "x" * 200)
        session.add_assistant_message(f"reply{i} " + "y" * 200)
    SessionStore(tmp_path).save(session)
    return session


def _sent(agent: AarAcpAgent) -> list:
    return [c.kwargs["update"] for c in agent._conn.session_update.call_args_list]


class TestCapability:
    def test_object_dict_and_missing(self):
        assert client_session_capability(COMPACTION_CLIENT, "compaction")
        assert not client_session_capability(COMPACTION_CLIENT, "notices")
        assert client_session_capability(SimpleNamespace(session={"notices": {}}), "notices")
        assert not client_session_capability(None, "compaction")
        assert not client_session_capability(SimpleNamespace(), "compaction")

    def test_compact_is_advertised(self):
        names = [c.name for c in _available_commands()]
        assert "compact" in names


class TestCompactionUpdates:
    @needs_sdk1
    def test_compaction_client_gets_every_status(self):
        started = compaction_updates(
            _done(status="in_progress", summary=""), compaction=True, notices=True
        )
        finished = compaction_updates(_done(), compaction=True, notices=True)
        assert [_kind(u) for u in started + finished] == ["compaction_update"] * 2
        data = finished[0].model_dump(by_alias=True, exclude_none=True)
        assert data["compactionId"] == "c1"
        assert data["status"] == "completed"
        assert data["summary"][0]["text"] == "## Goal\nship it"
        assert "summary" not in started[0].model_dump(exclude_none=True)

    @needs_sdk1
    def test_failed_compaction_carries_error(self):
        (update,) = compaction_updates(
            _done(status="failed", error="model gone", summary=""), compaction=True, notices=False
        )
        assert update.error == "model gone"

    @needs_sdk1
    def test_notice_client_gets_one_notice_at_the_end(self):
        assert compaction_updates(_done(status="in_progress"), compaction=False, notices=True) == []
        (notice,) = compaction_updates(_done(), compaction=False, notices=True)
        assert _kind(notice) == "notice"
        assert notice.severity == "info"
        assert notice.title == "Context compacted"
        assert "12 earlier messages" in notice.description
        (warning,) = compaction_updates(
            _done(status="failed", error="boom"), compaction=False, notices=True
        )
        assert warning.severity == "warning"

    def test_other_clients_get_text(self):
        assert (
            compaction_updates(_done(status="in_progress"), compaction=False, notices=False) == []
        )
        (text,) = compaction_updates(_done(), compaction=False, notices=False)
        assert _kind(text) == "agent_message_chunk"
        assert "Context compacted" in text.content.text
        assert "9,000 → 1,500" in text.content.text


class TestCompactCommand:
    @pytest.mark.asyncio
    async def test_compact_summarizes_and_saves(self, tmp_path):
        provider = MockProvider()
        provider.enqueue_text("## Goal\nSummary from model")
        stored = _stored_session(tmp_path)
        agent = _sdk_agent(tmp_path, provider)
        await agent.load_session(session_id=stored.session_id)
        agent._conn.session_update.reset_mock()

        resp = await agent.prompt(
            prompt=[{"text": "/compact keep the decisions"}], session_id=stored.session_id
        )

        assert resp.stop_reason == "end_turn"
        assert "keep the decisions" in provider.call_history[0]["messages"][0]["content"]
        texts = [u.content.text for u in _sent(agent) if _kind(u) == "agent_message_chunk"]
        assert any("Context compacted" in t for t in texts)
        saved = SessionStore(tmp_path).load(stored.session_id)
        assert saved.events[0].data.get("compaction_id")
        assert "Summary from model" in saved.events[0].content
        # The command itself is not part of the conversation.
        assert not any("/compact" in getattr(e, "content", "") for e in saved.events)

    @pytest.mark.asyncio
    async def test_nothing_to_compact(self, tmp_path):
        stored = _stored_session(tmp_path, turns=1)
        provider = MockProvider()
        agent = _sdk_agent(tmp_path, provider)
        await agent.load_session(session_id=stored.session_id)

        resp = await agent.prompt(prompt=[{"text": "/compact"}], session_id=stored.session_id)

        assert resp.stop_reason == "end_turn"
        assert provider.call_history == []
        texts = [u.content.text for u in _sent(agent) if _kind(u) == "agent_message_chunk"]
        assert any("Nothing to compact" in t for t in texts)

    @pytest.mark.asyncio
    async def test_failure_is_reported_and_session_kept(self, tmp_path):
        stored = _stored_session(tmp_path)
        provider = MockProvider()
        provider.complete = AsyncMock(side_effect=RuntimeError("model gone"))
        agent = _sdk_agent(tmp_path, provider)
        await agent.load_session(session_id=stored.session_id)

        resp = await agent.prompt(prompt=[{"text": "/compact"}], session_id=stored.session_id)

        assert resp.stop_reason == "end_turn"
        texts = [u.content.text for u in _sent(agent) if _kind(u) == "agent_message_chunk"]
        assert any("Context compaction failed" in t and "model gone" in t for t in texts)
        saved = SessionStore(tmp_path).load(stored.session_id)
        assert not saved.events[0].data.get("compaction_id")

    @needs_sdk1
    @pytest.mark.asyncio
    async def test_compaction_client_gets_updates_and_usage(self, tmp_path):
        provider = MockProvider()
        provider.enqueue_text("## Goal\nSummary")
        stored = _stored_session(tmp_path)
        agent = _sdk_agent(tmp_path, provider, context_window=50_000)
        agent._client_capabilities = COMPACTION_CLIENT
        await agent.load_session(session_id=stored.session_id)
        agent._conn.session_update.reset_mock()

        await agent.prompt(prompt=[{"text": "/compact"}], session_id=stored.session_id)

        updates = _sent(agent)
        kinds = [_kind(u) for u in updates]
        assert kinds.count("compaction_update") == 2
        assert "agent_message_chunk" not in kinds
        statuses = [u.status for u in updates if _kind(u) == "compaction_update"]
        assert statuses == ["in_progress", "completed"]
        usage = [u for u in updates if _kind(u) == "usage_update"][-1]
        assert usage.size == 50_000 and 0 < usage.used < 50_000


class TestAutoCompaction:
    @pytest.mark.asyncio
    async def test_loop_compaction_reaches_the_client(self, tmp_path):
        provider = MockProvider()
        provider.enqueue_text("## Goal\nAuto summary")
        provider.enqueue_text("the answer")
        stored = _stored_session(tmp_path, turns=10)
        agent = _sdk_agent(tmp_path, provider, context_window=2000)
        agent._config = agent._config.model_copy(
            update={
                "context_strategy": "summarize",
                "compaction": CompactionConfig(
                    enabled=True, reserve_tokens=1500, keep_recent_tokens=300
                ),
            }
        )
        await agent.load_session(session_id=stored.session_id)
        agent._conn.session_update.reset_mock()

        resp = await agent.prompt(prompt=[{"text": "go on"}], session_id=stored.session_id)

        assert resp.stop_reason == "end_turn"
        texts = [u.content.text for u in _sent(agent) if _kind(u) == "agent_message_chunk"]
        assert any("Context compacted" in t for t in texts)
        assert any("the answer" in t for t in texts)


class TestReplay:
    async def _compacted(self, tmp_path) -> Session:
        from agent.core.compaction import compact_session

        session = _stored_session(tmp_path)
        provider = MockProvider()
        provider.enqueue_text("## Goal\nOld work")
        await compact_session(session, provider, 0, CompactionConfig(), force=True)
        SessionStore(tmp_path).save(session)
        return session

    @needs_sdk1
    @pytest.mark.asyncio
    async def test_summary_replays_as_compaction(self, tmp_path):
        session = await self._compacted(tmp_path)
        agent = _sdk_agent(tmp_path, MockProvider())
        agent._client_capabilities = COMPACTION_CLIENT

        await agent.load_session(session_id=session.session_id)

        updates = [u for u in _sent(agent) if _kind(u) != "available_commands_update"]
        assert _kind(updates[0]) == "compaction_update"
        assert updates[0].status == "completed"
        assert "Old work" in updates[0].summary[0].text
        assert _kind(updates[1]) == "user_message_chunk"
        assert updates[1].content.text.startswith("msg2")

    @pytest.mark.asyncio
    async def test_without_capability_summary_replays_as_text(self, tmp_path):
        session = await self._compacted(tmp_path)
        agent = _sdk_agent(tmp_path, MockProvider())

        await agent.load_session(session_id=session.session_id)

        updates = [u for u in _sent(agent) if _kind(u) != "available_commands_update"]
        assert _kind(updates[0]) == "user_message_chunk"
        assert "Old work" in updates[0].content.text
