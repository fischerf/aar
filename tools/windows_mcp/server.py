"""
server.py
~~~~~~~~~
Windows desktop automation MCP server (UI Automation first, keys/mouse as fallback).

Run (Windows only):
    python -c "import sys; sys.path.insert(0, 'tools'); from windows_mcp.server import mcp; mcp.run()"

Tools that only look at the desktop are annotated ``readOnlyHint=True``;
everything that changes it is ``readOnlyHint=False`` so an MCP host (aar in
``review`` mode, Zed, Claude Desktop, ...) asks the user before running it.

A host can also switch the whole server off or keep it away from some programs
(e.g. the user's browser) while it runs: see ``Gate`` in ``core.py``.
"""

from __future__ import annotations

import contextlib
import functools
import os
import sys
import time
from collections.abc import Callable
from typing import Annotated, Any

from mcp.server.fastmcp import FastMCP, Image
from mcp.types import ToolAnnotations
from pydantic import Field

try:
    from . import uia
    from .core import (
        GATE_ENV,
        POINT_HELP,
        SHAPES_HELP,
        Gate,
        WindowInfo,
        WinMcpError,
        encode_png,
        load_gate,
        parse_shapes,
    )
    from .core import (
        color_map as describe_colors,
    )
except ImportError:  # executed as a plain script
    import uia  # type: ignore[no-redef]
    from core import (  # type: ignore[no-redef]
        GATE_ENV,
        POINT_HELP,
        SHAPES_HELP,
        Gate,
        WindowInfo,
        WinMcpError,
        encode_png,
        load_gate,
        parse_shapes,
    )
    from core import color_map as describe_colors  # type: ignore[no-redef]

mcp = FastMCP(
    name="windows-desktop",
    instructions=(
        "These tools control the user's Windows desktop: you can start programs, click "
        "their controls, type and draw with the mouse. When the user asks for something "
        "in a program (e.g. 'paint a sunset in Paint', 'write a letter in Word'), do it "
        "with these tools instead of explaining how. "
        "Operate Windows programs through their accessibility tree. Typical flow: "
        "list_windows (or launch_app) -> get_ui_tree(window) -> click_element / set_text "
        "with the element ids (e.g. 'e12') from the latest tree -> read_text to check the "
        "result. Prefer these over send_keys; use screenshot only if the tree is empty. "
        "For canvases, maps and sliders use click_at / drag with positions as fractions "
        "(0..1) of an element. "
        "To draw a picture in Microsoft Paint use paint_draw (it starts Paint): one call "
        "with all shapes, positions as fractions of the picture. Plan the scene first: "
        "big areas as filled rectangles (sky, then ground or sea below the horizon), then "
        "objects (sun as a circle, house as rectangle + triangle roof, tree as rectangle "
        "trunk + circles), then details (brush strokes, lines). Later shapes cover earlier "
        "ones. paint_draw answers with the finished picture and a colour map of it. Look "
        "at the picture before you say it is done: is everything there and recognisable, "
        "in the right place and proportion, does something stick out or look unfinished? "
        "Improve what you see with another paint_draw call (shapes on top), at most three "
        "rounds. If you cannot see images, check with the colour map. "
        "In other drawing programs: get_ui_tree, pass the canvas element to click_at / "
        "drag, and look at the result with screenshot (color_map if you cannot see images). "
        "The user's own browser (Edge, Chrome with their logins) may be off limits: a tool "
        "then says so - use your web tools instead and do not look for a way around it. "
        "Where it is allowed: set_text on the address bar ('Adress- und Suchleiste' / "
        "'Address and search bar') with press_enter=true to open a page or search; then "
        "read_text(window) returns the page text; click links with click_element. "
        "Never type passwords or confirm payments, deletions or sending on the user's "
        "behalf unless they asked for exactly that."
    ),
)


def _read(title: str) -> ToolAnnotations:
    return ToolAnnotations(
        title=title, readOnlyHint=True, destructiveHint=False, openWorldHint=False
    )


def _change(title: str, *, destructive: bool = True) -> ToolAnnotations:
    return ToolAnnotations(
        title=title, readOnlyHint=False, destructiveHint=destructive, openWorldHint=False
    )


Window = Annotated[str, Field(description="Window handle from list_windows, or part of its title")]
Element = Annotated[
    str,
    Field(
        description="Element id from the latest get_ui_tree (e.g. 'e12'), or a selector like "
        "'name=Save', 'automation_id=SaveButton', 'type=Button;name=OK'"
    ),
]


def _paint() -> Any:
    """The Paint driver, imported on first use (it needs UI Automation)."""
    try:
        from . import paint
    except ImportError:  # executed as a plain script
        import paint  # type: ignore[no-redef]
    return paint


def _gate() -> Gate:
    """What the host allows right now; raises when desktop control is switched off."""
    gate = load_gate(os.environ.get(GATE_ENV))
    gate.check()
    return gate


def _window(query: str) -> WindowInfo:
    """The window for *query* - unless its program is off limits."""
    return _gate().window(uia.window(query))


def _quiet(fn: Callable[..., Any]) -> Callable[..., Any]:
    """Keep stray prints off stdout (the MCP channel) and make errors readable.
    Every tool goes through here, so this is also where "switched off" is enforced."""

    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        with contextlib.redirect_stdout(sys.stderr):
            try:
                _gate()
                return fn(*args, **kwargs)
            except WinMcpError:
                raise
            except Exception as exc:  # COM errors are cryptic; keep them short
                raise WinMcpError(f"{type(exc).__name__}: {exc}") from exc

    return wrapper


@mcp.tool(annotations=_read("List open windows"))
@_quiet
def list_windows() -> str:
    """List visible top-level windows: handle, process, pid and title."""
    windows, notes = _gate().split(uia.list_windows())
    return "\n".join([w.line() for w in windows] + notes) or "No visible windows."


@mcp.tool(annotations=_read("Bring a window to the front"))
@_quiet
def focus_window(window: Window) -> str:
    """Bring a window to the front (restores it if minimized). Changes nothing inside it."""
    w = _window(window)
    if uia.focus(w.handle):
        return f'"{w.title}" is now in the foreground.'
    return f'Could not bring "{w.title}" to the foreground (Windows refused).'


@mcp.tool(annotations=_change("Start a program", destructive=False))
@_quiet
def launch_app(
    name_or_path: Annotated[
        str,
        Field(
            description="Program to start: Start menu name ('Excel', 'Calculator'), "
            "exe name ('notepad', 'winword'), a full path, or a document to open"
        ),
    ],
    args: Annotated[str, Field(description="Command-line arguments, e.g. a file to open")] = "",
    wait_seconds: Annotated[
        float, Field(description="How long to wait for its window (max 60)")
    ] = 10,
) -> str:
    """Start a program (or open a document) and return its new window(s)."""
    gate = _gate()
    gate.program(name_or_path)
    return uia.launch(name_or_path, args, wait_seconds, gate)


@mcp.tool(annotations=_change("Close a window"))
@_quiet
def close_window(window: Window) -> str:
    """Ask a window to close (like clicking X). Unsaved work may trigger a save prompt."""
    return uia.close(_window(window).handle)


@mcp.tool(annotations=_read("Look at a window's controls"))
@_quiet
def get_ui_tree(
    window: Window,
    max_depth: Annotated[int, Field(description="Maximum nesting depth to show")] = 8,
    max_nodes: Annotated[int, Field(description="Maximum number of elements to show")] = 150,
) -> str:
    """Show the window's controls as an indented list: id, type, "name", #automation_id, value, [states].

    Ids stay valid until the next get_ui_tree call for the same window.
    """
    w = _window(window)
    return f"{w.line()}\n" + uia.ui_tree(w.handle, max(1, max_depth), max(1, max_nodes))


@mcp.tool(annotations=_change("Click a button, menu or item"))
@_quiet
def click_element(
    window: Window,
    element: Element,
    action: Annotated[
        str,
        Field(description="auto (press/toggle/select/expand), click, double_click or right_click"),
    ] = "auto",
) -> str:
    """Activate a control: press a button, toggle a checkbox, select an item, open a menu."""
    return uia.click(_window(window).handle, element, action)


@mcp.tool(annotations=_change("Replace the text in a field"))
@_quiet
def set_text(
    window: Window,
    element: Element,
    text: Annotated[str, Field(description="New text")],
    press_enter: Annotated[
        bool, Field(description="Press Enter afterwards: open an address, start a search")
    ] = False,
) -> str:
    """Replace the text of an edit field or document. For a browser's address bar or a
    search box set press_enter=true to go to the page or search."""
    return uia.set_text(_window(window).handle, element, text, press_enter)


@mcp.tool(annotations=_change("Press keys or shortcuts"))
@_quiet
def send_keys(
    window: Window,
    keys: Annotated[
        str,
        Field(
            description="Keys to press. Special keys in braces, modifiers apply to the next "
            "key: '{Ctrl}s', '{Alt}{F4}', '{Enter}', '{Tab}', '{Ctrl}{Shift}n'. Other "
            "characters are typed; write '{{}', '{}}', '{(}', '{)}' for literal braces/parens."
        ),
    ],
    element: Annotated[
        str | None, Field(description="Optional element to focus first (id or selector)")
    ] = None,
) -> str:
    """Press keys or shortcuts in a window, for things click_element/set_text cannot do."""
    return uia.send_keys(_window(window).handle, keys, element)


Area = Annotated[
    str | None,
    Field(
        description="Element the positions refer to (id from get_ui_tree or selector, e.g. "
        "the canvas); omit for the whole window"
    ),
]
Fraction = Annotated[float, Field(description="0 = left/top edge .. 1 = right/bottom edge")]


def _whole_window(element: str | None) -> str:
    """Positions without an element are fractions of the whole window, toolbars
    included - a common reason why drawing "does nothing" on the picture."""
    if element:
        return ""
    return (
        " Note: without element the positions were fractions of the whole window"
        " (menus and toolbars included). To draw on a canvas or picture, pass its"
        " element id from get_ui_tree."
    )


@mcp.tool(annotations=_change("Click at a position"))
@_quiet
def click_at(
    window: Window,
    x: Fraction,
    y: Fraction,
    element: Area = None,
    action: Annotated[str, Field(description="click, double_click or right_click")] = "click",
) -> str:
    """Click at a position inside an element or the window, for places without their own
    control: a spot on a canvas (e.g. with a fill tool), a map, a slider track."""
    return uia.click_at(_window(window).handle, x, y, element, action) + _whole_window(element)


@mcp.tool(annotations=_change("Drag the mouse"))
@_quiet
def drag(
    window: Window,
    points: Annotated[
        list[list[float]],
        Field(
            description="Path as [[x, y], ...], at least two points. "
            + POINT_HELP
            + " Two points draw a line, rectangle or oval (corner to corner) with a shape "
            "tool; more points draw a freehand stroke with a pencil or brush."
        ),
    ],
    element: Area = None,
    button: Annotated[str, Field(description="left, right or middle")] = "left",
) -> str:
    """Press the mouse button, move through the points and release: draw on a canvas,
    move a slider, drag and drop."""
    return uia.drag(_window(window).handle, points, element, button) + _whole_window(element)


@mcp.tool(annotations=_read("Read text from a window"))
@_quiet
def read_text(
    window: Window,
    element: Annotated[
        str | None, Field(description="Element id or selector; omit to read the whole window")
    ] = None,
    max_chars: Annotated[int, Field(description="Maximum characters to return")] = 6000,
    offset: Annotated[
        int, Field(description="Start at this character, to read on after a truncated result")
    ] = 0,
) -> str:
    """Read the text or value of a control, or a window's text. For a browser or document
    window (no element) this is the page / document text in reading order."""
    return uia.read_text(_window(window).handle, element, max(1, max_chars), max(0, offset))


@mcp.tool(annotations=_read("Describe the colours of a picture"))
@_quiet
def color_map(
    window: Window,
    element: Area = None,
    columns: Annotated[int, Field(description="Grid columns (max 40)")] = 12,
    rows: Annotated[int, Field(description="Grid rows (max 30)")] = 8,
) -> str:
    """Describe what a picture looks like as a grid of colour names: check a drawing
    (pass the canvas as element) without being able to see images."""
    w = _window(window)
    rect, label = uia.element_rect(w.handle, element) if element else (None, "the window")
    width, height, bgra = uia.capture(w.handle, max(columns * 12, 240), rect)
    return f"{label}:\n" + describe_colors(width, height, bgra, columns, rows)


# Width of the picture paint_draw returns: enough to judge it, few tokens.
_PICTURE_WIDTH = 1024


@mcp.tool(
    annotations=_change("Draw a picture in Paint", destructive=False), structured_output=False
)
@_quiet
def paint_draw(
    shapes: Annotated[
        list[dict[str, Any]] | str,
        Field(
            description="Shapes to draw in order (later ones on top), e.g. "
            '[{"shape": "rectangle", "from": [0, 0], "to": [1, 0.6], "color": "skyblue"}, '
            '{"shape": "circle", "center": [0.5, 0.6], "radius": 0.12, "color": "orange"}]. '
            + SHAPES_HELP
        ),
    ],
    window: Annotated[
        str | None, Field(description="Paint window (handle or title); omit to use or start Paint")
    ] = None,
) -> list:
    """Draw a picture in Microsoft Paint with its own tools (starts Paint if needed):
    filled rectangles, ovals, circles, triangles, lines, brush strokes, bucket fills
    in any colour. Returns the finished picture and a colour map of it: look at it and
    improve what does not look right."""
    gate, paint = _gate(), _paint()
    w = _window(window) if window else paint.find_window(gate)
    if w is None:
        gate.program("mspaint")
        for name in ("mspaint", "Paint"):
            with contextlib.suppress(WinMcpError):
                uia.launch(name, "", 20, gate)
                break
        w = paint.find_window(gate)
        if w is None:
            raise WinMcpError("Could not start Paint. Is Microsoft Paint installed?")
        time.sleep(1.5)  # the tool bar fills in after the window appears
    uia._require_foreground(w.handle, "drawing")
    painter = paint.Paint(w.handle)
    left, top, right, bottom = painter.area()
    todo = parse_shapes(shapes, (right - left) / max(1, bottom - top))
    done = 0
    try:
        for shape in todo:
            painter.draw(shape)
            done += 1
    except WinMcpError as exc:
        with contextlib.suppress(Exception):
            painter.commit()
        raise WinMcpError(
            f"Drew {done} of {len(todo)} shapes in Paint; shape {done + 1} failed: {exc}"
        ) from None
    painter.commit()
    time.sleep(0.3)
    rect = painter.area()
    width, height, bgra = uia.capture(w.handle, _PICTURE_WIDTH, rect)
    size = painter.canvas_size()
    text = (
        f'Drew {done} shape(s) in "{w.title}"'
        + (f" (picture {size})" if size else "")
        + (" - Paint was moved beside a window that covered it" if painter.moved else "")
        + ". What the picture looks like now:\n"
        + describe_colors(width, height, bgra)
        + "\nIf something is missing or looks wrong, call paint_draw again with shapes on top."
    )
    return [Image(data=encode_png(width, height, bgra), format="png"), text]


@mcp.tool(annotations=_read("Take a screenshot"), structured_output=False)
@_quiet
def screenshot(
    window: Annotated[
        str | None, Field(description="Window handle or title part; omit for the whole screen")
    ] = None,
    max_width: Annotated[
        int, Field(description="Downscale to at most this many pixels wide")
    ] = 1280,
    element: Annotated[
        str | None,
        Field(description="Only this element of the window (id or selector, e.g. the canvas)"),
    ] = None,
) -> list:
    """Take a screenshot of a window, one of its elements (e.g. a drawing) or the
    screen, to look at it yourself."""
    w = _window(window) if window else None
    if element and w is not None:
        rect, label = uia.element_rect(w.handle, element)
        png, width, height = uia.screenshot(w.handle, max_width, rect)
        return [Image(data=png, format="png"), f"Screenshot of {label} ({width}x{height})."]
    if w is None:
        # The whole screen would show what a window of an off-limits program shows.
        gate = _gate()
        for other in uia.list_windows():
            reason = None if other.minimized else gate.reason(other.process)
            if reason is not None:
                raise WinMcpError(
                    f"{gate.message(reason)} A screenshot of the whole screen would show "
                    "such a window: pass the window you need instead."
                )
    png, width, height = uia.screenshot(w.handle if w else None, max_width)
    what = f'"{w.title}"' if w else "the screen"
    return [Image(data=png, format="png"), f"Screenshot of {what} ({width}x{height})."]


if __name__ == "__main__":
    mcp.run(transport="stdio")
