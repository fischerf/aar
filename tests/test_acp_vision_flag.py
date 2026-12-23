"""``aar acp --vision`` / ``AAR_VISION``: the host says whether the model sees images."""

from __future__ import annotations

import json

import pytest
from typer.testing import CliRunner

from agent.core.agent import _create_provider
from agent.transports import cli

SERVER = ["--provider", "generic", "--model", "muse-glimmer-1.5-30b", "--base-url", "http://h/v1"]


@pytest.fixture()
def started(monkeypatch):
    """Run ``aar acp`` up to the server start and return the provider it would use."""
    import agent.transports.acp as acp

    monkeypatch.setenv("GENERIC_API_KEY", "k")
    monkeypatch.setenv("OPENAI_API_KEY", "k")
    seen = []

    async def fake(config, *args, **kwargs):
        seen.append(config)

    monkeypatch.setattr(acp, "run_acp_stdio", fake)

    def run(*args, env=None):
        result = CliRunner().invoke(cli.app, ["acp", *args], env=env or {})
        assert result.exit_code == 0, result.output
        return _create_provider(seen[-1].provider)

    return run


def test_unknown_model_name_is_text_only_without_the_flag(started):
    assert started(*SERVER).supports_vision is False


@pytest.mark.parametrize("name", ["generic", "openai"])
def test_flag_and_variable_switch_images_on(started, name):
    args = ["--provider", name, *SERVER[2:]]
    assert started(*args, "--vision").supports_vision is True
    assert started(*args, env={"AAR_VISION": "1"}).supports_vision is True
    assert started(*args, env={"AAR_VISION": "0"}).supports_vision is False
    # The flag wins over the variable.
    assert started(*args, "--no-vision", env={"AAR_VISION": "1"}).supports_vision is False


def test_flag_keeps_the_other_extras_of_a_profile(started, tmp_path):
    config = tmp_path / "config.json"
    extra = {"supports_vision": False, "top_p": 0.9}
    profile = {"name": "openai", "model": "m", "base_url": "http://h/v1", "extra": extra}
    config.write_text(json.dumps({"provider": "p", "providers": {"p": profile}}), encoding="utf-8")
    assert started("--config", str(config)).supports_vision is False
    provider = started("--config", str(config), "--vision")
    assert provider.supports_vision is True
    assert provider.config.extra["top_p"] == 0.9
