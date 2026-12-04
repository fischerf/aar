"""``/effort`` — show and change the active model's reasoning effort.

Shared by the ``chat``, ``tui`` and ``tui --fixed`` transports. The level lives
in the active provider config as ``extra.reasoning_effort`` and lasts for the
session: ``/model`` brings back the new profile's own level.

Levels differ per model, so they are asked from the provider
(:meth:`~agent.providers.base.Provider.reasoning_levels`): Ollama reports them
per model, other providers only know levels declared in the profile as
``extra.reasoning_levels``. When the levels are unknown, any level is accepted
and the provider decides.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from agent.core.agent import Agent
    from agent.providers.base import ReasoningLevels

DEFAULT_WORDS = ("default", "reset")


@dataclass
class EffortResult:
    """Outcome of an ``/effort`` command, as plain text for any transport."""

    text: str
    changed: bool = False
    error: bool = False


def _level_text(level: str | None, levels: ReasoningLevels | None) -> str:
    if level:
        return level
    if levels is not None and levels.default:
        return f"default ({levels.default})"
    return "default"


async def effort_command(agent: Agent, arg: str) -> EffortResult:
    """Run ``/effort [level]``: list the levels, or switch to ``level``.

    ``/effort default`` (or ``reset``) removes the level so the model's own
    default applies again.
    """
    provider = agent.provider
    cfg = provider.config
    label = f"{cfg.name}/{cfg.model}"
    if not provider.supports_reasoning_effort:
        return EffortResult(f"{label} has no reasoning-effort setting.", error=True)

    levels = await provider.reasoning_levels()
    if levels is not None and not levels.levels:
        return EffortResult(f"{label} has no reasoning effort levels.", error=True)
    current = cfg.extra.get("reasoning_effort")
    wanted = arg.strip()

    if not wanted:
        known = ", ".join(levels.levels) if levels is not None else "unknown"
        return EffortResult(
            f"Reasoning effort for {label}: {_level_text(current, levels)}\n"
            f"Levels: {known}\n"
            "Change with /effort <level>, back to the model's default with /effort default."
        )

    if wanted.lower() in DEFAULT_WORDS:
        new_level: str | None = None
    else:
        new_level = wanted
        if levels is not None:
            match = next((v for v in levels.levels if v.lower() == wanted.lower()), None)
            if match is None:
                return EffortResult(
                    f"{wanted!r} is not a level of {label}. Levels: {', '.join(levels.levels)}",
                    error=True,
                )
            new_level = match

    extra = {k: v for k, v in cfg.extra.items() if k != "reasoning_effort"}
    if new_level is not None:
        extra["reasoning_effort"] = new_level
    # A copy, so the profile in config.providers keeps its own level.
    new_cfg = cfg.model_copy(update={"extra": extra})
    provider.config = new_cfg
    agent.config.provider = new_cfg

    note = ""
    if levels is None and new_level is not None:
        note = " (levels unknown for this model, not checked)"
    return EffortResult(
        f"Reasoning effort for {label}: {_level_text(new_level, levels)}{note}",
        changed=True,
    )
