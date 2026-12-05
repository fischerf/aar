"""MCP (Model Context Protocol) bridge — exposes external MCP server tools
as native agent tools.

Each MCP server gets its own MCPClient (one dedicated connection per server,
as the MCP spec requires). MCPBridge manages all clients and registers their
tools into a ToolRegistry. The core loop sees them as ordinary ToolSpec entries
and calls them the same way it calls built-in tools.

Transports supported:
  - ``stdio`` — local subprocess via stdin/stdout (zero network overhead)
  - ``http``  — remote server via Streamable HTTP (HTTP POST + optional SSE)

Installation::

    pip install "aar-agent[mcp]"   # pulls in the official `mcp` SDK

Usage::

    import asyncio
    from agent.extensions.mcp import MCPBridge, MCPServerConfig
    from agent.tools.registry import ToolRegistry

    registry = ToolRegistry()
    servers = [
        MCPServerConfig(
            name="fs",
            transport="stdio",
            command="npx",
            args=["-y", "@modelcontextprotocol/server-filesystem", "/tmp"],
        ),
        MCPServerConfig(
            name="myapi",
            transport="http",
            url="https://myserver.example.com/mcp",
            headers={"Authorization": "Bearer sk-..."},
        ),
    ]

    async def main():
        async with MCPBridge(servers) as bridge:
            n = await bridge.register_all(registry)
            print(f"Registered {n} MCP tools")
            # registry now contains all remote tools — pass it to ToolExecutor as normal

    asyncio.run(main())
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
from contextlib import AsyncExitStack
from typing import Any

from pydantic import BaseModel, Field

from agent.core.events import ImageURLBlock
from agent.core.multimodal import base64_size, format_size, image_block_from_base64
from agent.tools.registry import ToolRegistry
from agent.tools.schema import SideEffect, ToolOutput, ToolSpec

logger = logging.getLogger(__name__)

# Server instructions go into every system prompt; keep a misbehaving server
# from flooding the context.
_MAX_INSTRUCTIONS = 2000

# Language-model credentials in aar's own environment (read by the providers or
# their SDKs). Stdio servers inherit the environment, so a third-party server
# (npm @latest, a user's program) would receive them; a server that really needs
# one gets it through its own ``env``.
_PROVIDER_SECRET_ENV = frozenset(
    {
        "ANTHROPIC_API_KEY",
        "ANTHROPIC_AUTH_TOKEN",
        "OPENAI_API_KEY",
        "GEMINI_API_KEY",
        "GENERIC_API_KEY",
    }
)


def server_env(extra: dict[str, str]) -> dict[str, str]:
    """Environment of a stdio MCP server: aar's own without provider secrets, plus *extra*."""
    import os

    base = {k: v for k, v in os.environ.items() if k.upper() not in _PROVIDER_SECRET_ENV}
    return {**base, **extra}


class MCPToolError(RuntimeError):
    """An MCP server reported that a tool call failed (``isError`` result)."""


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------


class MCPServerConfig(BaseModel):
    """Configuration for a single MCP server connection."""

    name: str
    """Logical name for this server. Used as a tool prefix when prefix_tools=True."""

    transport: str = "stdio"
    """Transport type: ``"stdio"`` or ``"http"``."""

    # STDIO fields
    command: str = ""
    """Executable to launch (e.g. ``"python"``, ``"npx"``, ``"uvx"``). Required for stdio."""
    args: list[str] = Field(default_factory=list)
    """Command-line arguments passed to the subprocess."""
    env: dict[str, str] = Field(default_factory=dict)
    """Extra environment variables merged into the subprocess environment."""

    # HTTP fields
    url: str = ""
    """Server URL for HTTP transport (e.g. ``"https://myserver.example.com/mcp"``)."""
    headers: dict[str, str] = Field(default_factory=dict)
    """HTTP headers included in every request (e.g. ``Authorization``)."""

    prefix_tools: bool = False
    """Prefix every tool name with ``"{name}__"`` to avoid collisions between servers."""


# ---------------------------------------------------------------------------
# Single-server client
# ---------------------------------------------------------------------------


class MCPClient:
    """Manages a single dedicated connection to one MCP server.

    The underlying transport (``stdio_client`` / ``streamablehttp_client``) is
    opened inside a dedicated background task. This guarantees that the anyio
    cancel scopes those clients create are always *entered and exited in the
    same task* — even when ``__aenter__`` and ``__aexit__`` happen to be
    called from different :class:`asyncio.Task` instances (a common pattern
    in long-lived ACP servers, where ``session/new`` and ``session/close``
    are dispatched on different handler tasks).

    Without this indirection, exiting an ``stdio_client`` from a different
    task than the one that opened it raises::

        RuntimeError: Attempted to exit cancel scope in a different task
                      than it was entered in

    Use as an async context manager::

        async with MCPClient(config) as client:
            specs = await client.list_tools()
            output = await client.call_tool("my_tool", {"arg": "value"})
    """

    def __init__(self, config: MCPServerConfig) -> None:
        self.config = config
        self._session: Any = None
        # ``instructions`` from the server's InitializeResult (MCP: hosts may put
        # them in the system prompt); attached to the tools as a prompt guideline.
        self.instructions = ""
        # Lifetime plumbing — created in ``__aenter__``, cleared in ``__aexit__``.
        self._stop_event: asyncio.Event | None = None
        self._ready: asyncio.Future[Any] | None = None
        self._lifetime_task: asyncio.Task[None] | None = None

    async def __aenter__(self) -> MCPClient:
        _require_mcp()

        loop = asyncio.get_running_loop()
        self._stop_event = asyncio.Event()
        self._ready = loop.create_future()
        self._lifetime_task = asyncio.create_task(
            self._run_lifetime(),
            name=f"mcp-client-{self.config.name}",
        )

        try:
            self._session = await self._ready
        except BaseException:
            # Startup failed, or our caller was cancelled before connect
            # completed. Signal the lifetime task to unwind in its own task
            # context (so anyio cancel scopes close cleanly) and propagate.
            self._stop_event.set()
            task = self._lifetime_task
            if task is not None and not task.done():
                try:
                    # ``shield`` lets the lifetime task finish cleanup even
                    # if we ourselves are being cancelled. The outer await
                    # may still raise CancelledError immediately; that's
                    # fine — the shielded task runs to completion in the
                    # background.
                    await asyncio.shield(task)
                except BaseException:
                    pass
            raise
        return self

    async def __aexit__(self, *args: Any) -> None:
        stop_event = self._stop_event
        lifetime_task = self._lifetime_task

        if stop_event is not None:
            stop_event.set()

        if lifetime_task is not None:
            try:
                await lifetime_task
            except asyncio.CancelledError:
                # Lifetime task was cancelled internally; cleanup still ran
                # inside its own task, so we're safe to swallow this.
                pass
            except BaseException as exc:  # noqa: BLE001 — log + continue cleanup
                logger.warning(
                    "MCP lifetime task for %r errored on close: %s",
                    self.config.name,
                    exc,
                )

        self._session = None
        self._stop_event = None
        self._lifetime_task = None
        self._ready = None
        logger.info("Disconnected from MCP server %r", self.config.name)

    async def _run_lifetime(self) -> None:
        """Dedicated task that owns the transport's full lifecycle.

        Opens the transport + ClientSession inside an :class:`AsyncExitStack`,
        publishes the live session via ``self._ready``, parks on the stop
        event, and then unwinds the stack in this same task. anyio cancel
        scopes from ``stdio_client`` / ``streamablehttp_client`` are
        therefore always exited in the task that entered them.
        """
        from mcp import ClientSession

        assert self._ready is not None and self._stop_event is not None
        ready = self._ready
        stop_event = self._stop_event

        try:
            async with AsyncExitStack() as stack:
                if self.config.transport == "stdio":
                    read, write = await self._open_stdio(stack)
                elif self.config.transport == "http":
                    read, write = await self._open_http(stack)
                else:
                    raise ValueError(
                        f"Unknown MCP transport: {self.config.transport!r}. Use 'stdio' or 'http'."
                    )

                session = await stack.enter_async_context(ClientSession(read, write))
                init = await session.initialize()
                self.instructions = str(getattr(init, "instructions", None) or "").strip()
                logger.info(
                    "Connected to MCP server %r (%s)",
                    self.config.name,
                    self.config.transport,
                )

                if not ready.done():
                    ready.set_result(session)

                # Park here until ``__aexit__`` (or cancellation) wakes us.
                await stop_event.wait()
        except BaseException as exc:
            if not ready.done():
                # Surface startup errors to ``__aenter__`` without re-raising
                # here — the awaiter will re-raise on our behalf.
                ready.set_exception(exc)
                return
            # Already running — let ``__aexit__``'s await observe the error.
            raise

    async def _open_stdio(self, stack: AsyncExitStack) -> tuple[Any, Any]:
        from mcp import StdioServerParameters
        from mcp.client.stdio import stdio_client

        if not self.config.command:
            raise ValueError(
                f"MCP server {self.config.name!r}: 'command' is required for stdio transport"
            )
        params = StdioServerParameters(
            command=self.config.command,
            args=self.config.args,
            env=server_env(self.config.env),
        )
        read, write = await stack.enter_async_context(stdio_client(params))
        return read, write

    async def _open_http(self, stack: AsyncExitStack) -> tuple[Any, Any]:
        if not self.config.url:
            raise ValueError(
                f"MCP server {self.config.name!r}: 'url' is required for http transport"
            )
        try:
            from mcp.client.streamable_http import streamablehttp_client
        except ImportError:
            # Older SDK versions used a different module path
            from mcp.client.http import streamablehttp_client  # type: ignore[no-redef]

        read, write, _ = await stack.enter_async_context(
            streamablehttp_client(self.config.url, headers=self.config.headers or None)
        )
        return read, write

    async def list_tools(self) -> list[ToolSpec]:
        """Discover available tools from this server and return them as ToolSpecs."""
        self._assert_connected()
        response = await self._session.list_tools()
        guidelines = (
            [f"MCP server {self.config.name!r}: {self.instructions[:_MAX_INSTRUCTIONS]}"]
            if self.instructions
            else []
        )
        specs = []
        for tool in response.tools:
            local_name = (
                f"{self.config.name}__{tool.name}" if self.config.prefix_tools else tool.name
            )
            spec = ToolSpec(
                name=local_name,
                description=tool.description or "",
                input_schema=tool.inputSchema or {"type": "object", "properties": {}},
                side_effects=_side_effects_for(tool),
                handler=_make_tool_handler(self, tool.name),
                prompt_guidelines=list(guidelines),
            )
            specs.append(spec)
            logger.debug("Discovered MCP tool %r from server %r", local_name, self.config.name)
        return specs

    async def call_tool(self, mcp_tool_name: str, arguments: dict[str, Any]) -> str | ToolOutput:
        """Call a named tool on the MCP server and return its output.

        Returns a string, or a :class:`ToolOutput` when the result contains
        images (``ImageContent`` or an image blob resource): its text keeps an
        ``[image: ...]`` placeholder per image and its images carry the data,
        which the agent passes to vision models.

        Raises :class:`MCPToolError` (carrying the server's message) when the
        server marks the result ``isError``, so the executor reports a failed
        tool call instead of an ordinary result.
        """
        self._assert_connected()
        result = await self._session.call_tool(mcp_tool_name, arguments)
        output = _content_to_output(result.content)
        if getattr(result, "isError", False) is True:
            raise MCPToolError(str(output) or f"MCP tool {mcp_tool_name!r} failed")
        return output

    def _assert_connected(self) -> None:
        if self._session is None:
            raise RuntimeError("MCPClient is not connected. Use it as an async context manager.")


# ---------------------------------------------------------------------------
# Multi-server bridge
# ---------------------------------------------------------------------------


class MCPBridge:
    """Manages connections to multiple MCP servers and registers all their tools.

    Usage::

        async with MCPBridge(configs) as bridge:
            count = await bridge.register_all(registry)
    """

    def __init__(self, configs: list[MCPServerConfig], *, skip_failed: bool = False) -> None:
        """*skip_failed*: a server that cannot start or cannot list its tools is
        skipped (and recorded in :attr:`failures`) instead of failing the whole
        bridge — so one broken user-configured server does not take the working
        ones down with it. A tool whose name is already taken is registered as
        ``<server>__<tool>`` instead."""
        self._configs = configs
        self._clients: list[MCPClient] = []
        self._exit_stack = AsyncExitStack()
        self._skip_failed = skip_failed
        #: ``(server name, reason)`` for everything *skip_failed* skipped.
        self.failures: list[tuple[str, str]] = []

    def _skip(self, server: str, reason: str) -> None:
        logger.warning("MCP server %r skipped: %s", server, reason)
        self.failures.append((server, reason))

    async def __aenter__(self) -> MCPBridge:
        for cfg in self._configs:
            try:
                client = await self._exit_stack.enter_async_context(MCPClient(cfg))
            except Exception as exc:
                if not self._skip_failed:
                    raise
                self._skip(cfg.name, f"could not start: {exc or type(exc).__name__}")
                continue
            self._clients.append(client)
        return self

    async def __aexit__(self, *args: Any) -> None:
        await self._exit_stack.aclose()
        self._clients.clear()

    async def register_all(self, registry: ToolRegistry) -> int:
        """Discover tools from all servers and register them into *registry*.

        Returns the total number of tools registered. Raises ``ValueError`` on
        name collisions (unless *skip_failed*) — set ``prefix_tools=True`` on the
        conflicting server to namespace its tools.
        """
        count = 0
        for client in self._clients:
            try:
                specs = await client.list_tools()
            except Exception as exc:
                if not self._skip_failed:
                    raise
                self._skip(client.config.name, f"could not list tools: {exc or type(exc).__name__}")
                continue
            for spec in specs:
                if spec.name in registry and self._skip_failed:
                    # Different servers often share tool names ("screenshot",
                    # "click"): keep the tool under "<server>__<name>".
                    prefixed = f"{client.config.name}__{spec.name}"
                    if prefixed in registry:
                        self._skip(client.config.name, f"tool {spec.name!r} already exists")
                        continue
                    logger.info(
                        "MCP tool %r of server %r renamed to %r (name already taken)",
                        spec.name,
                        client.config.name,
                        prefixed,
                    )
                    spec = spec.model_copy(update={"name": prefixed})
                if spec.name in registry:
                    raise ValueError(
                        f"MCP tool name collision: {spec.name!r} already exists in the "
                        f"registry. Set prefix_tools=True on server "
                        f"{client.config.name!r} to namespace its tools."
                    )
                registry.add(spec)
                count += 1
                logger.info(
                    "Registered MCP tool %r from server %r",
                    spec.name,
                    client.config.name,
                )
        return count

    @property
    def clients(self) -> list[MCPClient]:
        """The active MCPClient instances (one per configured server)."""
        return list(self._clients)


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def load_mcp_config(path: str) -> list[MCPServerConfig]:
    """Load MCP server configs from a JSON file.

    Accepts either ``{"servers": [...]}`` or a bare ``[...]`` array.
    Each element is validated against :class:`MCPServerConfig`.
    """
    from pathlib import Path as _Path

    data = json.loads(_Path(path).read_text(encoding="utf-8"))
    servers_data = data.get("servers", data) if isinstance(data, dict) else data
    if not isinstance(servers_data, list):
        raise ValueError(
            f"Expected a JSON object with a 'servers' array or a bare array, "
            f"got {type(data).__name__}"
        )
    return [MCPServerConfig.model_validate(s) for s in servers_data]


def _require_mcp() -> None:
    try:
        import mcp  # noqa: F401
    except ImportError as exc:
        # Distinguish "mcp itself is not installed" from "mcp is installed but
        # one of its transitive imports is broken" (e.g. a stale 'attrs' in
        # site-packages). The latter case used to be misreported as "install
        # 'aar-agent[mcp]'", which sent users down the wrong path.
        missing = getattr(exc, "name", None)
        if missing == "mcp":
            raise ImportError(
                "The 'mcp' package is required for MCP support. "
                "Install it with: pip install 'aar-agent[mcp]'"
            ) from exc
        raise ImportError(
            f"MCP support failed to load: {exc.__class__.__name__}: {exc}. "
            "The 'mcp' package appears to be installed but one of its "
            "dependencies is missing or broken. Try: "
            "pip install -U 'aar-agent[mcp]'"
        ) from exc


def _side_effects_for(tool: Any) -> list[SideEffect]:
    """Map MCP tool annotations onto aar side effects.

    Every MCP tool is ``EXTERNAL``. A tool whose server *explicitly* declares
    that it changes things — ``readOnlyHint=False``, or ``destructiveHint=True``
    without ``readOnlyHint=True`` — also gets ``EXECUTE``, so the safety policy
    asks for approval in review mode (``require_approval_for_execute``) and
    denies it in read-only mode. Unannotated tools keep the previous behaviour.
    """
    annotations = getattr(tool, "annotations", None)
    read_only = getattr(annotations, "readOnlyHint", None)
    destructive = getattr(annotations, "destructiveHint", None)
    if read_only is False or (destructive is True and read_only is not True):
        return [SideEffect.EXTERNAL, SideEffect.EXECUTE]
    return [SideEffect.EXTERNAL]


def _make_tool_handler(client: MCPClient, mcp_tool_name: str):
    """Return an async handler that delegates to the MCP server."""

    async def handler(**kwargs: Any) -> str | ToolOutput:
        return await client.call_tool(mcp_tool_name, kwargs)

    handler.__name__ = mcp_tool_name
    return handler


def _content_to_str(content: list[Any]) -> str:
    """Serialize MCP response content blocks to a plain string.

    Handles TextContent, ImageContent, and EmbeddedResource blocks.
    Unknown block types fall back to ``str()``.
    """
    parts = []
    for block in content:
        if hasattr(block, "text") and not hasattr(block, "resource"):
            # TextContent
            parts.append(block.text)
        elif hasattr(block, "data") and hasattr(block, "mimeType"):
            # ImageContent
            parts.append(f"[image: {block.mimeType}]")
        elif hasattr(block, "resource"):
            # EmbeddedResource
            resource = block.resource
            if hasattr(resource, "text"):
                parts.append(resource.text)
            elif hasattr(resource, "blob"):
                parts.append(f"[blob resource: {getattr(resource, 'uri', 'unknown')}]")
            else:
                dumped = resource.model_dump() if hasattr(resource, "model_dump") else str(resource)
                parts.append(json.dumps(dumped))
        else:
            parts.append(str(block))
    return "\n".join(parts)


def _content_to_output(content: list[Any]) -> str | ToolOutput:
    """Like :func:`_content_to_str`, but keep image data for vision models.

    Returns a plain string when the result has no images. Otherwise each image
    becomes an ``[image: <mime>, <size>]`` placeholder in the text plus an
    entry in ``ToolOutput.images``.
    """
    parts: list[str] = []
    images: list[ImageURLBlock] = []
    for block in content:
        image = _image_of(block)
        if image is None:
            parts.append(_content_to_str([block]))
            continue
        mime, data = image
        parts.append(f"[image: {mime}, {format_size(base64_size(data))}]")
        images.append(image_block_from_base64(data, mime))
    text = "\n".join(parts)
    return ToolOutput(text=text, images=images) if images else text


def _image_of(block: Any) -> tuple[str, str] | None:
    """Return ``(mime, base64)`` for an ``ImageContent`` or image blob resource."""
    if hasattr(block, "resource"):
        resource = block.resource
        mime = getattr(resource, "mimeType", None)
        blob = getattr(resource, "blob", None)
        if isinstance(mime, str) and mime.startswith("image/") and blob:
            return mime, _as_base64(blob)
        return None
    if hasattr(block, "data") and hasattr(block, "mimeType"):
        mime, data = block.mimeType, block.data
        if isinstance(mime, str) and data:
            return mime, _as_base64(data)
    return None


def _as_base64(data: str | bytes) -> str:
    # MCP sends base64 text; tolerate raw bytes from non-conforming servers.
    if isinstance(data, (bytes, bytearray)):
        return base64.b64encode(bytes(data)).decode("ascii")
    return data
