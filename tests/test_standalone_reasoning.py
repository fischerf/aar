"""Reasoning from OpenAI-compatible servers without a profile, and the defaults
of ``aar acp`` started without a config file (Aar Desktop, editors)."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from typer.testing import CliRunner

import agent.transports.cli as cli_mod
from agent.core.config import AgentConfig, ProviderConfig, apply_standalone_defaults

# ---------------------------------------------------------------------------
# Providers: reasoning fields are read without supports_reasoning
# ---------------------------------------------------------------------------


def _openai(base_url: str = "http://127.0.0.1:8085/v1", **extra):
    from agent.providers.openai import OpenAIProvider

    with patch("openai.AsyncOpenAI"):
        return OpenAIProvider(
            ProviderConfig(name="openai", model="qwen", api_key="k", base_url=base_url, extra=extra)
        )


def _chunk(content=None, finish=None, **fields):
    delta = SimpleNamespace(content=content, tool_calls=None, **fields)
    return SimpleNamespace(choices=[SimpleNamespace(delta=delta, finish_reason=finish)], usage=None)


async def _stream(provider, chunks):
    async def _aiter(self):
        for c in chunks:
            yield c

    resp = MagicMock()
    resp.__aiter__ = _aiter
    provider._client.chat.completions.create = AsyncMock(return_value=resp)
    return [d async for d in provider.stream([{"role": "user", "content": "hi"}])]


class TestOpenAIWithoutProfile:
    @pytest.mark.asyncio
    async def test_streamed_reasoning_field_is_read(self):
        deltas = await _stream(
            _openai(),
            [_chunk(reasoning_content="think "), _chunk(content="391", finish="stop")],
        )
        assert "".join(d.reasoning_delta for d in deltas) == "think "
        assert "".join(d.text for d in deltas) == "391"

    @pytest.mark.asyncio
    async def test_think_tags_stay_text_without_supports_reasoning(self):
        deltas = await _stream(_openai(), [_chunk(content="<think>x</think>ok", finish="stop")])
        assert "".join(d.text for d in deltas) == "<think>x</think>ok"
        assert not "".join(d.reasoning_delta for d in deltas)

    @pytest.mark.asyncio
    async def test_explicit_false_turns_the_fields_off(self):
        provider = _openai(supports_reasoning=False)
        deltas = await _stream(
            provider, [_chunk(reasoning_content="t", content="a", finish="stop")]
        )
        assert not "".join(d.reasoning_delta for d in deltas)
        assert provider.sends_reasoning is False

    @pytest.mark.asyncio
    async def test_non_streamed_reasoning_field_is_read(self):
        provider = _openai()
        message = SimpleNamespace(
            content="391", tool_calls=None, reasoning_details=None, reasoning_content="think"
        )
        response = SimpleNamespace(
            choices=[SimpleNamespace(message=message, finish_reason="stop")],
            usage=SimpleNamespace(prompt_tokens=1, completion_tokens=1, total_tokens=2),
            model="qwen",
            id="r1",
        )
        provider._client.chat.completions.create = AsyncMock(return_value=response)
        result = await provider.complete([{"role": "user", "content": "hi"}])
        assert result.content == "391"
        assert [b.content for b in result.reasoning] == ["think"]

    @pytest.mark.parametrize(
        ("base_url", "extra", "sends"),
        [
            ("http://127.0.0.1:8085/v1", {}, True),  # own server, no profile
            ("", {}, False),  # OpenAI's API
            ("https://api.openai.com/v1", {}, False),
            ("https://api.openai.com/v1", {"supports_reasoning": True}, True),
            ("http://127.0.0.1:8085/v1", {"reasoning_history": "none"}, False),
        ],
    )
    def test_sends_reasoning(self, base_url, extra, sends):
        assert _openai(base_url, **extra).sends_reasoning is sends


@pytest.mark.parametrize(
    ("base_url", "env_key", "expected"),
    [
        ("http://127.0.0.1:8085/v1", None, "not-needed"),  # local server, no key anywhere
        ("http://127.0.0.1:8085/v1", "sk-env", None),  # the SDK takes the env key
        ("", None, None),  # OpenAI's API: the SDK's own error stays
        ("https://api.openai.com/v1", None, None),
    ],
)
def test_own_server_needs_no_api_key(monkeypatch, base_url, env_key, expected):
    from agent.providers.openai import OpenAIProvider

    if env_key:
        monkeypatch.setenv("OPENAI_API_KEY", env_key)
    else:
        monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    with patch("openai.AsyncOpenAI") as client:
        OpenAIProvider(ProviderConfig(name="openai", model="m", base_url=base_url))
    assert client.call_args.kwargs.get("api_key") == expected


class TestGenericWithoutProfile:
    def _provider(self, **extra):
        from agent.providers.generic import GenericProvider

        return GenericProvider(
            ProviderConfig(
                name="generic",
                model="qwen",
                api_key="k",
                extra={"endpoint": "http://127.0.0.1:8085/v1/chat/completions", **extra},
            )
        )

    def test_reads_and_sends_by_default(self):
        provider = self._provider()
        assert provider.reads_reasoning_fields and provider.sends_reasoning
        assert not provider.supports_reasoning  # <think> tags stay opt-in

    def test_explicit_false(self):
        provider = self._provider(supports_reasoning=False)
        assert not provider.reads_reasoning_fields and not provider.sends_reasoning


# ---------------------------------------------------------------------------
# apply_standalone_defaults
# ---------------------------------------------------------------------------


def _config(name="openai", base_url="http://127.0.0.1:8085/v1", window=65_536) -> AgentConfig:
    return AgentConfig(
        provider=ProviderConfig(name=name, model="m", base_url=base_url, context_window=window)
    )


class TestStandaloneDefaults:
    def test_own_server_with_a_window(self):
        config = _config()
        apply_standalone_defaults(config)
        assert config.streaming is True
        assert config.context_strategy == "summarize"
        assert config.compaction.enabled is True
        assert config.provider.max_tokens == 16_384
        assert config.compaction.reserve_tokens == 16_384

    def test_large_window_caps_output(self):
        config = _config(window=262_144)
        apply_standalone_defaults(config)
        assert config.provider.max_tokens == 32_768
        assert config.compaction.reserve_tokens == 32_768

    def test_small_window_keeps_the_default_output(self):
        config = _config(window=8_192)
        apply_standalone_defaults(config)
        assert config.provider.max_tokens == 4_096
        assert config.compaction.reserve_tokens == 4_096

    @pytest.mark.parametrize(
        ("name", "base_url"),
        [("anthropic", ""), ("openai", ""), ("openai", "https://api.openai.com/v1")],
    )
    def test_cloud_apis_keep_their_output_limit(self, name, base_url):
        config = _config(name=name, base_url=base_url, window=200_000)
        apply_standalone_defaults(config)
        assert config.provider.max_tokens == 4_096
        assert config.context_strategy == "summarize"

    def test_without_a_window_only_streaming(self):
        config = _config(window=0)
        apply_standalone_defaults(config)
        assert config.streaming is True
        assert config.context_strategy == "sliding_window"
        assert config.compaction.enabled is False
        assert config.provider.max_tokens == 4_096

    def test_explicit_max_tokens_wins(self):
        config = _config()
        config.provider.max_tokens = 8_000
        apply_standalone_defaults(config)
        assert config.provider.max_tokens == 8_000
        assert config.compaction.reserve_tokens == 16_384


# ---------------------------------------------------------------------------
# aar acp
# ---------------------------------------------------------------------------


@pytest.fixture()
def captured_acp(tmp_path, monkeypatch):
    """Run ``aar acp`` without starting the transport; return its config."""
    aar_dir = tmp_path / "home" / ".aar"
    monkeypatch.setattr(Path, "home", staticmethod(lambda: tmp_path / "home"))
    monkeypatch.setattr(cli_mod, "_USER_DIR", aar_dir)
    monkeypatch.setattr(cli_mod, "_USER_CONFIG", aar_dir / "config.json")
    seen: dict = {}

    async def _fake_run(config, agent_name="aar"):
        seen["config"] = config

    import agent.transports.acp as acp_mod

    monkeypatch.setattr(acp_mod, "run_acp_stdio", _fake_run)
    return aar_dir, seen


_ARGS = [
    "acp",
    "--provider",
    "openai",
    "--model",
    "qwen4-35b-a3b",
    "--base-url",
    "http://127.0.0.1:8085/v1",
    "--context-window",
    "65536",
]


def test_acp_without_config_gets_standalone_defaults(captured_acp):
    _, seen = captured_acp
    result = CliRunner().invoke(cli_mod.app, _ARGS)
    assert result.exit_code == 0, result.output
    config = seen["config"]
    assert config.streaming is True
    assert config.compaction.enabled is True
    assert config.provider.max_tokens == 16_384


def test_acp_with_a_config_file_keeps_it(captured_acp):
    aar_dir, seen = captured_acp
    aar_dir.mkdir(parents=True)
    (aar_dir / "config.json").write_text('{"streaming": false}', encoding="utf-8")
    result = CliRunner().invoke(cli_mod.app, _ARGS)
    assert result.exit_code == 0, result.output
    assert seen["config"].streaming is False
    assert seen["config"].compaction.enabled is False
