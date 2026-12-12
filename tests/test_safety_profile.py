"""``AAR_SAFETY_PROFILE=desktop``: safe settings over a shared ``~/.aar/config.json``.

Aar Desktop (an app for office users) shares the config with the aar CLI. A
developer's CLI choices — approvals off, a sandbox that changes Windows folder
permissions, emptied deny-lists — must not silently apply there.
"""

from __future__ import annotations

import json

import pytest

from agent.core.config import AgentConfig, SafetyConfig
from agent.safety.policy import PolicyConfig
from agent.safety.profile import PROFILE_ENV, apply_desktop_profile, desktop_profile_active
from agent.safety.sandbox import DEFAULT_ENV_DENYLIST_PATTERNS

RISKY = {
    "safety": {
        "require_approval_for_writes": False,
        "require_approval_for_execute": False,
        "denied_paths": ["**/my-secret/**"],
        "denied_commands": [],
        "denied_command_patterns": [],
        "denied_powershell_patterns": ["my-own-pattern"],
        "sandbox": {"mode": "windows", "env_denylist_patterns": []},
    }
}


def test_overrides_risky_settings_and_reports_them():
    cfg = AgentConfig.model_validate(RISKY)
    changed = apply_desktop_profile(cfg)
    s = cfg.safety
    assert s.sandbox.mode == "local"
    assert s.require_approval_for_writes and s.require_approval_for_execute
    policy = PolicyConfig()
    assert set(policy.denied_commands) <= set(s.denied_commands)
    assert set(policy.denied_command_patterns) <= set(s.denied_command_patterns)
    assert set(policy.denied_powershell_patterns) <= set(s.denied_powershell_patterns)
    assert set(SafetyConfig().denied_paths) <= set(s.denied_paths)
    assert set(DEFAULT_ENV_DENYLIST_PATTERNS) <= set(s.sandbox.env_denylist_patterns)
    # the user's own entries stay
    assert "**/my-secret/**" in s.denied_paths
    assert "my-own-pattern" in s.denied_powershell_patterns
    text = "\n".join(changed)
    for key in (
        "sandbox.mode",
        "require_approval_for_writes",
        "require_approval_for_execute",
        "denied_paths",
        "denied_commands",
        "denied_command_patterns",
        "denied_powershell_patterns",
        "env_denylist_patterns",
    ):
        assert key in text, key


def test_defaults_are_left_alone():
    cfg = AgentConfig()
    assert apply_desktop_profile(cfg) == []
    assert cfg.safety.denied_commands is None  # still "built-in list"


@pytest.mark.parametrize("mode", ["auto", "wsl", "linux"])
def test_every_other_sandbox_mode_becomes_local(mode):
    cfg = AgentConfig.model_validate({"safety": {"sandbox": mode}})
    apply_desktop_profile(cfg)
    assert cfg.safety.sandbox.mode == "local"


def test_read_only_is_kept():
    cfg = AgentConfig.model_validate({"safety": {"read_only": True}})
    apply_desktop_profile(cfg)
    assert cfg.safety.read_only is True


def test_env_switch(monkeypatch):
    monkeypatch.delenv(PROFILE_ENV, raising=False)
    assert not desktop_profile_active()
    monkeypatch.setenv(PROFILE_ENV, " Desktop ")
    assert desktop_profile_active()


def test_build_config_applies_profile(tmp_path, monkeypatch):
    from agent.transports.cli import _build_config

    f = tmp_path / "config.json"
    f.write_text(json.dumps(RISKY), encoding="utf-8")
    monkeypatch.delenv(PROFILE_ENV, raising=False)
    assert _build_config(config_file=str(f)).safety.sandbox.mode == "windows"
    monkeypatch.setenv(PROFILE_ENV, "desktop")
    cfg = _build_config(config_file=str(f))
    assert cfg.safety.sandbox.mode == "local"
    assert cfg.safety.require_approval_for_execute


def test_acp_default_config_applies_profile(tmp_path, monkeypatch):
    from agent.transports.acp.common import _load_default_config

    (tmp_path / ".aar").mkdir()
    (tmp_path / ".aar" / "config.json").write_text(json.dumps(RISKY), encoding="utf-8")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv(PROFILE_ENV, "desktop")
    cfg = _load_default_config()
    assert cfg.safety.sandbox.mode == "local"
    assert cfg.safety.require_approval_for_writes


def test_acp_auto_mode_refused_under_profile(monkeypatch):
    from agent.transports.acp.stdio import _refuse_auto_under_profile

    monkeypatch.delenv(PROFILE_ENV, raising=False)
    _refuse_auto_under_profile("auto")  # allowed without the profile
    monkeypatch.setenv(PROFILE_ENV, "desktop")
    _refuse_auto_under_profile("review")
    with pytest.raises(ValueError, match="always need approval"):
        _refuse_auto_under_profile("auto")


# --- AAR_EXTRA_ALLOWED_PATHS -------------------------------------------------


def test_extra_allowed_paths_extend_the_whitelist(monkeypatch, tmp_path):
    import os

    from agent.safety.policy import PolicyDecision, SafetyPolicy
    from agent.safety.profile import EXTRA_ALLOWED_ENV, apply_extra_allowed_paths

    work, desk, other = tmp_path / "work", tmp_path / "Desktop", tmp_path / "other"
    for d in (work, desk, other):
        d.mkdir()
    cfg = AgentConfig()
    cfg.safety.allowed_paths = [str(work).replace("\\", "/") + "/**"]
    monkeypatch.setenv(EXTRA_ALLOWED_ENV, os.pathsep.join([str(desk), "  ", str(desk)]))
    added = apply_extra_allowed_paths(cfg)
    assert added == [str(desk).replace("\\", "/") + "/**"]
    assert apply_extra_allowed_paths(cfg) == []  # idempotent
    policy = SafetyPolicy(PolicyConfig(allowed_paths=cfg.safety.allowed_paths))
    assert policy._check_path(str(desk / "a.txt"), True) != PolicyDecision.DENY
    assert policy._check_path(str(work / "a.txt"), True) != PolicyDecision.DENY
    assert policy._check_path(str(other / "a.txt"), True) == PolicyDecision.DENY


def test_extra_allowed_paths_leave_an_open_config_open(monkeypatch, tmp_path):
    from agent.safety.profile import EXTRA_ALLOWED_ENV, apply_extra_allowed_paths

    cfg = AgentConfig()
    cfg.safety.allowed_paths = []  # everything not denied is allowed
    monkeypatch.setenv(EXTRA_ALLOWED_ENV, str(tmp_path))
    assert apply_extra_allowed_paths(cfg) == []
    assert cfg.safety.allowed_paths == []


def test_build_config_applies_extra_allowed_paths(monkeypatch, tmp_path):
    from agent.safety.profile import EXTRA_ALLOWED_ENV
    from agent.transports.cli import _build_config

    f = tmp_path / "config.json"
    f.write_text("{}", encoding="utf-8")
    monkeypatch.delenv(PROFILE_ENV, raising=False)
    monkeypatch.setenv(EXTRA_ALLOWED_ENV, str(tmp_path / "Desktop"))
    cfg = _build_config(config_file=str(f))
    assert str(tmp_path / "Desktop").replace("\\", "/") + "/**" in cfg.safety.allowed_paths
