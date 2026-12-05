"""Platform-independent logic for the Windows desktop MCP server.

Nothing here touches Win32 or UI Automation, so it imports (and is unit
tested) on every platform: window matching, element addressing, the compact
UI-tree renderer, typing escapes and a tiny PNG encoder.
"""

from __future__ import annotations

import itertools
import json
import re
import struct
import unicodedata
import zlib
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any


class WinMcpError(Exception):
    """An error whose message is meant for the model (what went wrong + what to do)."""


# ---------------------------------------------------------------------------
# Windows
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class WindowInfo:
    handle: int
    title: str
    process: str = ""
    pid: int = 0
    minimized: bool = False

    def line(self) -> str:
        flag = " [minimized]" if self.minimized else ""
        title = _INVISIBLE.sub("", self.title)  # what a model can copy back
        return f'{self.handle}  {self.process or "?"}  pid={self.pid}  "{title}"{flag}'


def parse_handle(text: str) -> int | None:
    """Return a window handle for ``"132456"`` / ``"0x2058C"``, else ``None``."""
    s = str(text).strip()
    try:
        if s.lower().startswith("0x"):
            return int(s, 16)
        if s.isdigit():
            return int(s)
    except ValueError:
        pass
    return None


def _process_stem(name: str) -> str:
    name = name.lower()
    return name.removesuffix(".exe")


# Invisible format characters some apps put into titles (Edge: "Microsoft​ Edge");
# a model copying the title drops them, so they must not matter for matching.
_INVISIBLE = re.compile("[\u00ad\u200b-\u200f\u202a-\u202e\u2060-\u2064\ufeff]")
_DASHES = re.compile("[\u2010-\u2015\u2212]")


def title_key(title: str) -> str:
    """Comparable form of a window title: no invisible characters, one kind of dash,
    single spaces, case-folded."""
    s = unicodedata.normalize("NFKC", _INVISIBLE.sub("", title))
    return " ".join(_DASHES.sub("-", s).split()).casefold()


def find_window(windows: list[WindowInfo], query: str) -> WindowInfo:
    """Resolve *query* (handle, title substring or process name) to one window.

    Order: handle, exact title, title substring, process name. Raises
    :class:`WinMcpError` with the candidates when nothing or several match.
    """
    handle = parse_handle(query)
    if handle is not None:
        for w in windows:
            if w.handle == handle:
                return w
        raise WinMcpError(f"No visible window with handle {handle}. Call list_windows.")

    q = title_key(str(query))
    if not q:
        raise WinMcpError("Window must be a handle or part of a window title.")
    stages = (
        [w for w in windows if title_key(w.title) == q],
        [w for w in windows if q in title_key(w.title)],
        [w for w in windows if w.process and _process_stem(w.process) == _process_stem(q)],
    )
    for matches in stages:
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            listing = "\n".join(w.line() for w in matches[:10])
            raise WinMcpError(
                f"{len(matches)} windows match {query!r}; pass the handle instead:\n{listing}"
            )
    raise WinMcpError(f"No visible window matches {query!r}. Call list_windows.")


# ---------------------------------------------------------------------------
# Gate: what the host allows right now
# ---------------------------------------------------------------------------

GATE_ENV = "WINDOWS_MCP_GATE"

_GATE_DEFAULTS = {
    "off": (
        "Desktop control is switched off. Do not look for another way to operate "
        "programs; tell the user that it has to be switched on first."
    ),
    "blocked": "The desktop tools must not touch this program.",
    "urls": "The desktop tools must not open web addresses.",
}
_URL = re.compile(r"^(https?:|www\.|microsoft-edge:)", re.IGNORECASE)


@dataclass(frozen=True)
class Gate:
    """What the host (e.g. Aar Desktop) lets the desktop tools do right now.

    The host names a JSON file in ``WINDOWS_MCP_GATE`` and rewrites it when the
    user changes their mind. The server reads it before every tool call, so a
    switch takes effect at once, also in the middle of a turn::

        {"enabled": true,
         "blocked": {"msedge": "browser", "chrome": "browser"},
         "blockUrls": true,
         "messages": {"off": "...", "browser": "...", "urls": "..."}}

    ``blocked`` maps process names (without ``.exe``) to a reason; ``messages``
    holds what the model reads for ``off``, ``urls`` and each reason. Without
    the variable there is no gate (the server used on its own).
    """

    enabled: bool = True
    blocked: dict[str, str] = field(default_factory=dict)
    block_urls: bool = False
    messages: dict[str, str] = field(default_factory=dict)

    def message(self, key: str) -> str:
        return self.messages.get(key) or _GATE_DEFAULTS.get(key) or _GATE_DEFAULTS["blocked"]

    def check(self) -> None:
        """Raise when desktop control as a whole is switched off."""
        if not self.enabled:
            raise WinMcpError(self.message("off"))

    def reason(self, process: str) -> str | None:
        """Why *process* (``msedge.exe``, a full path) is off limits, else ``None``."""
        name = re.split(r"[\\/]", _strip_quotes(process))[-1]
        return self.blocked.get(_process_stem(name))

    def window(self, w: WindowInfo) -> WindowInfo:
        """Return *w*, or raise when its program is off limits."""
        reason = self.reason(w.process)
        if reason is not None:
            raise WinMcpError(self.message(reason))
        return w

    def program(self, name_or_path: str) -> None:
        """Raise when starting *name_or_path* is not allowed (program or web address)."""
        if self.block_urls and _URL.match(_strip_quotes(name_or_path)):
            raise WinMcpError(self.message("urls"))
        reason = self.reason(name_or_path)
        if reason is not None:
            raise WinMcpError(self.message(reason))

    def split(self, windows: Iterable[WindowInfo]) -> tuple[list[WindowInfo], list[str]]:
        """The windows the model may see, and one note per reason for the others
        (their titles stay private: a browser title names the open page)."""
        shown: list[WindowInfo] = []
        hidden: dict[str, int] = {}
        for w in windows:
            reason = self.reason(w.process)
            if reason is None:
                shown.append(w)
            else:
                hidden[reason] = hidden.get(reason, 0) + 1
        notes = [f"({n} window(s) not listed: {self.message(r)})" for r, n in hidden.items()]
        return shown, notes


def load_gate(path: str | None) -> Gate:
    """Read the gate file. No path = no gate; a file that is missing, unreadable
    or malformed means "off" (the host may be gone or just rewriting it)."""
    if not path:
        return Gate()
    try:
        with open(path, encoding="utf-8-sig") as f:
            data = json.load(f)
        blocked = data.get("blocked") or {}
        messages = data.get("messages") or {}
        if not isinstance(blocked, dict) or not isinstance(messages, dict):
            raise TypeError("blocked and messages must be objects")
        return Gate(
            enabled=data.get("enabled") is True,
            blocked={_process_stem(str(k)): str(v) for k, v in blocked.items()},
            block_urls=bool(data.get("blockUrls")),
            messages={str(k): str(v) for k, v in messages.items() if v},
        )
    except (OSError, ValueError, TypeError, AttributeError):
        return Gate(enabled=False)


# ---------------------------------------------------------------------------
# UI tree
# ---------------------------------------------------------------------------

# Containers that add nesting but no meaning: hidden from the tree (their
# children move up) unless they carry a name, automation id or value.
STRUCTURAL_TYPES = frozenset({"Pane", "Group", "Custom", "Window"})

_PRIVATE_USE = re.compile("[-]")  # icon-font glyphs (Segoe Fluent Icons)
_WS = re.compile(r"\s+")


def clean_text(text: Any, limit: int = 80) -> str:
    """Single-line, glyph-free, truncated version of a UI string."""
    if text is None:
        return ""
    s = _WS.sub(" ", _PRIVATE_USE.sub("", str(text))).strip()
    return s if len(s) <= limit else s[: limit - 1] + "…"


@dataclass
class NodeInfo:
    """What the renderer needs to know about one UI element."""

    control_type: str  # short form: "Button", "Edit", ...
    name: str = ""
    automation_id: str = ""
    value: str | None = None
    states: list[str] = field(default_factory=list)

    def fingerprint(self) -> tuple[str, str, str]:
        return (self.control_type, self.name, self.automation_id)


def normalize_type(name: str) -> str:
    s = str(name).strip()
    return s[:-7] if s.endswith("Control") and len(s) > 7 else s


def _is_noise(info: NodeInfo, parent: NodeInfo | None) -> bool:
    if info.control_type in ("Text", "Image") and not info.name and not info.value:
        # Empty labels and icons tell a model nothing (Paint: one per toolbar button).
        return info.control_type == "Text" or not info.automation_id
    # A label inside a button/menu item that just repeats the parent's name.
    return info.control_type == "Text" and parent is not None and info.name == parent.name


def _is_structural(info: NodeInfo) -> bool:
    return (
        info.control_type in STRUCTURAL_TYPES
        and not info.name
        and not info.automation_id
        and info.value is None
    )


def format_node(eid: str, info: NodeInfo) -> str:
    parts = [eid, info.control_type]
    if info.name:
        parts.append(f'"{info.name}"')
    if info.automation_id and info.automation_id != info.name:
        parts.append(f"#{info.automation_id}")
    if info.value is not None and info.value != info.name:
        parts.append(f'value="{info.value}"')
    if info.states:
        parts.append(f"[{','.join(info.states)}]")
    return " ".join(parts)


@dataclass
class Snapshot:
    """Element ids of one ``get_ui_tree`` call: ``"e3" -> (NodeInfo, backend ref)``."""

    elements: dict[str, tuple[NodeInfo, Any]] = field(default_factory=dict)


def render_tree(
    root: Any,
    describe: Callable[[Any], NodeInfo],
    children: Callable[[Any], Iterable[Any]],
    *,
    max_depth: int = 8,
    max_nodes: int = 150,
    max_visits: int | None = None,
) -> tuple[str, Snapshot]:
    """Walk the tree lazily and return (compact text, snapshot).

    *describe* and *children* adapt the backend (UIA controls in production,
    plain dicts in tests). Structural wrappers are flattened and do not count
    toward *max_depth*; redundant text labels are dropped. *max_visits* bounds
    the raw walk so a huge grid cannot stall the server.
    """
    max_visits = max_visits or max_nodes * 6
    snap = Snapshot()
    lines: list[str] = []
    visits = 0
    truncated = False

    def walk(ref: Any, depth: int, parent: NodeInfo | None) -> None:
        nonlocal visits, truncated
        for child in children(ref):
            if len(snap.elements) >= max_nodes or visits >= max_visits:
                truncated = True
                return
            visits += 1
            info = describe(child)
            if _is_noise(info, parent):
                continue
            if _is_structural(info):
                walk(child, depth, parent)
                continue
            eid = f"e{len(snap.elements) + 1}"
            snap.elements[eid] = (info, child)
            line = "  " * depth + format_node(eid, info)
            if depth + 1 >= max_depth:
                hidden = sum(1 for _ in children(child))
                if hidden:
                    line += f" (+{hidden} children, raise max_depth)"
                lines.append(line)
                continue
            lines.append(line)
            walk(child, depth + 1, info)

    root_info = describe(root)
    header = f'{root_info.control_type} "{root_info.name}"'
    walk(root, 0, root_info)
    if truncated:
        lines.append(
            f"... truncated after {len(snap.elements)} elements "
            "(raise max_nodes, or use a selector such as name=...)"
        )
    if not snap.elements:
        lines.append("(no accessible controls found; try screenshot or send_keys)")
    return header + "\n" + "\n".join(lines), snap


# ---------------------------------------------------------------------------
# Element addressing
# ---------------------------------------------------------------------------

_ID_RE = re.compile(r"^\s*e?(\d+)\s*$", re.IGNORECASE)
_SELECTOR_KEYS = {
    "name": "name",
    "automation_id": "automation_id",
    "automationid": "automation_id",
    "id": "automation_id",
    "type": "control_type",
    "control_type": "control_type",
}


def parse_element(element: str) -> tuple[str, Any]:
    """``"e12"``/``"12"`` -> ``("id", "e12")``; otherwise ``("selector", {...})``.

    Selectors are ``key=value`` pairs joined by ``;`` with keys ``name``,
    ``automation_id`` and ``type``. A bare string is a name.
    """
    m = _ID_RE.match(str(element))
    if m:
        return "id", f"e{int(m.group(1))}"
    text = str(element).strip()
    if not text:
        raise WinMcpError("Element is empty. Pass an id from get_ui_tree (e.g. 'e12').")
    selector: dict[str, str] = {}
    parts = [p for p in text.split(";") if p.strip()]
    if all("=" in p and p.split("=", 1)[0].strip().lower() in _SELECTOR_KEYS for p in parts):
        for p in parts:
            key, value = p.split("=", 1)
            selector[_SELECTOR_KEYS[key.strip().lower()]] = value.strip()
    else:
        selector["name"] = text
    if "control_type" in selector:
        selector["control_type"] = normalize_type(selector["control_type"])
    return "selector", selector


def lookup_id(snapshot: Snapshot | None, eid: str) -> tuple[NodeInfo, Any]:
    if snapshot is None:
        raise WinMcpError(
            "No element ids for this window yet. Call get_ui_tree for it first, "
            "or address the element by name (e.g. 'name=Save')."
        )
    try:
        return snapshot.elements[eid]
    except KeyError:
        raise WinMcpError(
            f"Unknown element id {eid!r} (the latest tree has e1..e{len(snapshot.elements)}). "
            "Call get_ui_tree again."
        ) from None


def match_selector(
    candidates: Iterable[tuple[NodeInfo, Any]], selector: dict[str, str]
) -> tuple[NodeInfo, Any]:
    """Pick the single element matching *selector* (exact name before substring)."""
    pool = list(candidates)
    ctype = selector.get("control_type", "").lower()
    aid = selector.get("automation_id", "").lower()
    if ctype:
        pool = [c for c in pool if c[0].control_type.lower() == ctype]
    if aid:
        pool = [c for c in pool if c[0].automation_id.lower() == aid]
    name = selector.get("name", "").lower()
    if name:
        exact = [c for c in pool if c[0].name.lower() == name]
        pool = exact or [c for c in pool if name in c[0].name.lower()]
    if len(pool) == 1:
        return pool[0]
    desc = "; ".join(f"{k}={v}" for k, v in selector.items())
    if not pool:
        raise WinMcpError(f"No element matches {desc!r}. Call get_ui_tree to see the controls.")
    listing = "\n".join(format_node("-", info) for info, _ in pool[:8])
    raise WinMcpError(
        f"{len(pool)} elements match {desc!r}; add type=... or call get_ui_tree and use an id:\n"
        f"{listing}"
    )


def ensure_fresh(eid: str, expected: NodeInfo, current: NodeInfo | None) -> None:
    """Raise when the element behind *eid* vanished or turned into something else."""
    if current is None or current.fingerprint() != expected.fingerprint():
        raise WinMcpError(
            f"Element {eid} is no longer available (the window changed). Call get_ui_tree again."
        )


# ---------------------------------------------------------------------------
# Misc helpers
# ---------------------------------------------------------------------------


def escape_for_typing(text: str) -> str:
    """Escape literal text for ``uiautomation.SendKeys`` (braces, parens, newlines)."""
    out = []
    for ch in text.replace("\r\n", "\n"):
        if ch in "{}()":
            out.append("{" + ch + "}")
        elif ch == "\n":
            out.append("{Enter}")
        elif ch == "\t":
            out.append("{Tab}")
        else:
            out.append(ch)
    return "".join(out)


def _strip_quotes(text: str) -> str:
    return str(text).strip().strip('"').strip()


def resolve_program(
    query: str,
    *,
    which: Callable[[str], str | None],
    app_path: Callable[[str], str | None],
    isfile: Callable[[str], bool],
) -> str | None:
    """Turn ``'notepad'`` / ``'excel.exe'`` / a full path into an executable path.

    Looks at the path itself, then ``PATH`` (*which*), then the registry's
    App Paths (*app_path*, keyed by ``name.exe``). Returns ``None`` when
    nothing matches; the caller then tries the shell and the Start menu.
    """
    q = _strip_quotes(query)
    if not q:
        return None
    if isfile(q):
        return q
    if looks_like_path(q):
        return None  # a path that does not exist; no point searching
    exe = q if q.lower().endswith(".exe") else q + ".exe"
    return which(q) or which(exe) or app_path(exe)


def looks_like_path(query: str) -> bool:
    q = _strip_quotes(query)
    return "\\" in q or "/" in q


def pick_start_app(apps: list[tuple[str, str]], query: str) -> tuple[str, str] | None:
    """Choose a Start-menu entry ``(name, app_id)`` for *query*.

    Matches the display name, ignoring case and a trailing ``.exe``: exact
    name first, then a unique substring. Returns ``None`` when nothing
    matches and raises :class:`WinMcpError` listing the candidates when
    several do.
    """
    q = _process_stem(_strip_quotes(query))
    if not q:
        return None
    exact = [a for a in apps if a[0].strip().lower() == q]
    if exact:
        return exact[0]
    partial = [a for a in apps if q in a[0].lower()]
    if len(partial) == 1:
        return partial[0]
    if partial:
        names = ", ".join(sorted({a[0] for a in partial})[:10])
        raise WinMcpError(f"Several programs match {query!r}: {names}. Use the full name.")
    return None


# ---------------------------------------------------------------------------
# Reading text (read_text)
# ---------------------------------------------------------------------------


def clean_document_text(raw: str) -> str:
    """Tidy a document's TextPattern text: one line per paragraph, no empty lines.

    Browsers put U+FFFC (object replacement) where images, buttons and form
    fields sit; on a typical page these are a third of all lines.
    """
    text = raw.replace("\r\n", "\n").replace("\r", "\n").replace("￼", "")
    return "\n".join(line.strip() for line in text.split("\n") if line.strip())


def page(text: str, offset: int, max_chars: int) -> str:
    """Return ``max_chars`` characters from *offset* with a hint how to read on."""
    total = len(text)
    offset = max(0, offset)
    if offset >= total and total:
        return f"(no more text: it has {total} characters)"
    chunk = text[offset : offset + max_chars]
    if offset:
        chunk = f"... (characters {offset}-{offset + len(chunk)} of {total})\n" + chunk
    if offset + max_chars < total:
        chunk += (
            f"\n... (truncated: {total - offset - max_chars} more characters; "
            f"call read_text again with offset={offset + max_chars})"
        )
    return chunk


# ---------------------------------------------------------------------------
# Pointer positions (click_at / drag)
# ---------------------------------------------------------------------------

POINT_HELP = (
    "Positions are fractions of the element (or window): x 0 = left edge, 1 = right edge; "
    "y 0 = top, 1 = bottom; e.g. [0.5, 0.5] is the centre."
)
_NUMBER = re.compile(r"-?\d+(?:\.\d+)?")


def parse_points(points: Any) -> list[tuple[float, float]]:
    """Accept ``[[x, y], ...]``, ``[{"x":..,"y":..}, ...]`` or a string of numbers.

    Small models send all of these; anything else raises :class:`WinMcpError`.
    """
    pairs: list[tuple[float, float]] = []
    if isinstance(points, str):
        nums = [float(n) for n in _NUMBER.findall(points)]
        if len(nums) % 2:
            raise WinMcpError(f"Points need x and y for each position. {POINT_HELP}")
        pairs = list(zip(nums[0::2], nums[1::2], strict=True))
    elif isinstance(points, (list, tuple)):
        for p in points:
            if isinstance(p, dict) and "x" in p and "y" in p:
                pairs.append((float(p["x"]), float(p["y"])))
            elif isinstance(p, (list, tuple)) and len(p) == 2:
                pairs.append((float(p[0]), float(p[1])))
            else:
                raise WinMcpError(f"Each point must be [x, y], got {p!r}. {POINT_HELP}")
    else:
        raise WinMcpError(f"Points must be a list like [[0.1, 0.2], [0.8, 0.2]]. {POINT_HELP}")
    if not pairs:
        raise WinMcpError(f"No points given. {POINT_HELP}")
    return pairs


def to_pixels(
    rect: tuple[int, int, int, int], points: list[tuple[float, float]]
) -> list[tuple[int, int]]:
    """Map fractional *points* into the screen rectangle ``(left, top, right, bottom)``.

    0 and 1 land on the first and last pixel inside the rectangle. Values a
    little outside 0..1 (rounding) are clamped; clearly wrong ones are refused,
    including percentages or pixel coordinates.
    """
    left, top, right, bottom = rect
    w, h = right - left, bottom - top
    if w <= 0 or h <= 0:
        raise WinMcpError("The element has no visible area, so it cannot be pointed at.")
    out = []
    for x, y in points:
        if not (-0.02 <= x <= 1.02 and -0.02 <= y <= 1.02):
            raise WinMcpError(f"Position [{x:g}, {y:g}] is outside 0..1. {POINT_HELP}")
        x, y = min(max(x, 0.0), 1.0), min(max(y, 0.0), 1.0)
        out.append((left + round(x * (w - 1)), top + round(y * (h - 1))))
    return out


def interpolate(path: list[tuple[int, int]], step: int = 8) -> list[tuple[int, int]]:
    """Insert points so consecutive positions are at most *step* pixels apart.

    Drawing programs only see the mouse moves they receive; without these a
    freehand stroke would become straight segments or vanish.
    """
    if len(path) < 2:
        return list(path)
    out = [path[0]]
    for (x0, y0), (x1, y1) in itertools.pairwise(path):
        n = max(1, int(max(abs(x1 - x0), abs(y1 - y0)) // max(1, step)))
        for i in range(1, n + 1):
            out.append((round(x0 + (x1 - x0) * i / n), round(y0 + (y1 - y0) * i / n)))
    return out


def intersect(
    a: tuple[int, int, int, int], b: tuple[int, int, int, int]
) -> tuple[int, int, int, int] | None:
    """Overlap of two screen rectangles ``(left, top, right, bottom)``, or ``None``."""
    r = (max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3]))
    return r if r[2] > r[0] and r[3] > r[1] else None


def free_area(
    work: tuple[int, int, int, int],
    blockers: list[tuple[int, int, int, int]],
    min_size: tuple[int, int] = (640, 480),
) -> tuple[int, int, int, int] | None:
    """Largest part of the work area left of, right of, above or below all
    *blockers*, or ``None`` if it is smaller than *min_size*."""
    bl = min(b[0] for b in blockers)
    bt = min(b[1] for b in blockers)
    br = max(b[2] for b in blockers)
    bb = max(b[3] for b in blockers)
    sides = [
        (work[0], work[1], min(bl, work[2]), work[3]),  # left
        (max(br, work[0]), work[1], work[2], work[3]),  # right
        (work[0], work[1], work[2], min(bt, work[3])),  # above
        (work[0], max(bb, work[1]), work[2], work[3]),  # below
    ]
    best = max(sides, key=lambda r: max(0, r[2] - r[0]) * max(0, r[3] - r[1]))
    if best[2] - best[0] < min_size[0] or best[3] - best[1] < min_size[1]:
        return None
    return best


# ---------------------------------------------------------------------------
# Colours (paint_draw, color_map)
# ---------------------------------------------------------------------------

# Names a model may use for a colour (English, German, Chinese). The first block
# also names what color_map reports, so it is kept short and distinct.
_REPORT_COLORS: dict[str, tuple[int, int, int]] = {
    "black": (0, 0, 0),
    "dark gray": (64, 64, 64),
    "gray": (128, 128, 128),
    "light gray": (192, 192, 192),
    "white": (255, 255, 255),
    "dark red": (139, 0, 0),
    "red": (220, 30, 30),
    "pink": (255, 150, 190),
    "orange": (255, 140, 0),
    "yellow": (255, 230, 0),
    "beige": (240, 225, 180),
    "brown": (140, 80, 30),
    "dark green": (0, 100, 30),
    "green": (40, 170, 60),
    "light green": (150, 230, 120),
    "turquoise": (0, 180, 200),
    "light blue": (150, 210, 240),
    "blue": (30, 90, 230),
    "dark blue": (10, 20, 120),
    "dark purple": (50, 25, 85),
    "purple": (130, 40, 160),
    "violet": (180, 130, 230),
}
_MORE_COLORS: dict[str, tuple[int, int, int]] = {
    "gold": (255, 195, 15),
    "light yellow": (255, 245, 170),
    "dark orange": (240, 100, 0),
    "salmon": (250, 128, 114),
    "peach": (255, 200, 160),
    "sky blue": (135, 206, 235),
    "navy": (0, 30, 90),
    "cyan": (0, 230, 240),
    "teal": (0, 128, 128),
    "lime": (180, 230, 30),
    "olive": (128, 128, 0),
    "magenta": (255, 0, 255),
    "lavender": (200, 190, 230),
    "sand": (225, 200, 140),
    "silver": (192, 192, 192),
    "grey": (128, 128, 128),
    "dark grey": (64, 64, 64),
    "light grey": (192, 192, 192),
    "rose": (255, 102, 160),
}
_COLOR_ALIASES: dict[str, str] = {
    # German
    "schwarz": "black",
    "weiß": "white",
    "weiss": "white",
    "grau": "gray",
    "hellgrau": "light gray",
    "dunkelgrau": "dark gray",
    "rot": "red",
    "dunkelrot": "dark red",
    "rosa": "pink",
    "gelb": "yellow",
    "hellgelb": "light yellow",
    "dunkelorange": "dark orange",
    "braun": "brown",
    "grün": "green",
    "gruen": "green",
    "dunkelgrün": "dark green",
    "dunkelgruen": "dark green",
    "hellgrün": "light green",
    "hellgruen": "light green",
    "türkis": "turquoise",
    "tuerkis": "turquoise",
    "hellblau": "light blue",
    "himmelblau": "sky blue",
    "blau": "blue",
    "dunkelblau": "dark blue",
    "marineblau": "navy",
    "lila": "purple",
    "violett": "violet",
    "silber": "silver",
    "lachs": "salmon",
    "pfirsich": "peach",
    "sandfarben": "sand",
    # Chinese
    "黑": "black",
    "黑色": "black",
    "白": "white",
    "白色": "white",
    "灰": "gray",
    "灰色": "gray",
    "红": "red",
    "红色": "red",
    "粉": "pink",
    "粉色": "pink",
    "橙": "orange",
    "橙色": "orange",
    "黄": "yellow",
    "黄色": "yellow",
    "金": "gold",
    "金色": "gold",
    "棕": "brown",
    "棕色": "brown",
    "绿": "green",
    "绿色": "green",
    "深绿": "dark green",
    "浅绿": "light green",
    "蓝": "blue",
    "蓝色": "blue",
    "天蓝": "sky blue",
    "天蓝色": "sky blue",
    "浅蓝": "light blue",
    "深蓝": "dark blue",
    "紫": "purple",
    "紫色": "purple",
    "青": "turquoise",
    "米色": "beige",
}
_HEX = re.compile(r"^#?([0-9a-f]{6}|[0-9a-f]{3})$", re.IGNORECASE)
_RGB = re.compile(r"^rgb\s*\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*\)$", re.IGNORECASE)


def parse_color(value: Any) -> tuple[int, int, int]:
    """``"#ff8800"``, ``"f80"``, ``"rgb(255,136,0)"``, ``[255,136,0]`` or a name
    (English, German, Chinese; ``darkblue`` = ``dark blue``) -> RGB."""
    if isinstance(value, (list, tuple)) and len(value) == 3:
        try:
            rgb = tuple(int(c) for c in value)
        except (TypeError, ValueError):
            rgb = ()
        if len(rgb) == 3 and all(0 <= c <= 255 for c in rgb):
            return rgb  # type: ignore[return-value]
    s = str(value).strip().lower()
    if m := _HEX.match(s):
        h = m.group(1)
        h = "".join(c * 2 for c in h) if len(h) == 3 else h
        return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))
    if m := _RGB.match(s):
        rgb = tuple(int(g) for g in m.groups())
        if all(0 <= c <= 255 for c in rgb):
            return rgb  # type: ignore[return-value]
    name = " ".join(s.replace("-", " ").replace("_", " ").split())
    name = _COLOR_ALIASES.get(name, name)
    for table in (_REPORT_COLORS, _MORE_COLORS):
        if name in table:
            return table[name]
        squeezed = name.replace(" ", "")
        for key, rgb in table.items():
            if key.replace(" ", "") == squeezed:
                return rgb
    raise WinMcpError(
        f"Unknown colour {value!r}. Use a hex code like '#ff8800' or a name such as "
        "red, orange, yellow, gold, green, blue, light blue, dark blue, purple, pink, "
        "brown, black, white, gray."
    )


def hex_color(rgb: tuple[int, int, int]) -> str:
    return "{:02X}{:02X}{:02X}".format(*rgb)


def _distance(a: tuple[int, int, int], b: tuple[int, int, int]) -> float:
    """Perceptual-ish RGB distance ("redmean")."""
    rm = (a[0] + b[0]) / 2
    dr, dg, db = a[0] - b[0], a[1] - b[1], a[2] - b[2]
    return (2 + rm / 256) * dr * dr + 4 * dg * dg + (2 + (255 - rm) / 256) * db * db


def color_name(rgb: tuple[int, int, int]) -> str:
    """The nearest of the names color_map reports."""
    return min(_REPORT_COLORS, key=lambda n: _distance(_REPORT_COLORS[n], rgb))


def color_map(width: int, height: int, bgra: bytes, columns: int = 12, rows: int = 8) -> str:
    """Describe a picture as a grid of colour names, for models that cannot see images.

    Each cell shows its most frequent colour as a letter; the legend gives the
    letters' names and share of the whole picture.
    """
    columns, rows = max(1, min(columns, 40)), max(1, min(rows, 30))
    if width <= 0 or height <= 0:
        raise WinMcpError("The picture is empty.")
    cache: dict[tuple[int, int, int], str] = {}
    total: dict[str, int] = {}
    cells: list[list[str]] = []
    for r in range(rows):
        y0, y1 = r * height // rows, max(r * height // rows + 1, (r + 1) * height // rows)
        line = []
        for c in range(columns):
            x0, x1 = c * width // columns, max(c * width // columns + 1, (c + 1) * width // columns)
            sy, sx = max(1, (y1 - y0) // 6), max(1, (x1 - x0) // 6)
            counts: dict[str, int] = {}
            for y in range(y0, min(y1, height), sy):
                base = y * width * 4
                for x in range(x0, min(x1, width), sx):
                    i = base + x * 4
                    rgb = (bgra[i + 2], bgra[i + 1], bgra[i])
                    name = cache.get(rgb)
                    if name is None:
                        name = cache[rgb] = color_name(rgb)
                    counts[name] = counts.get(name, 0) + 1
            for name, n in counts.items():
                total[name] = total.get(name, 0) + n
            line.append(max(counts, key=lambda n: counts[n]) if counts else "white")
        cells.append(line)
    ranked = sorted(total, key=lambda n: -total[n])
    letters = {name: "ABCDEFGHIJKLMNOPQRSTUVWXYZ"[i] for i, name in enumerate(ranked[:26])}
    all_px = sum(total.values()) or 1
    grid = "\n".join(" ".join(letters.get(n, "?") for n in line) for line in cells)
    legend = ", ".join(f"{letters[n]} = {n} {round(100 * total[n] / all_px)}%" for n in ranked[:26])
    return (
        f"Colours in {columns} columns (left to right) x {rows} rows (top to bottom):\n"
        f"{grid}\n{legend}"
    )


# ---------------------------------------------------------------------------
# Shapes for paint_draw
# ---------------------------------------------------------------------------

SHAPE_KINDS = ("rectangle", "oval", "circle", "triangle", "line", "brush", "fill")
_SHAPE_ALIASES = {
    "rect": "rectangle",
    "square": "rectangle",
    "box": "rectangle",
    "ellipse": "oval",
    "stroke": "brush",
    "freehand": "brush",
    "path": "brush",
    "pencil": "brush",
    "curve": "brush",
    "polyline": "brush",
    "bucket": "fill",
    "flood": "fill",
    "flood_fill": "fill",
    "rechteck": "rectangle",
    "kreis": "circle",
    "dreieck": "triangle",
    "linie": "line",
    "pinsel": "brush",
    "füllen": "fill",
}
SHAPES_HELP = (
    "Each shape is an object with 'shape' and 'color' (name or '#rrggbb'); positions "
    "are fractions of the picture (x 0 = left .. 1 = right, y 0 = top .. 1 = bottom). "
    "rectangle / oval / triangle: 'from' and 'to' corners, filled unless 'fill': false "
    "('fill' may also name a second colour for the inside; a triangle points up). "
    "circle: 'center' [x, y] and 'radius' (fraction of the picture height). "
    "line: 'from', 'to'. brush: 'points' [[x, y], ...] (freehand). "
    "fill: 'at' [x, y] floods the area there like the paint bucket."
)


@dataclass
class Shape:
    kind: str
    points: list[tuple[float, float]]
    color: tuple[int, int, int]
    fill: tuple[int, int, int] | None = None  # inside colour of a closed shape


def _point(value: Any, what: str) -> tuple[float, float]:
    pts = parse_points([value]) if not isinstance(value, str) else parse_points(value)
    if len(pts) != 1:
        raise WinMcpError(f"{what} must be one position [x, y].")
    x, y = pts[0]
    if not (-0.02 <= x <= 1.02 and -0.02 <= y <= 1.02):
        raise WinMcpError(f"{what} [{x:g}, {y:g}] is outside 0..1. {POINT_HELP}")
    return (min(max(x, 0.0), 1.0), min(max(y, 0.0), 1.0))


def parse_shapes(shapes: Any, aspect: float = 1.0) -> list[Shape]:
    """Validate paint_draw's shapes. *aspect* = picture width / height (for circles)."""
    if isinstance(shapes, str):
        try:
            shapes = json.loads(shapes)
        except ValueError:
            raise WinMcpError(f"shapes must be a list of objects. {SHAPES_HELP}") from None
    if isinstance(shapes, dict):
        shapes = [shapes]
    if not isinstance(shapes, list) or not shapes:
        raise WinMcpError(f"shapes must be a non-empty list. {SHAPES_HELP}")
    out: list[Shape] = []
    for n, spec in enumerate(shapes, 1):
        if not isinstance(spec, dict):
            raise WinMcpError(f"Shape {n} is not an object. {SHAPES_HELP}")
        raw = str(spec.get("shape") or spec.get("type") or spec.get("kind") or "").strip().lower()
        kind = _SHAPE_ALIASES.get(raw, raw)
        if kind not in SHAPE_KINDS:
            raise WinMcpError(
                f"Shape {n}: unknown shape {raw!r}; use one of {', '.join(SHAPE_KINDS)}."
            )
        try:
            color = parse_color(spec.get("color") or spec.get("colour") or "black")
            fill_spec = spec.get("fill", True)
            fill: tuple[int, int, int] | None = None
            if kind in ("rectangle", "oval", "circle", "triangle"):
                if fill_spec is True or (
                    isinstance(fill_spec, str) and fill_spec.lower() in ("true", "yes", "solid", "")
                ):
                    fill = color
                elif fill_spec not in (False, None) and str(fill_spec).lower() not in (
                    "false",
                    "no",
                    "none",
                ):
                    fill = parse_color(fill_spec)
            if kind == "circle":
                cx, cy = _point(spec.get("center") or spec.get("at"), "center")
                r = float(spec.get("radius") or 0)
                if not 0 < r <= 1:
                    raise WinMcpError("radius must be a fraction of the picture height, e.g. 0.1.")
                rx = r / max(aspect, 0.01)
                points = [
                    (max(0.0, cx - rx), max(0.0, cy - r)),
                    (min(1.0, cx + rx), min(1.0, cy + r)),
                ]
            elif kind == "fill":
                points = [_point(spec.get("at") or spec.get("point") or spec.get("from"), "at")]
            elif kind == "brush":
                pts = spec.get("points")
                if pts is None and "from" in spec:
                    pts = [spec.get("from"), spec.get("to")]
                points = [_point(p, "point") for p in parse_points(pts)]
                if len(points) < 2:
                    raise WinMcpError("brush needs at least two points.")
            else:
                start = spec.get("from") or spec.get("start")
                end = spec.get("to") or spec.get("end")
                if (start is None or end is None) and isinstance(spec.get("points"), list):
                    pts = parse_points(spec["points"])
                    if len(pts) == 2:
                        start, end = list(pts[0]), list(pts[1])
                if start is None or end is None:
                    raise WinMcpError(f"{kind} needs 'from' and 'to' positions.")
                points = [_point(start, "from"), _point(end, "to")]
        except WinMcpError as exc:
            raise WinMcpError(f"Shape {n} ({kind}): {exc}") from None
        except (TypeError, ValueError):
            raise WinMcpError(f"Shape {n} ({kind}) has a malformed value. {SHAPES_HELP}") from None
        out.append(Shape(kind, points, color, fill))
    return out


def canvas_handles(rect: tuple[int, int, int, int]) -> list[tuple[int, int]]:
    """Where a paint program puts the resize handles of its canvas: corners and the
    middle of each edge."""
    left, top, right, bottom = rect
    r, b = right - 1, bottom - 1
    mx, my = (left + r) // 2, (top + b) // 2
    return [(left, top), (mx, top), (r, top), (left, my), (r, my), (left, b), (mx, b), (r, b)]


def plan_strokes(
    kind: str,
    path: list[tuple[int, int]],
    rect: tuple[int, int, int, int],
    radius: int = 24,
    overshoot: int = 6,
) -> list[list[tuple[int, int]]]:
    """Mouse paths that draw *path* on a canvas at screen *rect* without touching
    its resize handles.

    A drag that starts near a handle resizes the canvas instead of drawing, so
    every drag starts at a safe point: the other end, the other diagonal of a
    rectangle, or - for a rectangle across whole corners - two halves that start
    on an edge between the handles. Ends on the border are pushed a little
    outside so the shape covers the edge (the program clips it).
    """
    left, top, right, bottom = rect
    handles = canvas_handles(rect)

    def unsafe(p: tuple[int, int]) -> bool:
        return any((p[0] - h[0]) ** 2 + (p[1] - h[1]) ** 2 < radius * radius for h in handles)

    def outward(p: tuple[int, int]) -> tuple[int, int]:
        x, y = p
        if x <= left:
            x = left - overshoot
        elif x >= right - 1:
            x = right - 1 + overshoot
        if y <= top:
            y = top - overshoot
        elif y >= bottom - 1:
            y = bottom - 1 + overshoot
        return (x, y)

    def nudge(p: tuple[int, int]) -> tuple[int, int]:
        """Move *p* towards the canvas centre until it is clear of the handles."""
        cx, cy = (left + right) // 2, (top + bottom) // 2
        x, y = float(p[0]), float(p[1])
        dist = max(1.0, ((cx - x) ** 2 + (cy - y) ** 2) ** 0.5)
        for _ in range(int(dist // 2)):
            if not unsafe((round(x), round(y))):
                break
            x += 2 * (cx - x) / dist
            y += 2 * (cy - y) / dist
        return (round(x), round(y))

    if kind == "brush" or len(path) > 2:
        start = path[0] if not unsafe(path[0]) else nudge(path[0])
        return [[start, *path[1:]]]
    a, b = path[0], path[-1]
    tries = [(a, b), (b, a)]
    if kind == "rectangle":
        tries += [((b[0], a[1]), (a[0], b[1])), ((a[0], b[1]), (b[0], a[1]))]
    for s, e in tries:
        if not unsafe(s):
            return [[s, outward(e)]]
    if kind == "rectangle":
        x0, x1 = sorted((a[0], b[0]))
        y0, y1 = sorted((a[1], b[1]))
        for t in (0.25, 0.75, 0.375, 0.625, 0.125, 0.875):
            xs = round(x0 + (x1 - x0) * t)
            for ys, yo in ((y0, y1), (y1, y0)):
                if not unsafe((xs, ys)):
                    return [[(xs, ys), outward((x0, yo))], [(xs, ys), outward((x1, yo))]]
    return [[nudge(a), outward(b)]]


def encode_png(width: int, height: int, bgra: bytes) -> bytes:
    """Encode top-down 32-bit BGRA pixels as an RGB PNG (stdlib only)."""
    n = width * height
    rgb = bytearray(n * 3)
    rgb[0::3] = bgra[2::4]
    rgb[1::3] = bgra[1::4]
    rgb[2::3] = bgra[0::4]
    stride = width * 3
    raw = b"".join(b"\x00" + rgb[y * stride : (y + 1) * stride] for y in range(height))

    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data))

    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(raw, 6))
        + chunk(b"IEND", b"")
    )
