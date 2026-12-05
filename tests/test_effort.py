"""Tests for /effort: per-model reasoning levels and switching between them."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from agent.core.config import ProviderConfig
from agent.core.effort import effort_command
from agent.providers.base import ReasoningLevels
from agent.providers.ollama import OllamaProvider, _levels_from_show

QWEN4_SHOW = {
    "capabilities": ["completion", "vision", "tools", "thinking"],
    "thinking": {"values": [False, "low", "medium", "high", "xhigh", "max"], "default": "high"},
}
GEMMA_SHOW = {
    "capabilities": ["completion", "tools", "thinking"],
    "thinking": {"values": [False, True], "default": True},
}
NO_THINKING_SHOW = {"capabilities": ["completion", "tools"]}


def _ollama(model: str = "qwen4", show: dict | None = None, **extra) -> OllamaProvider:
    provider = OllamaProvider(ProviderConfig(name="ollama", model=model, extra=extra))
    provider._client.post = AsyncMock(
        return_value=MagicMock(json=lambda: show or {}, raise_for_status=lambda: None)
    )
    return provider


def _agent(provider):
    return SimpleNamespace(provider=provider, config=SimpleNamespace(provider=provider.config))


class TestLevelsFromShow:
    def test_named_levels_and_default(self):
        levels = _levels_from_show(QWEN4_SHOW)
        assert levels.levels == ["off", "low", "medium", "high", "xhigh", "max"]
        assert levels.default == "high"

    def test_on_off_only(self):
        assert _levels_from_show(GEMMA_SHOW) == ReasoningLevels(levels=["off", "on"], default="on")

    def test_thinking_capability_without_values(self):
        levels = _levels_from_show({"capabilities": ["thinking"]})
        assert levels.levels == ["off", "on"]

    def test_no_thinking(self):
        assert _levels_from_show(NO_THINKING_SHOW).levels == []


class TestOllamaReasoningLevels:
    @pytest.mark.asyncio
    async def test_asks_show_once_per_model(self):
        provider = _ollama(show=QWEN4_SHOW)
        first = await provider.reasoning_levels()
        second = await provider.reasoning_levels()
        assert first is second
        assert first.default == "high"
        provider._client.post.assert_awaited_once()
        assert provider._client.post.await_args.kwargs["json"] == {"model": "qwen4"}

    @pytest.mark.asyncio
    async def test_configured_levels_win(self):
        provider = _ollama(show=QWEN4_SHOW, reasoning_levels=["low", "high"])
        levels = await provider.reasoning_levels()
        assert levels.levels == ["low", "high"]
        provider._client.post.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_unreachable_server_means_unknown(self):
        provider = _ollama()
        provider._client.post = AsyncMock(side_effect=RuntimeError("connection refused"))
        assert await provider.reasoning_levels() is None


class TestOllamaThinkValue:
    def test_level_is_sent_as_is(self):
        assert _ollama(reasoning_effort="xhigh")._think_value() == "xhigh"

    def test_off_and_on(self):
        assert _ollama(reasoning_effort="off")._think_value() is False
        assert _ollama(reasoning_effort="On")._think_value() is True

    def test_no_level(self):
        assert _ollama(supports_reasoning=True)._think_value() is True
        assert _ollama()._think_value() is None

    @pytest.mark.asyncio
    async def test_think_left_out_without_level_or_reasoning(self):
        provider = _ollama()
        provider._client.post = AsyncMock(
            return_value=MagicMock(
                json=lambda: {"message": {"content": "hi"}, "done_reason": "stop"},
                raise_for_status=lambda: None,
            )
        )
        await provider.complete([{"role": "user", "content": "hi"}])
        assert "think" not in provider._client.post.await_args.kwargs["json"]

    @pytest.mark.asyncio
    async def test_off_is_sent_even_without_supports_reasoning(self):
        provider = _ollama(reasoning_effort="off")
        provider._client.post = AsyncMock(
            return_value=MagicMock(
                json=lambda: {"message": {"content": "hi"}, "done_reason": "stop"},
                raise_for_status=lambda: None,
            )
        )
        await provider.complete([{"role": "user", "content": "hi"}])
        payload = provider._client.post.await_args.kwargs["json"]
        assert payload["think"] is False
        assert "reasoning_levels" not in payload["options"]


class TestEffortCommand:
    @pytest.mark.asyncio
    async def test_lists_levels_and_default(self):
        result = await effort_command(_agent(_ollama(show=QWEN4_SHOW)), "")
        assert not result.error and not result.changed
        assert "default (high)" in result.text
        assert "off, low, medium, high, xhigh, max" in result.text

    @pytest.mark.asyncio
    async def test_sets_level_case_insensitive_without_touching_profile(self):
        provider = _ollama(show=QWEN4_SHOW, reasoning_effort="medium")
        profile = provider.config
        agent = _agent(provider)

        result = await effort_command(agent, " XHIGH")

        assert result.changed and not result.error
        assert provider.config.extra["reasoning_effort"] == "xhigh"
        assert agent.config.provider is provider.config
        assert profile.extra["reasoning_effort"] == "medium"
        assert provider._think_value() == "xhigh"

    @pytest.mark.asyncio
    async def test_rejects_level_the_model_does_not_have(self):
        provider = _ollama(
            model="qwen3.8", show=QWEN4_SHOW | {"thinking": {"values": [False, "low"]}}
        )
        result = await effort_command(_agent(provider), "max")
        assert result.error
        assert "off, low" in result.text
        assert "reasoning_effort" not in provider.config.extra

    @pytest.mark.asyncio
    async def test_default_removes_level(self):
        provider = _ollama(show=QWEN4_SHOW, reasoning_effort="low", supports_reasoning=True)
        result = await effort_command(_agent(provider), "default")
        assert result.changed
        assert "reasoning_effort" not in provider.config.extra
        assert provider._think_value() is True
        assert "default (high)" in result.text

    @pytest.mark.asyncio
    async def test_model_without_thinking(self):
        result = await effort_command(_agent(_ollama(show=NO_THINKING_SHOW)), "low")
        assert result.error
        assert "no reasoning effort levels" in result.text

    @pytest.mark.asyncio
    async def test_unknown_levels_accept_any_level(self):
        provider = _ollama()
        provider._client.post = AsyncMock(side_effect=RuntimeError("down"))
        result = await effort_command(_agent(provider), "high")
        assert result.changed
        assert "not checked" in result.text
        assert provider.config.extra["reasoning_effort"] == "high"

    @pytest.mark.asyncio
    async def test_provider_without_effort_setting(self):
        provider = SimpleNamespace(
            config=ProviderConfig(name="anthropic", model="claude"),
            supports_reasoning_effort=False,
        )
        result = await effort_command(_agent(provider), "high")
        assert result.error
        assert "no reasoning-effort setting" in result.text

    @pytest.mark.asyncio
    async def test_openai_uses_configured_levels(self):
        from agent.providers.openai import OpenAIProvider

        provider = OpenAIProvider(
            ProviderConfig(
                name="openai",
                model="gpt-x",
                api_key="test",
                extra={"reasoning_levels": ["low", "medium", "high"]},
            )
        )
        agent = _agent(provider)
        assert (await effort_command(agent, "max")).error
        assert (await effort_command(agent, "low")).changed
        assert provider.config.extra["reasoning_effort"] == "low"


def test_reasoning_levels_is_not_forwarded_to_apis():
    from agent.providers.base import FRAMEWORK_EXTRA_KEYS

    assert "reasoning_levels" in FRAMEWORK_EXTRA_KEYS
