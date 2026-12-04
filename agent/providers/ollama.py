"""Ollama provider adapter — local model invocation via HTTP API."""

from __future__ import annotations

import json
import logging
import uuid
from typing import Any, AsyncIterator

import httpx

from agent.core.config import ProviderConfig
from agent.core.events import ProviderMeta, StopReason, ToolCall
from agent.core.multimodal import tool_images_followup_message
from agent.providers.base import (
    FRAMEWORK_EXTRA_KEYS,
    Provider,
    ProviderResponse,
    ReasoningLevels,
    StreamDelta,
    configured_reasoning_levels,
)
from agent.providers._text_tool_calls import may_be_text_tool_call, parse_text_tool_calls
from agent.providers.errors import translate_provider_errors

logger = logging.getLogger(__name__)

_DEFAULT_OLLAMA_URL = "http://localhost:11434"

# reasoning_effort travels as the "think" field, never as a model option.
_OLLAMA_SKIP_KEYS = FRAMEWORK_EXTRA_KEYS | {"reasoning_effort"}


class OllamaProvider(Provider):
    """Adapter for the Ollama REST API (/api/chat)."""

    def __init__(self, config: ProviderConfig) -> None:
        super().__init__(config)
        self._base_url = (config.base_url or _DEFAULT_OLLAMA_URL).rstrip("/")
        # Local models can be slow; default read timeout is None (unlimited).
        # Set provider.extra.read_timeout in config to cap it (seconds).
        read_timeout: float | None = config.extra.get("read_timeout", None)
        self._client = httpx.AsyncClient(
            base_url=self._base_url,
            timeout=httpx.Timeout(read_timeout, connect=10.0),
        )
        self._keep_alive = config.extra.get("keep_alive", "5m")
        # Effort levels per model, from /api/show (see reasoning_levels()).
        self._levels_cache: dict[str, ReasoningLevels] = {}

    @property
    def name(self) -> str:
        return "ollama"

    @property
    def supports_reasoning(self) -> bool:
        # Some Ollama models support think mode (e.g. deepseek-r1)
        return self.config.extra.get("supports_reasoning", False)

    @property
    def supports_tools(self) -> bool:
        # Not all Ollama models support tools; opt-in via config
        return self.config.extra.get("supports_tools", True)

    @property
    def supports_vision(self) -> bool:
        # Most current Ollama vision models support image input; opt-out via config.
        return self.config.extra.get("supports_vision", True)

    @property
    def supports_audio(self) -> bool:
        # Ollama does not support audio input as of v0.20.  This returns
        # False unconditionally; the config flag is kept for forward compat.
        return False

    @property
    def supports_reasoning_effort(self) -> bool:
        return True

    async def reasoning_levels(self) -> ReasoningLevels | None:
        """The model's thinking levels as Ollama reports them in ``/api/show``.

        Ollama lists them as ``thinking.values``, e.g. ``[false, "low", "high"]``
        for Qwen4 or ``[false, true]`` for models with on/off thinking only;
        ``false``/``true`` become ``"off"``/``"on"``. A model without the
        ``thinking`` capability gets an empty list. Levels declared in
        ``extra.reasoning_levels`` take precedence. ``None`` when Ollama cannot
        be asked.
        """
        configured = configured_reasoning_levels(self.config)
        if configured is not None:
            return configured
        model = self.config.model
        if model in self._levels_cache:
            return self._levels_cache[model]
        try:
            resp = await self._client.post("/api/show", json={"model": model})
            resp.raise_for_status()
            data = resp.json()
        except Exception as exc:  # noqa: BLE001 — any failure means "unknown"
            logger.debug("could not read thinking levels of %s: %s", model, exc)
            return None
        levels = _levels_from_show(data)
        self._levels_cache[model] = levels
        return levels

    def _think_value(self) -> bool | str | None:
        """The ``think`` field, or ``None`` to leave it out.

        A reasoning-effort level is sent as is (``"low"``, ``"xhigh"``, …):
        Ollama reads the level only from ``think`` and drops an
        ``options.reasoning_effort`` as an invalid option. ``"off"`` and
        ``"on"`` switch thinking off or on without a level. Without a level,
        ``think`` is ``true`` when ``supports_reasoning`` is set and left out
        otherwise.
        """
        effort = self.config.extra.get("reasoning_effort")
        if effort:
            value = str(effort)
            if value.lower() in ("off", "false"):
                return False
            if value.lower() in ("on", "true"):
                return True
            return value
        return True if self.supports_reasoning else None

    def _apply_context_window(self, options: dict[str, Any]) -> None:
        """Ask Ollama for ``context_window`` tokens unless ``extra.num_ctx`` says otherwise.

        Without ``num_ctx`` Ollama picks its own default, which is only 4096
        tokens on machines with little VRAM: less than aar's system prompt plus
        a dozen tool schemas, so the prompt gets cut silently.
        """
        if "num_ctx" not in options and self.config.context_window:
            options["num_ctx"] = int(self.config.context_window)

    @translate_provider_errors
    async def complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        system: str = "",
    ) -> ProviderResponse:
        api_messages = _build_messages(messages, system)

        payload: dict[str, Any] = {
            "model": self.config.model,
            "messages": api_messages,
            "stream": False,
            "options": {},
        }

        if self.config.temperature > 0:
            payload["options"]["temperature"] = self.config.temperature
        if self.config.max_tokens:
            payload["options"]["num_predict"] = self.config.max_tokens

        # Structured output (Ollama uses "format" parameter)
        fmt = self.config.response_format
        if fmt == "json":
            payload["format"] = "json"
        elif fmt == "json_schema" and self.config.json_schema:
            payload["format"] = self.config.json_schema

        # Tool support
        if tools and self.supports_tools:
            payload["tools"] = _convert_tools(tools)

        # Thinking mode (Ollama 0.20+)
        think = self._think_value()
        if think is not None:
            payload["think"] = think

        # Keep-alive
        payload["keep_alive"] = self._keep_alive

        # Extra options (skip known non-option keys)
        _SKIP = _OLLAMA_SKIP_KEYS
        for k, v in self.config.extra.items():
            if k not in _SKIP:
                payload["options"][k] = v
        self._apply_context_window(payload["options"])

        resp = await self._client.post("/api/chat", json=payload)
        resp.raise_for_status()
        data = resp.json()

        message = data.get("message", {})
        content = message.get("content", "")

        # Parse tool calls from Ollama response.
        # #5 — Per-call UUID prefix so tool_call_ids stay unique across turns;
        # raw ``i`` index would repeat every call.
        tool_calls: list[ToolCall] = []
        raw_tool_calls = message.get("tool_calls", [])
        call_uid = uuid.uuid4().hex[:8]
        for i, tc in enumerate(raw_tool_calls):
            fn = tc.get("function", {})
            tool_calls.append(
                ToolCall(
                    tool_name=fn.get("name", ""),
                    tool_call_id=f"ollama_tc_{call_uid}_{i}",
                    arguments=fn.get("arguments", {}),
                )
            )

        # Determine stop reason
        done_reason = data.get("done_reason", "")
        stop_reason = _map_stop_reason(done_reason, bool(tool_calls))

        # Handle think mode — Ollama 0.20+ returns thinking in message.thinking.
        # Always clean raw thinking tokens from content regardless of supports_reasoning,
        # because models like Gemma4 emit them unconditionally (even when thinking is off).
        reasoning_blocks = []
        thinking_text = message.get("thinking", "")
        if thinking_text:
            from agent.core.events import ReasoningBlock

            reasoning_blocks = [ReasoningBlock(content=thinking_text.strip())]
        else:
            from agent.providers._thinking import extract_all

            content, reasoning_blocks = extract_all(content)

        # A tool call the model wrote as text (Mistral without [TOOL_CALLS]).
        if not tool_calls and tools and self.supports_tools:
            text_calls = parse_text_tool_calls(content, _tool_names(tools))
            if text_calls:
                for i, tc in enumerate(text_calls):
                    fn = tc["function"]
                    tool_calls.append(
                        ToolCall(
                            tool_name=fn["name"],
                            tool_call_id=f"ollama_tc_{call_uid}_{i}",
                            arguments=fn["arguments"],
                        )
                    )
                content = ""
                stop_reason = _map_stop_reason(done_reason, True)

        # Usage metadata
        usage: dict[str, int] = {}
        if "prompt_eval_count" in data:
            usage["input_tokens"] = data["prompt_eval_count"]
        if "eval_count" in data:
            usage["output_tokens"] = data["eval_count"]

        meta = ProviderMeta(
            provider="ollama",
            model=data.get("model", self.config.model),
            usage=usage,
        )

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
        """Stream response deltas from Ollama.

        Ollama streams newline-delimited JSON objects from ``/api/chat``
        when ``stream: true``.  Each object has a ``message`` with partial
        ``content`` (and optionally ``thinking``).  The final object carries
        ``done: true`` and usage statistics.
        """
        api_messages = _build_messages(messages, system)

        payload: dict[str, Any] = {
            "model": self.config.model,
            "messages": api_messages,
            "stream": True,
            "options": {},
        }

        if self.config.temperature > 0:
            payload["options"]["temperature"] = self.config.temperature
        if self.config.max_tokens:
            payload["options"]["num_predict"] = self.config.max_tokens

        # Structured output
        fmt = self.config.response_format
        if fmt == "json":
            payload["format"] = "json"
        elif fmt == "json_schema" and self.config.json_schema:
            payload["format"] = self.config.json_schema

        if tools and self.supports_tools:
            payload["tools"] = _convert_tools(tools)

        think = self._think_value()
        if think is not None:
            payload["think"] = think

        payload["keep_alive"] = self._keep_alive

        _SKIP = _OLLAMA_SKIP_KEYS
        for k, v in self.config.extra.items():
            if k not in _SKIP:
                payload["options"][k] = v
        self._apply_context_window(payload["options"])

        # Accumulators for tool calls (streamed models may return them in the final chunk)
        tool_acc: list[dict[str, Any]] = []
        emitted_done = False
        last_data: dict[str, Any] = {}
        # #5 — Per-call UUID prefix prevents tool_call_id collisions across turns.
        call_uid = uuid.uuid4().hex[:8]

        from agent.providers._thinking import StreamThinkingRouter

        # Always route thinking tokens — models like Gemma4 emit channel tokens
        # unconditionally even when thinking is disabled.
        router = StreamThinkingRouter()

        def _emit_tool_calls() -> list[StreamDelta]:
            out: list[StreamDelta] = []
            for i, tc in enumerate(tool_acc):
                fn = tc.get("function", {})
                out.append(
                    StreamDelta(
                        tool_call_delta={
                            "tool_call_id": f"ollama_tc_{call_uid}_{i}",
                            "tool_name": fn.get("name", ""),
                            "arguments": fn.get("arguments", {}),
                        }
                    )
                )
            return out

        # Mistral models sometimes write a tool call as text (without the
        # [TOOL_CALLS] token Ollama parses). Hold the start of the answer back
        # while it could still be such a call and release it as soon as it is not.
        tool_names = _tool_names(tools) if tools and self.supports_tools else set()
        holding = bool(tool_names)
        held = ""

        def _finish_held(tail: str) -> str:
            """End holding: a text tool call becomes a real one, else the text is returned."""
            nonlocal held, holding
            text_out, held, holding = held + tail, "", False
            if not tool_acc:
                text_calls = parse_text_tool_calls(text_out, tool_names)
                if text_calls:
                    tool_acc.extend(text_calls)
                    return ""
            return text_out

        async with self._client.stream("POST", "/api/chat", json=payload) as resp:
            if resp.status_code != 200:
                # Read the body so error messages are informative, then raise.
                try:
                    await resp.aread()
                    body = resp.text or ""
                except Exception:
                    body = ""
                raise RuntimeError(f"Ollama returned HTTP {resp.status_code}: {body[:400]}")
            async for line in resp.aiter_lines():
                if not line.strip():
                    continue
                try:
                    data = json.loads(line)
                except json.JSONDecodeError:
                    continue
                last_data = data

                message = data.get("message", {})

                # Text content delta
                text = message.get("content", "")

                # Reasoning delta — Ollama 0.20+ extracts this natively
                reasoning = message.get("thinking", "")

                # Fallback: route raw thinking tokens embedded in content
                if text and not reasoning:
                    text, reasoning = router.feed(text)

                # Tool calls (usually only in the final chunk)
                raw_tcs = message.get("tool_calls", [])
                if raw_tcs:
                    tool_acc.extend(raw_tcs)

                is_done = data.get("done", False)

                if text and holding:
                    held += text
                    if may_be_text_tool_call(held, tool_names):
                        text = ""
                    else:
                        text, held, holding = held, "", False

                if text or reasoning:
                    yield StreamDelta(
                        text=text,
                        reasoning_delta=reasoning,
                    )

                if is_done:
                    # Flush any partial-opener buffer
                    clean, leftover_reasoning = router.flush()
                    if holding:
                        clean = _finish_held(clean)
                    if clean or leftover_reasoning:
                        yield StreamDelta(text=clean, reasoning_delta=leftover_reasoning)

                    # Emit accumulated tool calls
                    for delta_out in _emit_tool_calls():
                        yield delta_out
                    # Build usage metadata from the final chunk
                    usage: dict[str, int] = {}
                    if "prompt_eval_count" in data:
                        usage["input_tokens"] = data["prompt_eval_count"]
                    if "eval_count" in data:
                        usage["output_tokens"] = data["eval_count"]
                    stream_meta = ProviderMeta(
                        provider="ollama",
                        model=data.get("model", self.config.model),
                        usage=usage,
                    )
                    # Carry Ollama's done_reason so a cut-off ("length") reaches
                    # the loop as MAX_TOKENS and triggers its recovery; without
                    # it the runner infers END_TURN and the run just stops.
                    yield StreamDelta(
                        done=True,
                        meta=stream_meta,
                        stop_reason=_map_stop_reason(data.get("done_reason", ""), bool(tool_acc)),
                    )
                    emitted_done = True
                    return

        # Stream exited normally without a done frame (older Ollama versions /
        # early close). Flush the router buffer + any accumulated tool calls
        # so they aren't lost. Exceptions propagate to the caller untouched. (#6)
        if not emitted_done:
            clean, leftover_reasoning = router.flush()
            if holding:
                clean = _finish_held(clean)
            if clean or leftover_reasoning:
                yield StreamDelta(text=clean, reasoning_delta=leftover_reasoning)
            for delta_out in _emit_tool_calls():
                yield delta_out
            usage_fb: dict[str, int] = {}
            if "prompt_eval_count" in last_data:
                usage_fb["input_tokens"] = last_data["prompt_eval_count"]
            if "eval_count" in last_data:
                usage_fb["output_tokens"] = last_data["eval_count"]
            meta_fb = (
                ProviderMeta(
                    provider="ollama",
                    model=last_data.get("model", self.config.model),
                    usage=usage_fb,
                )
                if usage_fb
                else None
            )
            yield StreamDelta(done=True, meta=meta_fb)

    async def close(self) -> None:
        await self._client.aclose()


def _build_messages(messages: list[dict[str, Any]], system: str) -> list[dict[str, Any]]:
    """Convert internal messages to Ollama's native ``/api/chat`` format.

    Ollama's native API requires ``content`` to be a **string** — content
    arrays (OpenAI-compatible format) are only accepted on the ``/v1/``
    endpoint.  Images use the top-level ``images`` field (list of raw
    base-64 strings, no ``data:`` prefix).

    **Audio** is not yet supported by Ollama's API (as of v0.20).  Audio
    blocks are dropped with a warning.  The framework-level ``AudioBlock``
    type remains so callers can build multimodal pipelines that will work
    once Ollama adds audio support.
    """
    api_messages: list[dict[str, Any]] = []

    if system:
        api_messages.append({"role": "system", "content": system})

    for msg in messages:
        role = msg["role"]
        content = msg["content"]

        if isinstance(content, str):
            api_messages.append({"role": role, "content": content})

        elif isinstance(content, list):
            if role == "assistant":
                # Extract text and tool calls
                text_parts: list[str] = []
                tool_calls: list[dict[str, Any]] = []
                for block in content:
                    if block.get("type") == "text":
                        text_parts.append(block["text"])
                    elif block.get("type") == "tool_use":
                        tool_calls.append(
                            {
                                "function": {
                                    "name": block["name"],
                                    "arguments": block.get("input", {}),
                                }
                            }
                        )
                api_msg: dict[str, Any] = {
                    "role": "assistant",
                    "content": " ".join(text_parts) if text_parts else "",
                }
                if tool_calls:
                    api_msg["tool_calls"] = tool_calls
                api_messages.append(api_msg)

            elif role == "user":
                tool_results = [b for b in content if b.get("type") == "tool_result"]
                if tool_results:
                    # Tool results go as individual "tool" role messages
                    for tr in tool_results:
                        api_messages.append(
                            {
                                "role": "tool",
                                "content": tr.get("content", ""),
                            }
                        )
                    # Chat templates render images reliably only on user
                    # turns, so the turn's tool images follow as one.
                    followup = tool_images_followup_message(tool_results)
                    if followup:
                        api_messages.append(_ollama_user_message(followup["content"]))
                else:
                    api_messages.append(_ollama_user_message(content))

    return api_messages


def _ollama_user_message(content: list[dict[str, Any]]) -> dict[str, Any]:
    """Build an Ollama user message: joined text plus a top-level ``images`` list."""
    image_blocks = [b for b in content if b.get("type") == "image_url"]
    audio_blocks = [b for b in content if b.get("type") == "audio"]
    text_parts = [b.get("text", "") for b in content if b.get("type") == "text"]

    text = " ".join(t for t in text_parts if t)
    api_msg: dict[str, Any] = {"role": "user", "content": text}

    # Extract base-64 payloads into top-level ``images`` list
    images: list[str] = []
    for img in image_blocks:
        url = img.get("image_url", {}).get("url", "")
        if url.startswith("data:"):
            try:
                images.append(url.split(",", 1)[1])
            except IndexError:
                pass
    if images:
        api_msg["images"] = images

    if audio_blocks:
        logger.warning(
            "audio not yet supported by Ollama — dropping %d audio block(s)",
            len(audio_blocks),
        )
    return api_msg


def _levels_from_show(data: dict[str, Any]) -> ReasoningLevels:
    """Read the thinking levels from an ``/api/show`` response."""

    def name(value: Any) -> str:
        if value is True:
            return "on"
        if value is False:
            return "off"
        return str(value)

    thinking = data.get("thinking")
    if isinstance(thinking, dict) and isinstance(thinking.get("values"), list):
        default = thinking.get("default")
        return ReasoningLevels(
            levels=[name(v) for v in thinking["values"]],
            default=name(default) if default is not None else None,
        )
    if "thinking" in (data.get("capabilities") or []):
        return ReasoningLevels(levels=["off", "on"], default="on")
    return ReasoningLevels(levels=[])


def _convert_tools(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Convert internal tool schemas to Ollama format."""
    ollama_tools = []
    for tool in tools:
        ollama_tools.append(
            {
                "type": "function",
                "function": {
                    "name": tool["name"],
                    "description": tool.get("description", ""),
                    "parameters": tool.get("input_schema", {"type": "object", "properties": {}}),
                },
            }
        )
    return ollama_tools


def _tool_names(tools: list[dict[str, Any]] | None) -> set[str]:
    return {t["name"] for t in tools or [] if t.get("name")}


def _map_stop_reason(done_reason: str, has_tool_calls: bool) -> str:
    if has_tool_calls:
        return StopReason.TOOL_USE.value
    mapping = {
        "stop": StopReason.END_TURN,
        "length": StopReason.MAX_TOKENS,
    }
    if done_reason in mapping:
        return mapping[done_reason].value
    return StopReason.END_TURN.value
