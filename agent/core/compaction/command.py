"""``/compact`` for the terminal transports (``chat``, ``tui``, ``tui --fixed``).

The ACP transport runs :meth:`agent.core.agent.Agent.compact` itself so it can
report progress as ACP updates; these transports only need the outcome as text.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from agent.core.agent import Agent
    from agent.core.session import Session


@dataclass
class CompactCommandResult:
    """Outcome of ``/compact`` as plain text for any transport."""

    text: str
    changed: bool = False
    error: bool = False


async def compact_command(
    agent: Agent, session: Session | None, instructions: str = ""
) -> CompactCommandResult:
    """Run ``/compact [focus]``: summarize the earlier messages of *session*.

    The caller saves the session afterwards when ``changed`` is set.
    """
    if session is None:
        return CompactCommandResult("Nothing to compact yet: the conversation has not started.")
    try:
        result = await agent.compact(session, instructions.strip())
    except Exception as exc:
        return CompactCommandResult(f"Context compaction failed: {exc}", error=True)
    if result is None:
        return CompactCommandResult(
            "Nothing to compact yet: the conversation still fits in the recent part "
            "that is kept as it is."
        )
    text = f"Context compacted: summarized {result.messages_summarized} earlier messages"
    if result.tokens_before:
        text += f", about {result.tokens_before:,} → {result.tokens_after:,} tokens"
    return CompactCommandResult(text + ".", changed=True)
