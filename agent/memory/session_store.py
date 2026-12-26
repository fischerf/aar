"""JSONL session persistence — save and load sessions to disk."""

from __future__ import annotations

import json
import logging
import os
import re
import threading
import weakref
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator

from agent.core.events import (
    AssistantMessage,
    ErrorEvent,
    Event,
    StreamChunk,
    UserMessage,
    deserialize_event,
)
from agent.core.session import Session

logger = logging.getLogger(__name__)

# Bump this when the JSONL event format changes in a breaking way.
SCHEMA_VERSION = 1

# Session IDs are used as filenames and dict keys. Restrict to a safe charset so
# an attacker-controlled id (e.g. via ACP load_session) cannot traverse out of
# the session directory.
_SESSION_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")

# Per-session-id locks so concurrent save/load on the SAME id serialize cleanly
# while different sessions stay parallel. WeakValueDictionary keeps the table
# from growing unboundedly across long-lived processes. (#5)
_SESSION_LOCKS: "weakref.WeakValueDictionary[str, threading.Lock]" = weakref.WeakValueDictionary()
_LOCKS_GUARD = threading.Lock()


def _get_session_lock(session_id: str) -> threading.Lock:
    with _LOCKS_GUARD:
        lock = _SESSION_LOCKS.get(session_id)
        if lock is None:
            lock = threading.Lock()
            _SESSION_LOCKS[session_id] = lock
        return lock


def validate_session_id(session_id: str) -> str:
    """Return *session_id* if it is safe to use as a filename/dict key.

    Raises ``ValueError`` otherwise. Accepts 1–128 chars of ``[A-Za-z0-9_-]``.
    """
    if not isinstance(session_id, str) or not _SESSION_ID_RE.match(session_id):
        raise ValueError(f"Invalid session_id: {session_id!r}")
    return session_id


def _events_to_save(events: Iterable[Event]) -> Iterator[Event]:
    """*events* without the token-by-token copies of finished responses.

    The text of a finished response is in its ``AssistantMessage`` and
    ``ReasoningBlock``. One that was cut off (cancelled, provider error, saved
    while streaming) exists only in its chunks; these are joined into one.
    """
    chunks: list[StreamChunk] = []

    def unfinished() -> Iterator[Event]:
        text = "".join(c.text for c in chunks)
        reasoning = "".join(c.reasoning_text for c in chunks)
        if text or reasoning:
            yield chunks[0].model_copy(
                update={"text": text, "reasoning_text": reasoning, "finished": chunks[-1].finished}
            )
        chunks.clear()

    for event in events:
        if isinstance(event, StreamChunk):
            chunks.append(event)
            continue
        if isinstance(event, AssistantMessage):
            chunks.clear()
        elif isinstance(event, (ErrorEvent, UserMessage)):
            yield from unfinished()
        yield event
    yield from unfinished()


class SessionStore:
    """Persists sessions as JSONL files.

    ``<id>.jsonl`` is the current session. Events that a compaction removed
    are appended to ``<id>.archive.jsonl``; both together are the full log.
    """

    def __init__(self, base_dir: Path | str = ".agent/sessions") -> None:
        self.base_dir = Path(base_dir)
        self.base_dir.mkdir(parents=True, exist_ok=True)

    def _session_path(self, session_id: str) -> Path:
        validate_session_id(session_id)
        return self.base_dir / f"{session_id}.jsonl"

    def archive_path(self, session_id: str) -> Path:
        """File with the events compactions removed (exists after the first one).

        Session ids have no dots, so it never collides with a session.
        """
        validate_session_id(session_id)
        return self.base_dir / f"{session_id}.archive.jsonl"

    def _archive_removed(self, session: Session) -> None:
        """Append ``session.removed_events`` to the archive (caller holds the lock).

        A failure is logged and the events stay pending for the next save: it
        must not keep the session itself from being saved.
        """
        if not session.removed_events:
            return
        path = self.archive_path(session.session_id)
        lines = [event.model_dump_json() for event in _events_to_save(session.removed_events)]
        try:
            if not path.exists():
                header = {
                    "_meta": True,
                    "schema_version": SCHEMA_VERSION,
                    "session_id": session.session_id,
                    "archive": True,
                }
                lines.insert(0, json.dumps(header))
            with open(path, "a", encoding="utf-8") as f:
                f.write("\n".join(lines) + "\n")
        except OSError:
            logger.warning("Could not archive removed events to %s", path, exc_info=True)
            return
        session.removed_events.clear()

    def save(self, session: Session) -> Path:
        """Save a session to a JSONL file. Each line is one event.

        Stream chunks of finished responses are left out (:func:`_events_to_save`).
        Events that a compaction removed since the last save go to the archive.

        Writes to a sibling ``.jsonl.tmp`` file and atomically ``os.replace``
        it into place so a crash mid-write can never leave the canonical
        session file truncated. Guarded by a per-session-id lock so concurrent
        callers serialize on the same id. (#5)
        """
        path = self._session_path(session.session_id)
        tmp_path = path.with_suffix(path.suffix + ".tmp")

        header = {
            "_meta": True,
            "schema_version": SCHEMA_VERSION,
            "session_id": session.session_id,
            "run_id": session.run_id,
            "trace_id": session.trace_id,
            "state": session.state.value,
            "step_count": session.step_count,
            "metadata": session.metadata,
            "total_input_tokens": session.total_input_tokens,
            "total_output_tokens": session.total_output_tokens,
            "total_cost": session.total_cost,
        }

        with _get_session_lock(session.session_id):
            self._archive_removed(session)
            with open(tmp_path, "w", encoding="utf-8") as f:
                f.write(json.dumps(header) + "\n")
                for event in _events_to_save(session.events):
                    f.write(event.model_dump_json() + "\n")
                f.flush()
                try:
                    os.fsync(f.fileno())
                except (OSError, AttributeError):
                    # fsync may be unavailable on some filesystems / on Windows
                    # for certain handle types. Atomic replace is the main
                    # guarantee; fsync is best-effort durability.
                    pass
            os.replace(tmp_path, path)

        logger.info("Saved session %s to %s", session.session_id, path)
        return path

    def load(self, session_id: str) -> Session:
        """Load a session from its JSONL file.

        Tolerates partial corruption: malformed lines (e.g. a half-written
        final event after a crash) are skipped with a warning instead of
        aborting the entire load. (#5)
        """
        path = self._session_path(session_id)
        if not path.exists():
            raise FileNotFoundError(f"Session not found: {session_id}")

        events: list[Event] = []
        header: dict[str, Any] = {}
        skipped = 0

        with _get_session_lock(session_id):
            with open(path, encoding="utf-8") as f:
                for line_no, raw in enumerate(f, start=1):
                    line = raw.strip()
                    if not line:
                        continue
                    try:
                        data = json.loads(line)
                    except json.JSONDecodeError:
                        skipped += 1
                        logger.warning(
                            "Session %s: skipping malformed JSON on line %d",
                            session_id,
                            line_no,
                        )
                        continue
                    if data.get("_meta"):
                        header = data
                        continue
                    try:
                        events.append(deserialize_event(data))
                    except Exception:
                        skipped += 1
                        logger.warning(
                            "Session %s: skipping unparseable event on line %d",
                            session_id,
                            line_no,
                            exc_info=True,
                        )

        if skipped:
            logger.warning(
                "Session %s loaded with %d corrupt event(s) skipped",
                session_id,
                skipped,
            )

        # Schema version check
        file_version = header.get("schema_version", 0)
        if file_version > SCHEMA_VERSION:
            raise ValueError(
                f"Session '{session_id}' was saved with schema version {file_version}, "
                f"but this version of aar only supports up to version {SCHEMA_VERSION}. "
                f"Upgrade aar to load this session."
            )
        if file_version < SCHEMA_VERSION:
            logger.info(
                "Session '%s' uses schema version %d (current: %d) — migrating",
                session_id,
                file_version,
                SCHEMA_VERSION,
            )

        from agent.core.state import AgentState

        session = Session(
            session_id=header.get("session_id", session_id),
            run_id=header.get("run_id", ""),
            trace_id=header.get("trace_id", ""),
            state=AgentState(header.get("state", "idle")),
            step_count=header.get("step_count", 0),
            metadata=header.get("metadata", {}),
            events=events,
            total_input_tokens=header.get("total_input_tokens", 0),
            total_output_tokens=header.get("total_output_tokens", 0),
            total_cost=header.get("total_cost", 0.0),
        )

        logger.info("Loaded session %s with %d events", session_id, len(events))
        return session

    def compact(
        self,
        session_id: str,
        max_events: int = 200,
        *,
        on_prune: Callable[[list[Event], dict], None] | None = None,
    ) -> Session:
        """Truncate a session to its most recent *max_events* events and rewrite the file.

        Compaction keeps the session file from growing without bound in long-running
        or resumed conversations. The compacted session is saved back to disk and
        returned; the removed events go to the archive. Callers are responsible for re-injecting any system context that
        may have been pruned (e.g. via the system_prompt in AgentConfig).

        If *on_prune* is provided, it is called with the list of pruned events and
        the session metadata dict before truncation.  This allows extensions (e.g.
        the companion) to roll up statistics from the about-to-be-discarded events
        into session metadata without coupling the store to any specific extension.
        """
        session = self.load(session_id)
        if len(session.events) > max_events:
            pruned = session.remove_events_before(len(session.events) - max_events)
            if on_prune is not None:
                on_prune(pruned, session.metadata)
            logger.info("Compacted session %s to %d events", session_id, len(session.events))
        self.save(session)
        return session

    def list_sessions(self) -> list[str]:
        """List all stored session IDs (archives are not sessions)."""
        stems = (p.stem for p in sorted(self.base_dir.glob("*.jsonl")))
        return [stem for stem in stems if _SESSION_ID_RE.match(stem)]

    def delete(self, session_id: str) -> bool:
        """Delete a session file and its archive."""
        path = self._session_path(session_id)
        self.archive_path(session_id).unlink(missing_ok=True)
        if path.exists():
            path.unlink()
            return True
        return False
