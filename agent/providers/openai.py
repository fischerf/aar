"""OpenAI provider adapter (GPT-4o, o1, o3, etc.)."""

from __future__ import annotations

import json
import os
from typing import Any, AsyncIterator

from agent.core.config import ProviderConfig
from agent.core.events import ProviderMeta, StopReason, ToolCall
from agent.core.multimodal import tool_images_followup_message
from agent.providers.base import (
    FRAMEWORK_EXTRA_KEYS,
    Provider,
    ProviderResponse,
    StreamDelta,
    reasoning_fields_enabled,
    stream_stop_reason,
)
from agent.providers.errors import translate_provider_errors


def _own_server(base_url: str) -> bool:
    """True for a ``base_url`` other than OpenAI's own API (local or third-party server)."""
    base_url = base_url.strip()
    return bool(base_url) and "api.openai.com" not in base_url


class OpenAIProvider(Provider):
    """Adapter for the OpenAI Chat Completions API."""

    def __init__(self, config: ProviderConfig) -> None:
        super().__init__(config)
        try:
            import openai
        except ImportError:
            raise ImportError(
                "The 'openai' package is required. Install with: pip install aar-agent[openai]"
            )
        kwargs: dict[str, Any] = {}
        if config.api_key:
            kwargs["api_key"] = config.api_key
        elif _own_server(config.base_url) and not os.environ.get("OPENAI_API_KEY"):
            # Local servers (llama.cpp, vLLM, own engines) need no key, but the
            # SDK refuses to start without one (e.g. `aar acp --base-url …`).
            kwargs["api_key"] = "not-needed"
        if config.base_url:
            kwargs["base_url"] = config.base_url
        # Timeout: explicit `timeout` beats `read_timeout`.
        # `read_timeout=null` means no read timeout (useful for slow local models).
        if (timeout := config.extra.get("timeout")) is not None:
            kwargs["timeout"] = float(timeout)
        elif "read_timeout" in config.extra:
            rt = config.extra["read_timeout"]
            # openai.Timeout: httpx.Timeout in openai 2.x, httpx2.Timeout in 3.x
            # (an httpx.Timeout is rejected there).
            kwargs["timeout"] = openai.Timeout(
                None if rt is None else float(rt),
                connect=10.0,
            )
        self._client = openai.AsyncOpenAI(**kwargs)

    @property
    def name(self) -> str:
        return "openai"

    @property
    def supports_reasoning(self) -> bool:
        # o1/o3/o4 models: reasoning tokens are encrypted and never exposed — skip extraction.
        # For OpenAI-compat endpoints (Qwen3-direct, OpenRouter, etc.) set
        # extra={"supports_reasoning": true} to enable tag/field extraction.
        if "supports_reasoning" in self.config.extra:
            return bool(self.config.extra["supports_reasoning"])
        return False

    @property
    def reads_reasoning_fields(self) -> bool:
        """``reasoning_content`` / ``reasoning`` in responses become reasoning.

        On unless ``extra.supports_reasoning`` is ``false`` — so a local server
        works without a profile (e.g. ``aar acp --provider openai --base-url …``).
        """
        return reasoning_fields_enabled(self.config)

    @property
    def sends_reasoning(self) -> bool:
        # OpenAI-compat servers with visible reasoning (llama.cpp, vLLM, custom
        # engines) take it back as `reasoning_content`, so the prompt matches
        # their KV cache; `extra.reasoning_history` picks which of it (all /
        # current turn / none). Only reasoning the server sent exists in the
        # history. Without `supports_reasoning` in the profile it is on for
        # every endpoint except OpenAI's own API, which never returns reasoning
        # and rejects unknown message fields (a session switched over with
        # /model may still hold reasoning from a local server).
        if self.reasoning_history == "none":
            return False
        if "supports_reasoning" in self.config.extra:
            return self.supports_reasoning
        return _own_server(self.config.base_url)

    @property
    def supports_reasoning_effort(self) -> bool:
        # extra.reasoning_effort is forwarded as the API's reasoning_effort
        # parameter. Its levels differ per model; declare them in
        # extra.reasoning_levels to have /effort check them.
        return True

    @property
    def supports_structured_output(self) -> bool:
        return True

    @property
    def supports_vision(self) -> bool:
        # GPT-4o, GPT-4-vision, and similar models support image input.
        # Override via extra={"supports_vision": True/False}.
        if "supports_vision" in self.config.extra:
            return bool(self.config.extra["supports_vision"])
        model = self.config.model.lower()
        return (
            "vision" in model
            or "4o" in model
            or model.startswith("gpt-4")
            or model.startswith("o1")
            or model.startswith("o3")
        )

    @translate_provider_errors
    async def complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        system: str = "",
    ) -> ProviderResponse:
        # Build the message list with system prompt prepended
        api_messages = _build_messages(messages, system)

        kwargs: dict[str, Any] = {
            "model": self.config.model,
            "messages": api_messages,
        }

        # Convert tool schemas to OpenAI function-calling format
        if tools:
            kwargs["tools"] = _convert_tools(tools)

        if self.config.max_tokens:
            kwargs["max_tokens"] = self.config.max_tokens
        if self.config.temperature > 0:
            kwargs["temperature"] = self.config.temperature

        # Structured output
        fmt = self.config.response_format
        if fmt == "json":
            kwargs["response_format"] = {"type": "json_object"}
        elif fmt == "json_schema" and self.config.json_schema:
            kwargs["response_format"] = {
                "type": "json_schema",
                "json_schema": self.config.json_schema,
            }

        kwargs.update({k: v for k, v in self.config.extra.items() if k not in FRAMEWORK_EXTRA_KEYS})

        response = await self._client.chat.completions.create(**kwargs)

        choice = response.choices[0]
        message = choice.message

        # Parse tool calls
        tool_calls: list[ToolCall] = []
        if message.tool_calls:
            for tc in message.tool_calls:
                try:
                    arguments = json.loads(tc.function.arguments)
                except (json.JSONDecodeError, TypeError):
                    arguments = {"raw": tc.function.arguments}
                tool_calls.append(
                    ToolCall(
                        tool_name=tc.function.name,
                        tool_call_id=tc.id,
                        arguments=arguments,
                    )
                )

        stop_reason = _map_stop_reason(choice.finish_reason)

        # Build usage metadata
        usage: dict[str, int] = {}
        if response.usage:
            usage = {
                "input_tokens": response.usage.prompt_tokens,
                "output_tokens": response.usage.completion_tokens,
                "total_tokens": response.usage.total_tokens,
            }

        meta = ProviderMeta(
            provider="openai",
            model=response.model,
            usage=usage,
            request_id=response.id or "",
        )

        content = message.content or ""
        reasoning_blocks: list = []
        if self.reads_reasoning_fields:
            from agent.providers._thinking import extract_reasoning_content

            # OpenRouter/OpenAI-compat structured fields
            reasoning_blocks = extract_reasoning_content(message)
        if not reasoning_blocks and self.supports_reasoning:
            from agent.providers._thinking import extract_all

            # Fall back to extracting raw think tags / channel tokens from content
            content, reasoning_blocks = extract_all(content)

        return ProviderResponse(
            content=content,
            tool_calls=tool_calls,
            stop_reason=stop_reason,
            reasoning=reasoning_blocks,
            meta=meta,
        )

    @translate_provider_errors
    async def stream(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        system: str = "",
    ) -> AsyncIterator[StreamDelta]:
        """Stream response deltas using the OpenAI SDK's streaming API."""
        api_messages = _build_messages(messages, system)

        kwargs: dict[str, Any] = {
            "model": self.config.model,
            "messages": api_messages,
            "stream": True,
            "stream_options": {"include_usage": True},
        }

        if tools:
            kwargs["tools"] = _convert_tools(tools)
        if self.config.max_tokens:
            kwargs["max_tokens"] = self.config.max_tokens
        if self.config.temperature > 0:
            kwargs["temperature"] = self.config.temperature

        # Structured output
        fmt = self.config.response_format
        if fmt == "json":
            kwargs["response_format"] = {"type": "json_object"}
        elif fmt == "json_schema" and self.config.json_schema:
            kwargs["response_format"] = {
                "type": "json_schema",
                "json_schema": self.config.json_schema,
            }

        kwargs.update({k: v for k, v in self.config.extra.items() if k not in FRAMEWORK_EXTRA_KEYS})

        # Accumulators for tool call fragments
        tool_acc: dict[int, dict[str, str]] = {}
        stream_usage: dict[str, int] = {}
        finish_reason = ""
        emitted_tools = False

        from agent.providers._thinking import StreamThinkingRouter, stream_reasoning_delta

        router = StreamThinkingRouter() if self.supports_reasoning else None

        stream_resp = await self._client.chat.completions.create(**kwargs)

        async for chunk in stream_resp:
            # Capture usage from the final chunk (when stream_options.include_usage=True)
            if hasattr(chunk, "usage") and chunk.usage:
                stream_usage = {
                    "input_tokens": chunk.usage.prompt_tokens or 0,
                    "output_tokens": chunk.usage.completion_tokens or 0,
                    "total_tokens": chunk.usage.total_tokens or 0,
                }

            if not chunk.choices:
                continue

            choice = chunk.choices[0]
            delta = choice.delta

            # Text delta — route through thinking router when enabled
            text = delta.content or "" if delta else ""
            reasoning_delta = ""
            if text and router:
                text, reasoning_delta = router.feed(text)
            if self.reads_reasoning_fields:
                # Reasoning streamed in a separate field (reasoning_content / reasoning)
                reasoning_delta += stream_reasoning_delta(delta)
            if text or reasoning_delta:
                yield StreamDelta(text=text, reasoning_delta=reasoning_delta)

            # Tool call argument fragments
            if delta and delta.tool_calls:
                for tc_delta in delta.tool_calls:
                    idx = tc_delta.index
                    if idx not in tool_acc:
                        tool_acc[idx] = {"id": "", "name": "", "arguments": ""}
                    if tc_delta.id:
                        tool_acc[idx]["id"] = tc_delta.id
                    if tc_delta.function and tc_delta.function.name:
                        tool_acc[idx]["name"] = tc_delta.function.name
                    if tc_delta.function and tc_delta.function.arguments:
                        tool_acc[idx]["arguments"] += tc_delta.function.arguments

            # Finish — emit accumulated tool calls EXACTLY ONCE. Some OpenAI-
            # compatible backends (e.g. Azure) send an extra usage-only chunk
            # after finish_reason that would otherwise re-trigger emission. (#6)
            if choice.finish_reason and not emitted_tools:
                emitted_tools = True
                finish_reason = choice.finish_reason
                if router:
                    clean, leftover = router.flush()
                    if clean or leftover:
                        yield StreamDelta(text=clean, reasoning_delta=leftover)
                for acc in tool_acc.values():
                    try:
                        parsed_args = json.loads(acc["arguments"] or "{}")
                    except (json.JSONDecodeError, TypeError):
                        parsed_args = {"raw": acc["arguments"]}
                    yield StreamDelta(
                        tool_call_delta={
                            "tool_call_id": acc["id"],
                            "tool_name": acc["name"],
                            "arguments": parsed_args,
                        }
                    )

        # If the stream ended without a finish_reason (connection drop, server
        # cut), flush whatever we accumulated so the consumer doesn't lose
        # tool calls or buffered router text. (#6)
        if not emitted_tools:
            if router:
                clean, leftover = router.flush()
                if clean or leftover:
                    yield StreamDelta(text=clean, reasoning_delta=leftover)
            for acc in tool_acc.values():
                try:
                    parsed_args = json.loads(acc["arguments"] or "{}")
                except (json.JSONDecodeError, TypeError):
                    parsed_args = {"raw": acc["arguments"]}
                yield StreamDelta(
                    tool_call_delta={
                        "tool_call_id": acc["id"],
                        "tool_name": acc["name"],
                        "arguments": parsed_args,
                    }
                )

        # Build meta from captured usage (arrives after finish_reason)
        stream_meta: ProviderMeta | None = None
        if stream_usage:
            stream_meta = ProviderMeta(
                provider="openai",
                model=self.config.model,
                usage=stream_usage,
            )
        # Carry a cut-off ("length") or a refusal to the loop; without it the
        # runner infers END_TURN and the max_tokens recovery never runs.
        yield StreamDelta(
            done=True,
            meta=stream_meta,
            stop_reason=stream_stop_reason(_map_stop_reason(finish_reason), bool(tool_acc)),
        )


def _build_messages(messages: list[dict[str, Any]], system: str) -> list[dict[str, Any]]:
    """Convert internal messages to OpenAI Chat Completions format.

    Multimodal user messages (those whose ``content`` is a list of blocks)
    are forwarded as a content array so that ``image_url`` blocks reach the
    model intact.  A list that contains only a single text block is unwrapped
    back to a plain string to keep the wire format clean for text-only turns.
    """
    api_messages: list[dict[str, Any]] = []

    if system:
        api_messages.append({"role": "system", "content": system})

    for msg in messages:
        role = msg["role"]
        content = msg["content"]

        if isinstance(content, str):
            api_messages.append(_with_reasoning({"role": role, "content": content}, msg))
        elif isinstance(content, list):
            # Handle structured content blocks
            if role == "assistant":
                api_msg = _convert_assistant_blocks(content)
                api_messages.append(_with_reasoning(api_msg, msg))
            elif role == "user":
                # Separate tool-result blocks from regular content blocks.
                tool_results = [b for b in content if b.get("type") == "tool_result"]
                if tool_results:
                    for tr in tool_results:
                        api_messages.append(
                            {
                                "role": "tool",
                                "tool_call_id": tr["tool_use_id"],
                                "content": tr.get("content", ""),
                            }
                        )
                    # Tool messages cannot carry images: send them in a user
                    # message right after the turn's tool messages.
                    followup = tool_images_followup_message(tool_results)
                    if followup:
                        api_messages.append(followup)
                else:
                    # Build an OpenAI-compatible content array, preserving
                    # image_url blocks alongside text blocks.
                    oai_parts: list[dict[str, Any]] = []
                    for b in content:
                        btype = b.get("type")
                        if btype == "text":
                            oai_parts.append({"type": "text", "text": b["text"]})
                        elif btype == "image_url":
                            # Already in the correct OpenAI format; pass through.
                            oai_parts.append(b)
                        # Unknown block types are silently dropped.

                    if not oai_parts:
                        continue

                    # Unwrap single-text-block lists to a plain string for
                    # cleaner serialization when there are no images.
                    if len(oai_parts) == 1 and oai_parts[0].get("type") == "text":
                        api_messages.append({"role": "user", "content": oai_parts[0]["text"]})
                    else:
                        api_messages.append({"role": "user", "content": oai_parts})

    return api_messages


def _with_reasoning(api_msg: dict[str, Any], msg: dict[str, Any]) -> dict[str, Any]:
    """Copy ``reasoning_content`` of an assistant message into the wire message.

    The key is only present when the loop built the history with
    ``include_reasoning`` (see ``Provider.sends_reasoning``).
    """
    reasoning = msg.get("reasoning_content")
    if msg.get("role") == "assistant" and isinstance(reasoning, str) and reasoning:
        api_msg["reasoning_content"] = reasoning
    return api_msg


def _convert_assistant_blocks(blocks: list[dict[str, Any]]) -> dict[str, Any]:
    """Convert internal assistant content blocks to OpenAI format."""
    text_parts: list[str] = []
    tool_calls: list[dict[str, Any]] = []

    for block in blocks:
        if block.get("type") == "text":
            text_parts.append(block["text"])
        elif block.get("type") == "tool_use":
            tool_calls.append(
                {
                    "id": block["id"],
                    "type": "function",
                    "function": {
                        "name": block["name"],
                        "arguments": json.dumps(block.get("input", {})),
                    },
                }
            )

    msg: dict[str, Any] = {"role": "assistant"}
    msg["content"] = " ".join(text_parts) if text_parts else None
    if tool_calls:
        msg["tool_calls"] = tool_calls
    return msg


def _convert_tools(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Convert internal tool schemas to OpenAI function-calling format."""
    openai_tools = []
    for tool in tools:
        openai_tools.append(
            {
                "type": "function",
                "function": {
                    "name": tool["name"],
                    "description": tool.get("description", ""),
                    "parameters": tool.get("input_schema", {"type": "object", "properties": {}}),
                },
            }
        )
    return openai_tools


def _map_stop_reason(reason: str | None) -> str:
    """Translate an OpenAI ``finish_reason`` to an internal :class:`StopReason`.

    Unknown values fall back to ``end_turn`` rather than being passed through —
    a raw provider string is not a valid ``StopReason``.
    """
    mapping = {
        "stop": StopReason.END_TURN,
        "tool_calls": StopReason.TOOL_USE,
        "length": StopReason.MAX_TOKENS,
        # The moderation layer blocked the completion — terminal, like a
        # Claude refusal. Retrying the same prompt cannot succeed.
        "content_filter": StopReason.REFUSAL,
    }
    if reason and reason in mapping:
        return mapping[reason].value
    return StopReason.END_TURN.value
