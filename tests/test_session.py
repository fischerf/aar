"""Session tests — persistence, resumption, message conversion."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from agent.core.events import (
    AssistantMessage,
    ContentBlock,
    ErrorEvent,
    ImageURL,
    ImageURLBlock,
    ReasoningBlock,
    StopReason,
    StreamChunk,
    TextBlock,
    ToolCall,
    ToolResult,
    UserMessage,
)
from agent.core.session import Session
from agent.core.state import AgentState
from agent.memory.session_store import SessionStore

# ---------------------------------------------------------------------------
# Session basics
# ---------------------------------------------------------------------------


class TestSessionBasics:
    def test_new_session_has_id(self):
        s = Session()
        assert s.session_id
        assert s.run_id
        assert s.trace_id
        assert s.state == AgentState.IDLE
        assert s.step_count == 0
        assert s.events == []

    def test_session_ids_are_unique(self):
        s1, s2 = Session(), Session()
        assert s1.session_id != s2.session_id
        assert s1.trace_id != s2.trace_id

    def test_add_user_message(self):
        s = Session()
        msg = s.add_user_message("hello")
        assert len(s.events) == 1
        assert isinstance(msg, UserMessage)
        assert msg.content == "hello"

    def test_add_assistant_message(self):
        s = Session()
        msg = s.add_assistant_message("hi", stop_reason=StopReason.END_TURN)
        assert len(s.events) == 1
        assert isinstance(msg, AssistantMessage)
        assert msg.stop_reason == StopReason.END_TURN

    def test_add_tool_call_and_result(self):
        s = Session()
        tc = s.add_tool_call(tool_name="echo", tool_call_id="tc_1", arguments={"msg": "hi"})
        tr = s.add_tool_result(tool_call_id="tc_1", tool_name="echo", output="echo: hi")
        assert len(s.events) == 2
        assert isinstance(tc, ToolCall)
        assert isinstance(tr, ToolResult)

    def test_append_list(self):
        s = Session()
        msgs = [UserMessage(content="a"), UserMessage(content="b")]
        s.append(msgs)
        assert len(s.events) == 2

    def test_increment_step(self):
        s = Session()
        assert s.increment_step() == 1
        assert s.increment_step() == 2
        assert s.step_count == 2


# ---------------------------------------------------------------------------
# Message conversion (to_messages)
# ---------------------------------------------------------------------------


class TestToMessages:
    def test_simple_conversation(self):
        s = Session()
        s.add_user_message("Hello")
        s.add_assistant_message("Hi there")
        msgs = s.to_messages()
        assert len(msgs) == 2
        assert msgs[0] == {"role": "user", "content": "Hello"}
        assert msgs[1] == {"role": "assistant", "content": "Hi there"}

    def test_tool_call_message_structure(self):
        """Tool calls should be grouped with the assistant message.

        The loop emits events in this order:
        ToolCall → AssistantMessage(TOOL_USE) → ToolResult → AssistantMessage(final)
        In to_messages(), pending tool calls are merged into the AssistantMessage
        that immediately follows them.
        """
        s = Session()
        s.add_user_message("Read test.py")
        # The loop emits: tool calls FIRST, then assistant msg, then tool results
        s.add_tool_call(tool_name="read_file", tool_call_id="tc_1", arguments={"path": "test.py"})
        s.add_assistant_message("Let me read that", stop_reason=StopReason.TOOL_USE)
        s.add_tool_result(tool_call_id="tc_1", tool_name="read_file", output="print('hi')")
        s.add_assistant_message("The file contains a print statement")

        msgs = s.to_messages()
        assert len(msgs) == 4
        # msg[0]: user
        assert msgs[0]["role"] == "user"
        # msg[1]: assistant with tool_use block merged in
        assert msgs[1]["role"] == "assistant"
        assert isinstance(msgs[1]["content"], list)
        tool_use_blocks = [b for b in msgs[1]["content"] if b.get("type") == "tool_use"]
        assert len(tool_use_blocks) == 1
        assert tool_use_blocks[0]["name"] == "read_file"
        # msg[2]: tool result as user message
        assert msgs[2]["role"] == "user"
        assert msgs[2]["content"][0]["type"] == "tool_result"
        # msg[3]: final assistant answer
        assert msgs[3]["role"] == "assistant"
        assert msgs[3]["content"] == "The file contains a print statement"

    def test_tool_call_provider_data_is_preserved(self):
        s = Session()
        s.add_user_message("Call a tool")
        s.append(
            ToolCall(
                tool_name="echo",
                tool_call_id="tc_1",
                arguments={"message": "hi"},
                data={"provider_field": "value"},
            )
        )
        s.add_assistant_message("", stop_reason=StopReason.TOOL_USE)

        block = s.to_messages()[1]["content"][0]
        assert block["data"] == {"provider_field": "value"}

    def test_multiple_tool_calls_grouped(self):
        """Multiple tool calls should all appear in the assistant message."""
        s = Session()
        s.add_user_message("Do two things")
        s.append(ToolCall(tool_name="echo", tool_call_id="tc_1", arguments={"message": "a"}))
        s.append(ToolCall(tool_name="echo", tool_call_id="tc_2", arguments={"message": "b"}))
        s.append(ToolResult(tool_call_id="tc_1", tool_name="echo", output="echo: a"))
        s.append(ToolResult(tool_call_id="tc_2", tool_name="echo", output="echo: b"))

        msgs = s.to_messages()
        # user, assistant (with 2 tool_use blocks), user (with 2 tool_result blocks)
        assert msgs[0]["role"] == "user"
        assert msgs[1]["role"] == "assistant"
        assert len(msgs[1]["content"]) == 2  # two tool_use blocks
        assert msgs[2]["role"] == "user"
        assert len(msgs[2]["content"]) == 2  # two tool_result blocks

    def test_empty_session_returns_empty(self):
        s = Session()
        assert s.to_messages() == []


class TestReasoningInHistory:
    """include_reasoning attaches each response's reasoning to its assistant message."""

    def _session(self) -> Session:
        # Loop order per step: ReasoningBlock → ToolCall → AssistantMessage → ToolResult
        s = Session()
        s.add_user_message("Read test.py")
        s.append(ReasoningBlock(content="I should read the file."))
        s.add_tool_call(tool_name="read_file", tool_call_id="tc_1", arguments={"path": "test.py"})
        s.add_assistant_message("", stop_reason=StopReason.TOOL_USE)
        s.add_tool_result(tool_call_id="tc_1", tool_name="read_file", output="print('hi')")
        s.append(ReasoningBlock(content="It prints hi."))
        s.add_assistant_message("It prints hi.")
        return s

    def test_default_excludes_reasoning(self):
        msgs = self._session().to_messages()
        assert all("reasoning_content" not in m for m in msgs)

    def test_reasoning_attached_to_its_assistant_message(self):
        msgs = self._session().to_messages(include_reasoning=True)
        assert [m["role"] for m in msgs] == ["user", "assistant", "user", "assistant"]
        assert msgs[1]["reasoning_content"] == "I should read the file."
        assert msgs[1]["content"][0]["type"] == "tool_use"
        assert msgs[3]["reasoning_content"] == "It prints hi."
        assert "reasoning_content" not in msgs[0] and "reasoning_content" not in msgs[2]

    def test_response_without_reasoning_gets_none(self):
        s = Session()
        s.add_user_message("hi")
        s.append(ReasoningBlock(content="greeting"))
        s.add_assistant_message("hello")
        s.add_user_message("again")
        s.add_assistant_message("hello again")
        msgs = s.to_messages(include_reasoning=True)
        assert msgs[1]["reasoning_content"] == "greeting"
        assert "reasoning_content" not in msgs[3]

    def _two_turns(self) -> Session:
        s = self._session()  # turn 1: reasoning on both responses
        s.add_user_message("Now edit it")
        s.append(ReasoningBlock(content="Edit the print."))
        s.add_tool_call(tool_name="edit_file", tool_call_id="tc_2", arguments={"path": "test.py"})
        s.add_assistant_message("", stop_reason=StopReason.TOOL_USE)
        s.add_tool_result(tool_call_id="tc_2", tool_name="edit_file", output="Edited")
        return s

    def test_all_keeps_reasoning_of_earlier_turns(self):
        for value in (True, "all"):
            msgs = self._two_turns().to_messages(include_reasoning=value)
            reasoning = [m.get("reasoning_content") for m in msgs if m["role"] == "assistant"]
            assert reasoning == ["I should read the file.", "It prints hi.", "Edit the print."]

    def test_turn_keeps_only_reasoning_after_last_user_message(self):
        msgs = self._two_turns().to_messages(include_reasoning="turn")
        reasoning = [m.get("reasoning_content") for m in msgs if m["role"] == "assistant"]
        assert reasoning == [None, None, "Edit the print."]

    def test_turn_boundary_includes_internal_user_messages(self):
        # An internal nudge is a user message for the chat template too.
        s = self._two_turns()
        s.add_user_message("You stopped in the middle of your task.")
        s.append(ReasoningBlock(content="Continue."))
        s.add_assistant_message("ok")
        msgs = s.to_messages(include_reasoning="turn")
        reasoning = [m.get("reasoning_content") for m in msgs if m["role"] == "assistant"]
        assert reasoning == [None, None, None, "Continue."]

    def test_turn_without_user_message_keeps_everything(self):
        s = Session()
        s.append(ReasoningBlock(content="plan"))
        s.add_assistant_message("hello")
        assert s.to_messages(include_reasoning="turn")[0]["reasoning_content"] == "plan"


# ---------------------------------------------------------------------------
# Multimodal messages (text + images)
# ---------------------------------------------------------------------------


class TestMultimodalMessages:
    def test_add_user_message_plain_string_unchanged(self):
        s = Session()
        msg = s.add_user_message("hello")
        assert msg.content == "hello"
        assert not msg.is_multimodal
        assert msg.parts == []

    def test_add_user_message_content_blocks(self):
        parts: list[ContentBlock] = [
            TextBlock(text="what is in this image?"),
            ImageURLBlock(image_url=ImageURL(url="https://example.com/img.png")),
        ]
        s = Session()
        msg = s.add_user_message(parts)
        assert msg.is_multimodal
        assert msg.content == "what is in this image?"  # text summary
        assert len(msg.parts) == 2

    def test_add_user_message_image_only(self):
        parts: list[ContentBlock] = [
            ImageURLBlock(image_url=ImageURL(url="https://example.com/img.png")),
        ]
        s = Session()
        msg = s.add_user_message(parts)
        assert msg.is_multimodal
        assert msg.content == ""  # no text blocks → empty summary

    def test_add_user_message_multiple_text_blocks_summary(self):
        parts: list[ContentBlock] = [
            TextBlock(text="first"),
            TextBlock(text="second"),
            ImageURLBlock(image_url=ImageURL(url="https://example.com/img.png")),
        ]
        s = Session()
        msg = s.add_user_message(parts)
        assert msg.content == "first second"

    def test_to_messages_multimodal_emits_content_list(self):
        parts: list[ContentBlock] = [
            TextBlock(text="describe this"),
            ImageURLBlock(image_url=ImageURL(url="https://example.com/img.png")),
        ]
        s = Session()
        s.add_user_message(parts)
        msgs = s.to_messages()

        assert len(msgs) == 1
        msg = msgs[0]
        assert msg["role"] == "user"
        assert isinstance(msg["content"], list)
        assert msg["content"][0] == {"type": "text", "text": "describe this"}
        assert msg["content"][1] == {
            "type": "image_url",
            "image_url": {"url": "https://example.com/img.png"},
        }

    def test_to_messages_text_only_emits_string(self):
        s = Session()
        s.add_user_message("plain text")
        msgs = s.to_messages()
        assert msgs[0]["content"] == "plain text"

    def test_to_messages_multimodal_then_text_turn(self):
        """Multimodal first turn, plain text second turn."""
        parts: list[ContentBlock] = [
            TextBlock(text="what is this?"),
            ImageURLBlock(image_url=ImageURL(url="https://example.com/img.png")),
        ]
        s = Session()
        s.add_user_message(parts)
        s.add_assistant_message("It is a cat.")
        s.add_user_message("Are you sure?")

        msgs = s.to_messages()
        assert len(msgs) == 3
        assert isinstance(msgs[0]["content"], list)  # multimodal block
        assert msgs[1]["content"] == "It is a cat."
        assert msgs[2]["content"] == "Are you sure?"  # plain string

    def test_to_messages_data_uri_image(self):
        data_uri = "data:image/jpeg;base64,/9j/4AAQ"
        parts: list[ContentBlock] = [
            TextBlock(text="check this"),
            ImageURLBlock(image_url=ImageURL(url=data_uri)),
        ]
        s = Session()
        s.add_user_message(parts)
        msgs = s.to_messages()

        img_block = msgs[0]["content"][1]
        assert img_block["type"] == "image_url"
        assert img_block["image_url"]["url"] == data_uri

    def test_to_messages_detail_hint_included(self):
        parts: list[ContentBlock] = [
            ImageURLBlock(image_url=ImageURL(url="https://example.com/img.png", detail="high")),
        ]
        s = Session()
        s.add_user_message(parts)
        msgs = s.to_messages()

        img_block = msgs[0]["content"][0]
        assert img_block["image_url"]["detail"] == "high"

    def test_to_messages_detail_none_excluded(self):
        parts: list[ContentBlock] = [
            ImageURLBlock(image_url=ImageURL(url="https://example.com/img.png")),
        ]
        s = Session()
        s.add_user_message(parts)
        msgs = s.to_messages()

        img_block = msgs[0]["content"][0]
        assert "detail" not in img_block["image_url"]


# ---------------------------------------------------------------------------
# Session persistence (JSONL)
# ---------------------------------------------------------------------------


class TestSessionPersistence:
    def test_save_and_load(self, tmp_dir: Path):
        store = SessionStore(tmp_dir)
        s = Session()
        s.add_user_message("persist me")
        s.add_assistant_message("persisted")
        s.state = AgentState.COMPLETED
        s.step_count = 5

        store.save(s)
        loaded = store.load(s.session_id)

        assert loaded.session_id == s.session_id
        assert loaded.state == AgentState.COMPLETED
        assert loaded.step_count == 5
        assert len(loaded.events) == 2
        assert loaded.events[0].content == "persist me"
        assert loaded.events[1].content == "persisted"

    def test_load_nonexistent_raises(self, tmp_dir: Path):
        store = SessionStore(tmp_dir)
        with pytest.raises(FileNotFoundError):
            store.load("nonexistent_session_id")

    def test_list_sessions(self, tmp_dir: Path):
        store = SessionStore(tmp_dir)
        s1 = Session()
        s2 = Session()
        store.save(s1)
        store.save(s2)

        ids = store.list_sessions()
        assert s1.session_id in ids
        assert s2.session_id in ids

    def test_delete_session(self, tmp_dir: Path):
        store = SessionStore(tmp_dir)
        s = Session()
        store.save(s)
        assert store.delete(s.session_id)
        assert s.session_id not in store.list_sessions()
        assert not store.delete("already_deleted")

    def test_save_preserves_all_event_types(self, tmp_dir: Path):
        """All event types should survive persistence."""
        store = SessionStore(tmp_dir)
        s = Session()
        s.add_user_message("hello")
        s.add_assistant_message("hi", stop_reason=StopReason.END_TURN)
        s.add_tool_call(tool_name="bash", tool_call_id="tc_1", arguments={"command": "ls"})
        s.add_tool_result(tool_call_id="tc_1", tool_name="bash", output="file.txt")

        store.save(s)
        loaded = store.load(s.session_id)

        assert len(loaded.events) == 4
        assert isinstance(loaded.events[0], UserMessage)
        assert isinstance(loaded.events[1], AssistantMessage)
        assert isinstance(loaded.events[2], ToolCall)
        assert isinstance(loaded.events[3], ToolResult)

    def test_jsonl_format(self, tmp_dir: Path):
        """The file should be valid JSONL with a header line."""
        store = SessionStore(tmp_dir)
        s = Session()
        s.add_user_message("test")
        path = store.save(s)

        lines = path.read_text().strip().split("\n")
        assert len(lines) == 2  # header + 1 event

        header = json.loads(lines[0])
        assert header["_meta"] is True
        assert header["session_id"] == s.session_id
        assert header["trace_id"] == s.trace_id

        event = json.loads(lines[1])
        assert event["type"] == "user_message"

    def test_save_and_load_preserves_trace_id(self, tmp_dir: Path):
        store = SessionStore(tmp_dir)
        s = Session()
        s.add_user_message("hi")
        store.save(s)

        loaded = store.load(s.session_id)
        assert loaded.trace_id == s.trace_id

    def test_compact_truncates_old_events(self, tmp_dir: Path):
        store = SessionStore(tmp_dir)
        s = Session()
        for i in range(10):
            s.add_user_message(f"msg {i}")
        store.save(s)

        compacted = store.compact(s.session_id, max_events=5)
        assert len(compacted.events) == 5
        assert compacted.events[0].content == "msg 5"  # oldest 5 pruned

    def test_compact_no_op_when_under_limit(self, tmp_dir: Path):
        store = SessionStore(tmp_dir)
        s = Session()
        s.add_user_message("only one")
        store.save(s)

        compacted = store.compact(s.session_id, max_events=100)
        assert len(compacted.events) == 1

    # ---------------------------------------------------------------------
    # #5 — atomic save + tolerant load
    # ---------------------------------------------------------------------

    def test_save_is_atomic_via_tmp_file(self, tmp_dir: Path):
        """Save must go through a sibling .tmp file then os.replace, so a
        crash mid-write can never truncate the canonical file."""
        store = SessionStore(tmp_dir)
        s = Session()
        s.add_user_message("hello")
        path = store.save(s)

        # No leftover tmp file after a successful save
        tmp = path.with_suffix(path.suffix + ".tmp")
        assert not tmp.exists()
        # Canonical file is fully written
        assert path.exists() and path.stat().st_size > 0

    def test_load_tolerates_corrupt_line(self, tmp_dir: Path, caplog):
        """A half-written / corrupt event line must not abort the entire load."""
        import logging as _logging

        store = SessionStore(tmp_dir)
        s = Session()
        s.add_user_message("first")
        s.add_user_message("second")
        s.add_user_message("third")
        path = store.save(s)

        # Inject a malformed JSON line between events 2 and 3.
        lines = path.read_text(encoding="utf-8").splitlines()
        corrupted = lines[:3] + ["{not valid json"] + lines[3:]
        path.write_text("\n".join(corrupted) + "\n", encoding="utf-8")

        with caplog.at_level(_logging.WARNING):
            loaded = store.load(s.session_id)

        # All 3 valid events survived
        assert len(loaded.events) == 3
        contents = [e.content for e in loaded.events if isinstance(e, UserMessage)]
        assert contents == ["first", "second", "third"]
        # And we logged at least one warning naming the session id
        assert any("corrupt" in r.getMessage().lower() for r in caplog.records)

    def test_load_tolerates_unparseable_event_payload(self, tmp_dir: Path):
        """A JSON-valid line that fails deserialize_event must be skipped, not raise."""
        store = SessionStore(tmp_dir)
        s = Session()
        s.add_user_message("keep me")
        path = store.save(s)

        # Append a structurally-bogus event line (unknown 'type').
        with path.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"type": "definitely_not_a_real_event_type"}) + "\n")

        loaded = store.load(s.session_id)
        assert len(loaded.events) == 1
        assert loaded.events[0].content == "keep me"


# ---------------------------------------------------------------------------
# Compact — companion baseline watermark
# ---------------------------------------------------------------------------


class TestCompactCompanionBaseline:
    """compact() must roll ToolCall / ErrorEvent counts into companion_baseline
    before truncating events so the companion's lifetime progress is never lost."""

    def test_compact_writes_companion_baseline(self, tmp_dir: Path):
        """After compaction companion_stats_from_session still returns the
        full lifetime counts (baseline covers pruned events, remaining events
        are added on top — no double-counting)."""
        from agent.core.events import ErrorEvent, ToolCall
        from agent.transports.companion_state import (
            companion_on_prune,
            companion_stats_from_session,
        )

        store = SessionStore(tmp_dir)
        s = Session()
        for _ in range(8):
            s.events.append(ToolCall(tool_name="bash", tool_call_id="x"))
        for _ in range(2):
            s.events.append(ErrorEvent(message="boom"))
        store.save(s)

        store.compact(s.session_id, max_events=5, on_prune=companion_on_prune)
        reloaded = store.load(s.session_id)

        # Only 5 events remain, but the full 8 steps / 2 errors are recoverable
        assert len(reloaded.events) == 5
        stats = companion_stats_from_session(reloaded)
        assert stats["steps"] == 8
        assert stats["errors"] == 2

    def test_compact_baseline_accumulates_across_multiple_compactions(self, tmp_dir: Path):
        """A second compaction adds to the watermark set by the first, and
        companion_stats_from_session always returns the correct lifetime total."""
        from agent.core.events import ToolCall
        from agent.transports.companion_state import (
            companion_on_prune,
            companion_stats_from_session,
        )

        store = SessionStore(tmp_dir)
        s = Session()
        # First batch: 6 tool calls
        for _ in range(6):
            s.events.append(ToolCall(tool_name="bash", tool_call_id="x"))
        store.save(s)
        store.compact(
            s.session_id, max_events=3, on_prune=companion_on_prune
        )  # prunes 3, baseline steps=3, keeps 3

        # Add 4 more tool calls to the saved session, then compact again
        s2 = store.load(s.session_id)
        for _ in range(4):
            s2.events.append(ToolCall(tool_name="bash", tool_call_id="x"))
        store.save(s2)
        store.compact(
            s2.session_id, max_events=3, on_prune=companion_on_prune
        )  # prunes 4 more, baseline=3+4=7, keeps 3

        # The end-to-end check: lifetime total is always 6 + 4 = 10
        reloaded = store.load(s.session_id)
        stats = companion_stats_from_session(reloaded)
        assert stats["steps"] == 10

    def test_compact_baseline_is_saved_to_disk(self, tmp_dir: Path):
        """The baseline watermark survives a save/load round-trip, and
        companion_stats_from_session recovers the correct lifetime total."""
        from agent.core.events import ToolCall
        from agent.transports.companion_state import (
            companion_on_prune,
            companion_stats_from_session,
        )

        store = SessionStore(tmp_dir)
        s = Session()
        for _ in range(5):
            s.events.append(ToolCall(tool_name="bash", tool_call_id="x"))
        store.save(s)
        store.compact(s.session_id, max_events=2, on_prune=companion_on_prune)

        reloaded = store.load(s.session_id)
        # 2 events remain; the other 3 were pruned and recorded in the baseline.
        assert len(reloaded.events) == 2
        # End-to-end: full lifetime count is still recoverable.
        stats = companion_stats_from_session(reloaded)
        assert stats["steps"] == 5

    def test_compact_no_op_does_not_write_baseline(self, tmp_dir: Path):
        """When events are under the limit, no baseline is written."""
        from agent.core.events import ToolCall

        store = SessionStore(tmp_dir)
        s = Session()
        for _ in range(3):
            s.events.append(ToolCall(tool_name="bash", tool_call_id="x"))
        store.save(s)

        compacted = store.compact(s.session_id, max_events=100)
        assert "companion_baseline" not in compacted.metadata

    def test_compact_baseline_used_by_companion_stats(self, tmp_dir: Path):
        """companion_stats_from_session recovers lifetime totals after compaction."""
        from agent.core.events import ToolCall
        from agent.transports.companion_state import (
            companion_on_prune,
            companion_stats_from_session,
        )

        store = SessionStore(tmp_dir)
        s = Session()
        for _ in range(12):
            s.events.append(ToolCall(tool_name="bash", tool_call_id="x"))
        store.save(s)
        store.compact(s.session_id, max_events=4, on_prune=companion_on_prune)

        reloaded = store.load(s.session_id)
        # Only 4 events remain, but the baseline covers the other 8
        assert len(reloaded.events) == 4
        stats = companion_stats_from_session(reloaded)
        assert stats["steps"] == 12


# ---------------------------------------------------------------------------
# Session resumption
# ---------------------------------------------------------------------------


class TestSessionResumption:
    def test_resume_and_continue(self, tmp_dir: Path):
        """A loaded session should be usable for continued conversation."""
        store = SessionStore(tmp_dir)

        # First conversation
        s = Session()
        s.add_user_message("What is 2+2?")
        s.add_assistant_message("4")
        s.step_count = 1
        store.save(s)

        # Resume
        loaded = store.load(s.session_id)
        loaded.add_user_message("And 3+3?")
        loaded.add_assistant_message("6")
        loaded.step_count = 2
        store.save(loaded)

        # Verify full history
        final = store.load(s.session_id)
        assert len(final.events) == 4
        assert final.step_count == 2

    def test_resumed_session_to_messages(self, tmp_dir: Path):
        """Message conversion should work correctly after resumption."""
        store = SessionStore(tmp_dir)
        s = Session()
        s.add_user_message("First")
        s.add_assistant_message("Reply")
        store.save(s)

        loaded = store.load(s.session_id)
        loaded.add_user_message("Second")

        msgs = loaded.to_messages()
        assert len(msgs) == 3
        assert msgs[0]["content"] == "First"
        assert msgs[1]["content"] == "Reply"
        assert msgs[2]["content"] == "Second"


# ---------------------------------------------------------------------------
# Schema versioning
# ---------------------------------------------------------------------------


class TestSchemaVersioning:
    def test_save_includes_schema_version(self, tmp_dir: Path):
        """Saved JSONL should include schema_version in the header."""
        from agent.memory.session_store import SCHEMA_VERSION

        store = SessionStore(tmp_dir)
        s = Session()
        s.add_user_message("test")
        path = store.save(s)

        header = json.loads(path.read_text().split("\n")[0])
        assert header["schema_version"] == SCHEMA_VERSION

    def test_load_old_session_without_version(self, tmp_dir: Path):
        """Sessions without schema_version (pre-versioning) should load fine."""
        store = SessionStore(tmp_dir)
        s = Session()
        s.add_user_message("old session")
        path = store.save(s)

        # Remove schema_version from the header to simulate old format
        lines = path.read_text().split("\n")
        header = json.loads(lines[0])
        del header["schema_version"]
        lines[0] = json.dumps(header)
        path.write_text("\n".join(lines))

        loaded = store.load(s.session_id)
        assert loaded.events[0].content == "old session"

    def test_load_future_version_raises(self, tmp_dir: Path):
        """Sessions with a newer schema version should raise ValueError."""
        store = SessionStore(tmp_dir)
        s = Session()
        s.add_user_message("future")
        path = store.save(s)

        # Set a future schema version
        lines = path.read_text().split("\n")
        header = json.loads(lines[0])
        header["schema_version"] = 999
        lines[0] = json.dumps(header)
        path.write_text("\n".join(lines))

        with pytest.raises(ValueError, match="schema version 999"):
            store.load(s.session_id)


# ---------------------------------------------------------------------------
# Context management (token estimation and trimming)
# ---------------------------------------------------------------------------


class TestContextManagement:
    def test_estimate_token_count_basic(self):
        from agent.core.session import estimate_token_count

        msgs = [{"role": "user", "content": "a" * 400}]
        assert estimate_token_count(msgs) == 100  # 400 chars / 4

    def test_trim_under_budget_is_noop(self):
        from agent.core.session import trim_to_token_budget

        msgs = [
            {"role": "user", "content": "short"},
            {"role": "assistant", "content": "reply"},
        ]
        result = trim_to_token_budget(msgs, 10000)
        assert len(result) == 2

    def test_trim_drops_oldest_messages(self):
        from agent.core.session import trim_to_token_budget

        msgs = [
            {"role": "user", "content": "a" * 400},  # ~100 tokens
            {"role": "assistant", "content": "b" * 400},  # ~100 tokens
            {"role": "user", "content": "c" * 400},  # ~100 tokens
        ]
        # Budget of 150 tokens should keep only the last 1-2 messages
        result = trim_to_token_budget(msgs, 150)
        assert len(result) < 3
        # The most recent message should always be kept
        assert result[-1]["content"] == "c" * 400

    def test_trim_zero_budget_is_noop(self):
        from agent.core.session import trim_to_token_budget

        msgs = [{"role": "user", "content": "hello"}]
        result = trim_to_token_budget(msgs, 0)
        assert len(result) == 1

    def test_trim_never_returns_empty(self):
        from agent.core.session import trim_to_token_budget

        msgs = [{"role": "user", "content": "a" * 10000}]
        result = trim_to_token_budget(msgs, 1)
        assert len(result) == 1  # keeps at least one message


class TestTruncateOldToolResults:
    def _make_tool_result_msg(self, content: str, tool_use_id: str = "id") -> dict:
        return {
            "role": "user",
            "content": [
                {
                    "type": "tool_result",
                    "tool_use_id": tool_use_id,
                    "content": content,
                    "is_error": False,
                }
            ],
        }

    def test_no_truncation_when_few_results(self):
        from agent.core.session import truncate_old_tool_results

        msgs = [
            {"role": "user", "content": "hello"},
            self._make_tool_result_msg("x" * 1000, "t1"),
            self._make_tool_result_msg("y" * 1000, "t2"),
            self._make_tool_result_msg("z" * 1000, "t3"),
            self._make_tool_result_msg("w" * 1000, "t4"),
            self._make_tool_result_msg("v" * 1000, "t5"),
        ]
        # With keep_recent=3, threshold is 3+2=5 — so 5 results still don't truncate
        result = truncate_old_tool_results(msgs, keep_recent=3, max_chars=500)
        # Should return original list (no copy needed)
        assert result is msgs

    def test_old_results_truncated(self):
        from agent.core.session import truncate_old_tool_results

        msgs = [
            {"role": "user", "content": "hello"},
            self._make_tool_result_msg("a" * 1000, "t1"),
            self._make_tool_result_msg("b" * 1000, "t2"),
            self._make_tool_result_msg("c" * 1000, "t3"),
            self._make_tool_result_msg("d" * 1000, "t4"),
            self._make_tool_result_msg("e" * 1000, "t5"),
            self._make_tool_result_msg("f" * 1000, "t6"),
            self._make_tool_result_msg("g" * 1000, "t7"),
        ]
        # 7 tool results > keep_recent(3) + 2 = 5, so truncation activates
        result = truncate_old_tool_results(msgs, keep_recent=3, max_chars=500)
        assert len(result) == 8

        # First four tool result messages (indices 1-4) should be truncated
        block1 = result[1]["content"][0]
        assert len(block1["content"]) < 1000
        assert "truncated" in block1["content"]
        assert "1000" in block1["content"]

        block2 = result[2]["content"][0]
        assert len(block2["content"]) < 1000
        assert "truncated" in block2["content"]

    def test_recent_results_preserved(self):
        from agent.core.session import truncate_old_tool_results

        msgs = [
            {"role": "user", "content": "hello"},
            self._make_tool_result_msg("a" * 1000, "t1"),
            self._make_tool_result_msg("b" * 1000, "t2"),
            self._make_tool_result_msg("c" * 1000, "t3"),
            self._make_tool_result_msg("d" * 1000, "t4"),
            self._make_tool_result_msg("e" * 1000, "t5"),
            self._make_tool_result_msg("f" * 1000, "t6"),
            self._make_tool_result_msg("g" * 1000, "t7"),
        ]
        result = truncate_old_tool_results(msgs, keep_recent=3, max_chars=500)

        # Last 3 tool result messages (indices 5, 6, 7) should keep full content
        assert result[5]["content"][0]["content"] == "e" * 1000
        assert result[6]["content"][0]["content"] == "f" * 1000
        assert result[7]["content"][0]["content"] == "g" * 1000

    def test_short_results_not_truncated(self):
        from agent.core.session import truncate_old_tool_results

        msgs = [
            {"role": "user", "content": "hello"},
            self._make_tool_result_msg("short", "t1"),  # under max_chars
            self._make_tool_result_msg("also short", "t2"),  # under max_chars
            self._make_tool_result_msg("c" * 1000, "t3"),
            self._make_tool_result_msg("d" * 1000, "t4"),
            self._make_tool_result_msg("e" * 1000, "t5"),
            self._make_tool_result_msg("f" * 1000, "t6"),
            self._make_tool_result_msg("g" * 1000, "t7"),
            self._make_tool_result_msg("h" * 1000, "t8"),
        ]
        result = truncate_old_tool_results(msgs, keep_recent=3, max_chars=500)

        # First two are old but short — should NOT be truncated
        assert result[1]["content"][0]["content"] == "short"
        assert result[2]["content"][0]["content"] == "also short"


# ---------------------------------------------------------------------------
# Stream chunks are not saved twice
# ---------------------------------------------------------------------------


class TestStreamChunksInStore:
    @staticmethod
    def _saved(tmp_path, *events) -> list:
        session = Session()
        for event in events:
            session.append(event)
        before = list(session.events)
        store = SessionStore(tmp_path)
        store.save(session)
        assert session.events == before  # the live session keeps its chunks
        return store.load(session.session_id).events

    def test_finished_response_is_saved_without_chunks(self, tmp_path):
        saved = self._saved(
            tmp_path,
            UserMessage(content="hi"),
            StreamChunk(reasoning_text="think"),
            StreamChunk(text="Hel"),
            StreamChunk(text="lo"),
            StreamChunk(finished=True),
            ReasoningBlock(content="think"),
            ToolCall(tool_name="t", tool_call_id="1"),
            AssistantMessage(content="Hello"),
        )
        assert [e.type.value for e in saved] == [
            "user_message",
            "reasoning",
            "tool_call",
            "assistant_message",
        ]

    @pytest.mark.parametrize(
        "next_event", [ErrorEvent(message="x"), UserMessage(content="x"), None]
    )
    def test_cut_off_response_keeps_its_text_as_one_chunk(self, tmp_path, next_event):
        saved = self._saved(
            tmp_path,
            AssistantMessage(content="earlier"),
            StreamChunk(reasoning_text="let me "),
            StreamChunk(reasoning_text="see"),
            StreamChunk(text="The ans"),
            StreamChunk(finished=True),
            *([next_event] if next_event else []),
        )
        chunk = saved[1]
        assert isinstance(chunk, StreamChunk)
        assert (chunk.reasoning_text, chunk.text, chunk.finished) == ("let me see", "The ans", True)
        assert len(saved) == (3 if next_event else 2)

    def test_stream_without_text_leaves_nothing(self, tmp_path):
        saved = self._saved(tmp_path, StreamChunk(finished=True), ErrorEvent(message="down"))
        assert [e.type.value for e in saved] == ["error"]
