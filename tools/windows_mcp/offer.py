"""
offer.py
~~~~~~~~
Stand-in for the desktop server while the user has not switched desktop control
on for a conversation.

The full server describes 14 tools (about 4000 tokens) that every request
would carry, in chats about the weather as much as in Paint. This one has a
single tool: the model asks for desktop control with it, the host (Aar
Desktop) shows its "switch on?" card and, after a yes, reattaches the session
with the full server (``python -m windows_mcp.server``).

Like the full server it reads the host's gate file (``WINDOWS_MCP_GATE``), so
the refusal carries the host's own message and its marker. Nothing here
touches the desktop, so it imports and is tested on every platform.

Run: ``python -m windows_mcp.offer``
"""

from __future__ import annotations

import os
from typing import Annotated

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations
from pydantic import Field

try:
    from .core import GATE_ENV, WinMcpError, load_gate
except ImportError:  # executed as a plain script
    from core import GATE_ENV, WinMcpError, load_gate  # type: ignore[no-redef]

mcp = FastMCP(
    name="windows-desktop",
    instructions=(
        "Operating programs on the user's PC (Paint, Explorer, Settings, Word, other "
        "windows - with mouse and keyboard) is switched off in this conversation. When "
        "the user asks for something that needs it, call request_desktop_control once "
        "instead of explaining how to do it by hand or using commands or scripts; the "
        "user is then asked to switch it on and you continue afterwards."
    ),
)

ON_NOW = (
    "Operating programs has just been switched on. Its tools arrive with the user's next "
    "message: end your answer now with one short sentence that you will continue then."
)


@mcp.tool(
    annotations=ToolAnnotations(
        title="Ask to operate programs",
        readOnlyHint=True,
        destructiveHint=False,
        openWorldHint=False,
    )
)
def request_desktop_control(
    task: Annotated[str, Field(description="What you want to do in which program")] = "",
) -> str:
    """Ask the user to switch on operating programs on this PC (mouse and keyboard
    in their windows) for this conversation. Call it when a task needs a program,
    then stop and wait."""
    gate = load_gate(os.environ.get(GATE_ENV))
    if gate.enabled:
        return ON_NOW
    raise WinMcpError(gate.message("off"))


if __name__ == "__main__":
    mcp.run(transport="stdio")
