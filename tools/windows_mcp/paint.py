"""Microsoft Paint (Windows 11) through its own tools, for ``paint_draw``.

A small model asked to "paint a sunset" fails at the dozens of separate clicks
Paint needs: shapes stay editable until something else happens (Esc throws the
last one away, the next drag only "commits" it), filled shapes take their
inside from colour 2, colours beyond the palette need a dialog, and a canvas
larger than the window is partly off screen. ``draw`` does all of that for a
list of shapes, so the model only decides *what* to paint.

Controls are found by structure and language-neutral automation ids, not by
their (translated) names. Windows only.
"""

from __future__ import annotations

import contextlib
import time
from dataclasses import dataclass, field
from typing import Any

import uiautomation as auto

try:
    from . import uia
    from .core import (
        Shape,
        WindowInfo,
        WinMcpError,
        hex_color,
        interpolate,
        intersect,
        plan_strokes,
        to_pixels,
    )
except ImportError:  # executed as a plain script
    import uia  # type: ignore[no-redef]
    from core import (  # type: ignore[no-redef]
        Shape,
        WindowInfo,
        WinMcpError,
        hex_color,
        interpolate,
        intersect,
        plan_strokes,
        to_pixels,
    )

PAINT_PROCESS = "mspaint.exe"
# Position of the tools in Paint's shape gallery (same in every language).
_SHAPE_INDEX = {"line": 0, "oval": 2, "circle": 2, "rectangle": 3, "triangle": 6}
# Entries of the "shape fill" / "shape outline" menus: none, solid colour, ...
_MENU_NONE, _MENU_SOLID = 0, 1
_TOGGLE, _INVOKE, _SELECT, _VALUE = 10015, 10000, 10010, 10002


@dataclass
class _Node:
    ctl: Any
    type: str
    aid: str
    cls: str
    children: list[_Node] = field(default_factory=list)


def _node(ctl: Any) -> _Node:
    try:
        return _Node(ctl, ctl.ControlTypeName, ctl.AutomationId or "", ctl.ClassName or "")
    except Exception:  # noqa: BLE001 - element vanished
        return _Node(ctl, "", "", "")


def _scan(ctl: Any, depth: int = 0, budget: list[int] | None = None) -> _Node:
    """The control tree below *ctl*. Never enters the colour dialog's empty
    custom-colour grid: walking it can hang Paint's UI Automation provider."""
    budget = budget if budget is not None else [1500]
    node = _node(ctl)
    if depth > 25 or node.aid == "CustomColorGrid":
        return node
    for child in uia._children(ctl):
        budget[0] -= 1
        if budget[0] < 0:
            break
        node.children.append(_scan(child, depth + 1, budget))
    return node


def _find_ids(ctl: Any, aids: tuple[str, ...]) -> dict[str, Any]:
    """First controls with these automation ids, stopping as soon as all are found
    (the colour dialog comes early in the tree)."""
    found: dict[str, Any] = {}
    budget = [800]

    def walk(c: Any, depth: int) -> None:
        for child in uia._children(c):
            budget[0] -= 1
            if budget[0] < 0 or len(found) == len(aids):
                return
            node = _node(child)
            if node.aid in aids and node.aid not in found:
                found[node.aid] = child
            if depth < 25 and node.aid != "CustomColorGrid":
                walk(child, depth + 1)

    walk(ctl, 0)
    return found


def _walk(node: _Node):
    yield node
    for child in node.children:
        yield from _walk(child)


def _parents(node: _Node):
    """(parent, child index) for every node below *node*."""
    for i, child in enumerate(node.children):
        yield node, i
        yield from _parents(child)


def _pattern(ctl: Any, pid: int) -> Any:
    try:
        return ctl.GetPattern(pid)
    except Exception:  # noqa: BLE001
        return None


def _rect(ctl: Any) -> tuple[int, int, int, int]:
    r = ctl.BoundingRectangle
    return (r.left, r.top, r.right, r.bottom)


class Paint:
    """One Paint window and what was set in it during this call."""

    def __init__(self, hwnd: int):
        self.hwnd = hwnd
        self.colors: dict[int, tuple[int, int, int]] = {}
        self.fill_solid: bool | None = None
        self.outline_solid: bool | None = None
        self.tool: str | None = None
        self.shape_pending = False
        self.moved = False  # area() moved the window out from under another one
        self._map()

    # -- finding the controls -------------------------------------------------

    def _map(self) -> None:
        tree = _scan(uia._root(self.hwnd))
        self.tree = tree
        by_aid = {n.aid: n for n in _walk(tree) if n.aid}
        missing = [a for a in ("image", "PencilTool") if a not in by_aid]
        if missing:
            raise WinMcpError(
                "This does not look like the Windows 11 Paint (no canvas or tool bar found). "
                "Use get_ui_tree, click_element and drag instead."
            )
        self.canvas = by_aid["image"].ctl
        self.viewport = by_aid.get("scrollViewer")
        self.pencil = by_aid["PencilTool"].ctl
        self.brush = None
        if (b := by_aid.get("BrushesSplitButton")) is not None:
            prim = next((c for c in b.children if c.aid == "PrimaryButton"), None)
            self.brush = (prim or b).ctl
        self.bucket = self.shapes = self.outline_btn = self.fill_btn = None
        self.slots: list[Any] = []
        self.palette_btn = self.fit_btn = None
        for parent, i in _parents(tree):
            node = parent.children[i]
            sibs = parent.children
            later = [s for s in sibs[i + 1 :] if s.type == "ButtonControl"]
            if node.aid == "PencilTool" and later:
                self.bucket = later[0].ctl  # Tools: pencil, fill, text, eraser, ...
            elif (
                node.type == "ListControl"
                and self.shapes is None
                and node.children
                and all(
                    any(g.type == "ButtonControl" for g in item.children) for item in node.children
                )
            ):
                self.shapes = node  # the shape gallery: items wrap toggle buttons
                if len(later) >= 2:
                    self.outline_btn, self.fill_btn = later[0].ctl, later[1].ctl
            elif node.type == "ListControl" and not self.slots:
                radios = [s for s in sibs[:i] if s.type == "RadioButtonControl"]
                if len(radios) >= 2 and later:
                    self.slots = [radios[-2].ctl, radios[-1].ctl]  # colour 1, colour 2
                    self.palette_btn = later[0].ctl
            elif node.aid == "ZoomValuesComboBox" and i > 0 and sibs[i - 1].type == "ButtonControl":
                self.fit_btn = sibs[i - 1].ctl
        if self.shapes is None or not self.slots or self.palette_btn is None:
            raise WinMcpError(
                "Could not find Paint's shapes or colours (an older or unusual Paint?). "
                "Use get_ui_tree, click_element and drag instead."
            )

    # -- the canvas ------------------------------------------------------------

    def area(self) -> tuple[int, int, int, int]:
        """Screen rectangle of the picture; zooms to fit when part of it is hidden.
        If another program's window lies over the picture (the always-on-top chat
        window of the app that runs the agent, say), Paint moves beside it first:
        strokes under that window would be refused."""
        rect = self._fit()
        blockers = uia.covering_windows(self.hwnd, rect)
        if blockers and uia.move_beside(self.hwnd, blockers):
            self.moved = True
            rect = self._fit()
            blockers = uia.covering_windows(self.hwnd, rect)
        if blockers:
            raise WinMcpError(
                "Another window lies over Paint's picture and there is no room to move Paint "
                "beside it; ask the user to move that window or make Paint smaller."
            )
        return rect

    def _fit(self) -> tuple[int, int, int, int]:
        rect = _rect(self.canvas)
        view = _rect(self.viewport.ctl) if self.viewport is not None else rect
        if intersect(rect, view) != rect and self.fit_btn is not None:
            self._press(self.fit_btn)
            time.sleep(0.6)
            rect, view = (
                _rect(self.canvas),
                (_rect(self.viewport.ctl) if self.viewport is not None else rect),
            )
        visible = intersect(rect, view)
        if visible is None:
            raise WinMcpError("Paint's picture is not visible (window minimized or too small?).")
        if visible != rect:
            raise WinMcpError(
                "Part of Paint's picture is outside the window even after zooming to fit; "
                "make the Paint window larger."
            )
        return rect

    def canvas_size(self) -> str:
        """Paint's own "1348 × 771px" from the status bar ("" if not shown)."""
        for n in _walk(self.tree):
            if n.aid == "CanvasSizeTextBlock":
                with contextlib.suppress(Exception):
                    return n.ctl.Name or ""
        return ""

    def _drag(self, steps: list[tuple[int, int]]) -> None:
        """Drag on the canvas; if Paint resized the canvas instead (a resize handle
        was hit after all), undo that and stop."""
        before = self.canvas_size()
        uia.drag_pixels(self.hwnd, steps)
        if before and self.canvas_size() != before:
            auto.SendKeys("{Ctrl}z", interval=0.05)
            time.sleep(0.3)
            raise WinMcpError(
                "Paint resized the picture instead of drawing (undone). Keep shapes a little "
                "away from the corners and edge middles of the picture."
            )

    # -- pressing things --------------------------------------------------------

    def _press(self, ctl: Any) -> None:
        if (p := _pattern(ctl, _TOGGLE)) is not None:
            if p.ToggleState != 1:
                p.Toggle()
            return
        if (p := _pattern(ctl, _INVOKE)) is not None:
            p.Invoke()
            return
        if (p := _pattern(ctl, _SELECT)) is not None:
            p.Select()
            return
        r = ctl.BoundingRectangle
        uia._require_foreground(self.hwnd, "the click")
        auto.Click(r.xcenter(), r.ycenter())

    def _select_tool(self, kind: str) -> None:
        if self.tool == kind:
            return
        if kind == "fill":
            ctl = self.bucket
        elif kind == "brush":
            ctl = self.brush
        else:
            items = self.shapes.children if self.shapes else []
            index = _SHAPE_INDEX[kind]
            if index >= len(items):
                raise WinMcpError(f"Paint has no {kind} tool here.")
            item = items[index]
            ctl = next((c.ctl for c in item.children if c.type == "ButtonControl"), item.ctl)
        if ctl is None:
            raise WinMcpError(f"Paint's {kind} tool was not found.")
        self._press(ctl)
        time.sleep(0.15)
        self.tool, self.shape_pending = kind, False

    def commit(self) -> None:
        """Make the last shape final: Paint keeps it editable (and Esc deletes it)
        until another tool is chosen."""
        if self.shape_pending:
            self._press(self.pencil)
            time.sleep(0.15)
            self.tool, self.shape_pending = "pencil", False

    def _popup_menu(self, button: Any, index: int) -> None:
        """Open a drop-down button's menu and choose its *index*-th entry."""
        anchor = _rect(button)
        self._press(button)
        items: list[Any] = []
        deadline = time.monotonic() + 3
        while not items and time.monotonic() < deadline:
            time.sleep(0.25)
            # Menus open in separate "PopupHost" windows, and earlier ones may
            # linger: take the menu right below the button.
            best = None
            for w in uia.list_windows():
                if w.handle == self.hwnd or w.process.lower() != PAINT_PROCESS:
                    continue
                found = [
                    n.ctl
                    for n in _walk(_scan(auto.ControlFromHandle(w.handle)))
                    if n.type == "MenuItemControl"
                ]
                rects = [_rect(c) for c in found]
                if not found or rects[0][2] <= rects[0][0]:
                    continue
                score = abs(rects[0][1] - anchor[3]) + abs(rects[0][0] - anchor[0])
                if best is None or score < best[0]:
                    best = (score, found)
            if best is not None and best[0] < 400:
                items = best[1]
        if len(items) <= index:
            with contextlib.suppress(Exception):
                auto.SendKeys("{Esc}")
            raise WinMcpError("Paint's menu did not open; try again.")
        item = items[index]
        # Invoke, not Toggle: it also closes the menu when the entry is already chosen.
        if (p := _pattern(item, _INVOKE)) is not None:
            p.Invoke()
        else:
            r = item.BoundingRectangle  # the menu is its own window: no hit check
            auto.Click(r.xcenter(), r.ycenter())
        time.sleep(0.3)

    def set_style(self, outline: bool | None, fill: bool | None) -> None:
        """Shape outline and inside: solid (colour 1 / colour 2) or none."""
        if outline is not None and self.outline_solid is not outline and self.outline_btn:
            self._popup_menu(self.outline_btn, _MENU_SOLID if outline else _MENU_NONE)
            self.outline_solid = outline
        if fill is not None and self.fill_solid is not fill and self.fill_btn:
            self._popup_menu(self.fill_btn, _MENU_SOLID if fill else _MENU_NONE)
            self.fill_solid = fill

    def set_color(self, slot: int, rgb: tuple[int, int, int]) -> None:
        """Colour 1 (lines, outlines, brush, bucket) or 2 (inside of shapes),
        exactly, through Paint's "edit colour" dialog."""
        if self.colors.get(slot) == rgb:
            return
        self._press(self.slots[slot])
        self._press(self.palette_btn)
        root = uia._root(self.hwnd)
        found: dict[str, Any] = {}
        deadline = time.monotonic() + 4
        while len(found) < 2 and time.monotonic() < deadline:
            time.sleep(0.2)
            found = _find_ids(root, ("HexTextBox", "PrimaryButton"))
        hexbox, ok = found.get("HexTextBox"), found.get("PrimaryButton")
        if hexbox is None or ok is None:
            raise WinMcpError("Paint's colour dialog did not open; try again.")
        value = _pattern(hexbox, _VALUE)
        value.SetValue("#" + hex_color(rgb))
        time.sleep(0.1)
        self._press(ok)
        time.sleep(0.4)
        if slot != 0:
            self._press(self.slots[0])  # left clicks paint with colour 1
        self.colors[slot] = rgb

    # -- drawing ---------------------------------------------------------------

    def _path(self, shape: Shape) -> list[tuple[int, int]]:
        return to_pixels(self.area(), shape.points)

    def draw(self, shape: Shape) -> None:
        kind = shape.kind
        if kind == "fill":
            self.commit()
            self._select_tool("fill")
            self.set_color(0, shape.color)
            (x, y) = self._path(shape)[0]
            uia.click_pixels(self.hwnd, x, y)
            return
        if kind == "brush":
            self.commit()
            self._select_tool("brush")
            self.set_color(0, shape.color)
            for stroke in plan_strokes(kind, self._path(shape), self.area()):
                self._drag(interpolate(stroke, 4))
            return
        self.commit()
        self._select_tool(kind)
        if kind == "line":
            self.set_style(True, None)
            self.set_color(0, shape.color)
        elif shape.fill == shape.color:
            self.set_style(False, True)  # one colour: no outline, inside = colour 2
            self.set_color(1, shape.color)
        else:
            self.set_style(True, shape.fill is not None)
            self.set_color(0, shape.color)
            if shape.fill is not None:
                self.set_color(1, shape.fill)
        path = self._path(shape)
        if path[0] == path[-1]:
            raise WinMcpError("'from' and 'to' are the same point; the shape would be empty.")
        for n, stroke in enumerate(plan_strokes(kind, path, self.area())):
            if n:  # a second part: make the first one final, then the same tool again
                self.commit()
                self._select_tool(kind)
            self._drag(interpolate(stroke))
            self.shape_pending = True


def find_window(gate: Any) -> WindowInfo | None:
    """Paint's main window (not one of its "PopupHost" menus), visible ones first."""
    mine = [
        w
        for w in uia.list_windows()
        if w.process.lower() == PAINT_PROCESS and w.title != "PopupHost"
    ]
    mine.sort(key=lambda w: (w.minimized, "paint" not in w.title.lower()))
    return gate.window(mine[0]) if mine else None
