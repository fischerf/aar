"""Safety profiles a host application can force on aar.

``AAR_SAFETY_PROFILE=desktop`` is set by Aar Desktop, an app for office users
that shares ``~/.aar/config.json`` with the aar command line. Settings a
developer chose for the CLI (no approvals, a sandbox that changes folder
permissions, emptied deny-lists) must not silently apply to the desktop app,
so the profile overrides them and reports what it changed:

* sandbox mode ``local`` — no sandbox that changes Windows permissions;
* approvals for writes and commands stay on (also: no ACP session mode ``auto``);
* built-in deny-lists (paths, commands, PowerShell patterns, credential
  variables) always apply; entries from the config are added, not substituted.

Everything else in the config (providers, models, tools, …) still applies.
"""

from __future__ import annotations

import logging
import os
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # pragma: no cover
    from agent.core.config import AgentConfig

logger = logging.getLogger(__name__)

PROFILE_ENV = "AAR_SAFETY_PROFILE"
DESKTOP = "desktop"


def active_profile() -> str:
    return os.environ.get(PROFILE_ENV, "").strip().lower()


def desktop_profile_active() -> bool:
    return active_profile() == DESKTOP


def _union(defaults: list[str], extra: list[str] | None) -> list[str]:
    out = list(defaults)
    for item in extra or []:
        if item not in out:
            out.append(item)
    return out


EXTRA_ALLOWED_ENV = "AAR_EXTRA_ALLOWED_PATHS"


def apply_extra_allowed_paths(cfg: AgentConfig) -> list[str]:
    """Add the folders of ``AAR_EXTRA_ALLOWED_PATHS`` to ``safety.allowed_paths``.

    A host app that starts aar in its own working folder (Aar Desktop:
    ``Documents/Aar``) still wants the file tools to reach the user's folders
    (Desktop, Documents, Downloads, …). Folders are separated by
    ``os.pathsep``; each becomes ``<folder>/**``. An empty ``allowed_paths``
    already allows everything (not denied) and is left as is — adding entries
    would turn it into a whitelist. Returns the added patterns.
    """
    raw = os.environ.get(EXTRA_ALLOWED_ENV, "")
    folders = [p.strip() for p in raw.split(os.pathsep) if p.strip()]
    s = cfg.safety
    if not folders or not s.allowed_paths:
        return []
    added: list[str] = []
    for folder in folders:
        pattern = folder.replace("\\", "/").rstrip("/") + "/**"
        if pattern not in s.allowed_paths:
            s.allowed_paths.append(pattern)
            added.append(pattern)
    if added:
        logger.info("Allowed paths from %s: %s", EXTRA_ALLOWED_ENV, ", ".join(added))
    return added


def apply_desktop_profile(cfg: AgentConfig) -> list[str]:
    """Force the desktop safety settings onto *cfg*; returns what was overridden."""
    from agent.core.config import SafetyConfig
    from agent.safety.policy import PolicyConfig
    from agent.safety.sandbox import DEFAULT_ENV_DENYLIST_PATTERNS

    s = cfg.safety
    changed: list[str] = []

    if s.sandbox.mode != "local":
        changed.append(f'safety.sandbox.mode "{s.sandbox.mode}" -> "local"')
        s.sandbox.mode = "local"
    if not s.require_approval_for_writes:
        changed.append("safety.require_approval_for_writes false -> true")
        s.require_approval_for_writes = True
    if not s.require_approval_for_execute:
        changed.append("safety.require_approval_for_execute false -> true")
        s.require_approval_for_execute = True

    default_paths = SafetyConfig().denied_paths
    if any(p not in s.denied_paths for p in default_paths):
        changed.append("safety.denied_paths: built-in entries restored")
    s.denied_paths = _union(default_paths, s.denied_paths)

    policy = PolicyConfig()
    for field in ("denied_commands", "denied_command_patterns", "denied_powershell_patterns"):
        current = getattr(s, field)
        if current is None:
            continue  # None = the built-in list
        defaults = list(getattr(policy, field))
        if any(d not in current for d in defaults):
            changed.append(f"safety.{field}: built-in entries restored")
        setattr(s, field, _union(defaults, current))

    env_deny = s.sandbox.env_denylist_patterns
    if env_deny is not None:
        defaults = list(DEFAULT_ENV_DENYLIST_PATTERNS)
        if any(d not in env_deny for d in defaults):
            changed.append("safety.sandbox.env_denylist_patterns: built-in entries restored")
        s.sandbox.env_denylist_patterns = _union(defaults, env_deny)

    for item in changed:
        logger.warning("Safety profile desktop: %s", item)
    return changed
