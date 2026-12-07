"""Terminal display: text from tools/model is shown verbatim, reasoning once."""

from __future__ import annotations

import io

import pytest
from rich.console import Console

from agent.core.events import ReasoningBlock, StreamChunk, ToolCall, ToolResult
from agent.transports.tui_utils.formatting import _format_approval_args, _format_args

CODE = "return (s[mid - 1] + s[mid]) / 2  # [bold]x[/]"


def _render(markup: str) -> str:
    buf = io.StringIO()
    Console(file=buf, width=200, color_system=None).print(markup)
    return buf.getvalue()


@pytest.mark.parametrize("verbose", [False, True])
def test_format_args_shows_brackets_verbatim(verbose):
    out = _render(_format_args({"command": CODE, "path": "/a/[x]/b"}, verbose=verbose))
    assert CODE in out
    assert "/a/[x]/b" in out


def test_approval_args_show_brackets_verbatim():
    # The approval prompt must show exactly what will run.
    out = _render(_format_approval_args({"command": "rm -rf [important] && echo [/]"}))
    assert "rm -rf [important] && echo [/]" in out


@pytest.fixture
def cli_output(monkeypatch):
    from agent.transports import cli

    buf = io.StringIO()
    monkeypatch.setattr(cli, "console", Console(file=buf, width=200, color_system=None))
    return cli, buf


def test_cli_tool_result_and_args_verbatim(cli_output):
    cli, buf = cli_output
    handler = cli._make_event_handler(verbose=True)
    handler(ToolCall(tool_name="bash", tool_call_id="t1", arguments={"command": CODE}))
    handler(ToolResult(tool_call_id="t1", tool_name="bash", output=CODE))
    assert buf.getvalue().count(CODE) == 2


def test_cli_streamed_reasoning_not_repeated(cli_output):
    cli, buf = cli_output
    handler = cli._make_event_handler()
    handler(StreamChunk(reasoning_text="weigh the options first"))
    handler(StreamChunk(finished=True))
    handler(ReasoningBlock(content="weigh the options first"))
    assert buf.getvalue().count("weigh the options first") == 1


def test_cli_unstreamed_reasoning_shown_verbatim(cli_output):
    cli, buf = cli_output
    handler = cli._make_event_handler()
    handler(ReasoningBlock(content="weigh s[mid] first"))
    assert buf.getvalue().count("weigh s[mid] first") == 1
