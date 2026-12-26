"""Events removed by a compaction stay on disk in ``<id>.archive.jsonl``."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

from agent.core.compaction import compact_session
from agent.core.config import CompactionConfig
from agent.core.events import ProviderMeta
from agent.core.session import Session
from agent.memory.session_store import SessionStore

ROOT = Path(__file__).resolve().parent.parent


def _session(turns: int, prefix: str = "msg") -> Session:
    session = Session()
    _add_turns(session, turns, prefix)
    return session


def _add_turns(session: Session, turns: int, prefix: str) -> None:
    for i in range(turns):
        session.add_user_message(f"{prefix} {i}")
        session.append(ProviderMeta(provider="mock", usage={"input_tokens": 10}))
        session.add_assistant_message(f"answer {prefix} {i}")


def _lines(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def _user_texts(events: list[dict]) -> list[str]:
    return [e["content"] for e in events if e.get("type") == "user_message"]


@pytest.fixture
def analyze():
    spec = importlib.util.spec_from_file_location(
        "analyze_tokens", ROOT / "scripts" / "analyze_tokens.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_no_archive_without_compaction(tmp_path):
    store = SessionStore(tmp_path)
    session = _session(2)
    store.save(session)
    assert not store.archive_path(session.session_id).exists()


def test_two_compactions_give_the_full_log(tmp_path, analyze):
    store = SessionStore(tmp_path)
    session = _session(3, "a")
    session.apply_compaction(6, "summary one", compaction_id="c1")
    path = store.save(session)
    assert session.removed_events == []
    assert store.load(session.session_id).events[0].content == "summary one"

    _add_turns(session, 2, "b")
    session.apply_compaction(7, "summary two", compaction_id="c2")
    store.save(session)
    store.save(session)  # nothing is archived twice

    archive = _lines(store.archive_path(session.session_id))
    assert [line for line in archive if line.get("_meta")] == archive[:1]
    assert _user_texts(archive) == ["a 0", "a 1", "summary one", "a 2", "b 0"]
    assert _user_texts(_lines(path)) == ["summary two", "b 1"]

    _, events = analyze.load_session(path)
    assert _user_texts(events) == ["a 0", "a 1", "a 2", "b 0", "b 1"]
    assert sum(e["type"] == "provider_meta" for e in events) == 5


async def test_compact_session_archives(tmp_path, mock_provider):
    mock_provider.enqueue_text("the summary")
    session = _session(3)
    before = list(session.events)
    result = await compact_session(session, mock_provider, 0, CompactionConfig(), force=True)
    assert result is not None
    assert session.removed_events == before[: result.events_removed]


def test_store_compact_archives(tmp_path):
    store = SessionStore(tmp_path)
    session = _session(4)
    store.save(session)
    store.compact(session.session_id, max_events=3)
    archive = _lines(store.archive_path(session.session_id))
    assert _user_texts(archive) == ["msg 0", "msg 1", "msg 2"]


def test_archive_is_not_a_session_and_is_deleted_with_it(tmp_path, analyze):
    store = SessionStore(tmp_path)
    session = _session(3)
    session.apply_compaction(6, "summary", compaction_id="c1")
    path = store.save(session)
    assert store.list_sessions() == [session.session_id]
    assert analyze.session_files(tmp_path.glob("*.jsonl")) == [path]
    assert store.delete(session.session_id)
    assert list(tmp_path.iterdir()) == []


def test_failed_archive_does_not_block_the_save(tmp_path):
    store = SessionStore(tmp_path)
    session = _session(3)
    session.apply_compaction(6, "summary", compaction_id="c1")
    archive = store.archive_path(session.session_id)
    archive.mkdir()  # opening it as a file fails
    assert store.save(session).exists()
    assert len(session.removed_events) == 6  # kept for the next save

    archive.rmdir()
    store.save(session)
    assert _user_texts(_lines(archive)) == ["msg 0", "msg 1"]
