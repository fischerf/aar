"""``/effort`` — show and change the active model's reasoning effort.

Shared by the ``chat``, ``tui``, ``tui --fixed`` and ACP transports. The level
lives in the active provider config as ``extra.reasoning_effort`` and lasts for
the session: ``/model`` brings back the new profile's own level.

Levels differ per model, so they are asked from the provider
(:meth:`~agent.providers.base.Provider.reasoning_levels`): Ollama reports them
per model, other providers only know levels declared in the profile as
``extra.reasoning_levels``. When the levels are unknown, any level is accepted
and the provider decides.

Transports with a running :class:`~agent.core.agent.Agent` use
:func:`effort_command`. ACP creates an agent per prompt and keeps only configs
per session, so it uses the parts: :func:`lookup_effort`, :func:`change_effort`
and, for its selector, :func:`effort_choices`.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from agent.core.agent import Agent
    from agent.core.config import ProviderConfig
    from agent.providers.base import Provider, ReasoningLevels

logger = logging.getLogger(__name__)

DEFAULT_WORDS = ("default", "reset")


@dataclass
class EffortSupport:
    """What a model offers. ``levels`` is ``None`` when they are unknown."""

    supported: bool
    levels: ReasoningLevels | None = None


@dataclass
class EffortResult:
    """Outcome of an ``/effort`` command, as plain text for any transport."""

    text: str
    changed: bool = False
    error: bool = False
    # The provider config with the new level, when ``changed``.
    config: ProviderConfig | None = None


def _level_text(level: str | None, levels: ReasoningLevels | None) -> str:
    if level:
        return level
    if levels is not None and levels.default:
        return f"default ({levels.default})"
    return "default"


async def _support_of(provider: Provider) -> EffortSupport:
    if not provider.supports_reasoning_effort:
        return EffortSupport(supported=False)
    return EffortSupport(supported=True, levels=await provider.reasoning_levels())


async def lookup_effort(cfg: ProviderConfig, timeout: float = 3.0) -> EffortSupport:
    """Ask the provider of *cfg* for its effort levels, without an agent.

    Levels that do not arrive within *timeout* seconds count as unknown.
    Raises when the provider cannot be created (unknown name, missing key or
    package).
    """
    from agent.core.agent import provider_class
    from agent.providers.base import Provider

    cls = provider_class(cfg.name)
    if cls.supports_reasoning_effort is Provider.supports_reasoning_effort:
        # Not overridden, so always False: no need to load the provider's SDK.
        return EffortSupport(supported=False)
    provider = cls(cfg)
    try:
        return await asyncio.wait_for(_support_of(provider), timeout)
    except TimeoutError:
        logger.debug("no effort levels of %s/%s within %ss", cfg.name, cfg.model, timeout)
        return EffortSupport(supported=True)
    finally:
        close = getattr(provider, "close", None)
        if close is not None:
            await close()


def effort_choices(
    cfg: ProviderConfig, support: EffortSupport, known: Iterable[str] = ()
) -> list[str]:
    """The levels a selector offers for *cfg*, empty when there is no choice.

    When the model's levels are unknown these are the current level and
    *known*, levels the caller has seen for this model (e.g. in its profile).
    """
    if not support.supported or (support.levels is not None and not support.levels.levels):
        return []
    choices = list(support.levels.levels) if support.levels is not None else [*known]
    if current := cfg.extra.get("reasoning_effort"):
        choices.append(str(current))
    unique: dict[str, str] = {}
    for level in choices:
        unique.setdefault(level.lower(), level)
    return list(unique.values())


async def effort_command(agent: Agent, arg: str) -> EffortResult:
    """Run ``/effort [level]`` on *agent*: list the levels, or switch to ``level``."""
    result = change_effort(agent.provider.config, await _support_of(agent.provider), arg)
    if result.config is not None:
        agent.provider.config = result.config
        agent.config.provider = result.config
    return result


def change_effort(cfg: ProviderConfig, support: EffortSupport, arg: str) -> EffortResult:
    """``/effort [level]`` for *cfg*; the new config is in the result's ``config``.

    ``/effort default`` (or ``reset``) removes the level so the model's own
    default applies again.
    """
    label = f"{cfg.name}/{cfg.model}"
    if not support.supported:
        return EffortResult(f"{label} has no reasoning-effort setting.", error=True)

    levels = support.levels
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

    note = ""
    if levels is None and new_level is not None:
        note = " (levels unknown for this model, not checked)"
    return EffortResult(
        f"Reasoning effort for {label}: {_level_text(new_level, levels)}{note}",
        changed=True,
        config=new_cfg,
    )
