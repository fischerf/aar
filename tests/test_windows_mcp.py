"""Unit tests for the platform-independent part of tools/windows_mcp (runs everywhere)."""

from __future__ import annotations

import itertools
import struct
import sys
import types
import zlib
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

from windows_mcp.core import (
    GATE_ENV,
    Gate,
    NodeInfo,
    Snapshot,
    WindowInfo,
    WinMcpError,
    canvas_handles,
    clean_document_text,
    clean_text,
    color_map,
    color_name,
    encode_png,
    ensure_fresh,
    escape_for_typing,
    find_window,
    free_area,
    hex_color,
    interpolate,
    intersect,
    load_gate,
    looks_like_path,
    lookup_id,
    match_selector,
    page,
    parse_color,
    parse_element,
    parse_handle,
    parse_points,
    parse_shapes,
    pick_start_app,
    plan_strokes,
    render_tree,
    resolve_program,
    to_pixels,
)

# ---------------------------------------------------------------------------
# Window matching
# ---------------------------------------------------------------------------

WINDOWS = [
    WindowInfo(100, "Untitled - Notepad", "Notepad.exe", 1),
    WindowInfo(200, "Budget.xlsx - Excel", "EXCEL.EXE", 2),
    WindowInfo(300, "Report.docx - Word", "WINWORD.EXE", 3),
    WindowInfo(400, "Report.docx - Word (2)", "WINWORD.EXE", 3),
]


def test_parse_handle():
    assert parse_handle("123") == 123
    assert parse_handle(" 0x1F ") == 31
    assert parse_handle("Notepad") is None


def test_find_window_by_handle_title_and_process():
    assert find_window(WINDOWS, "200").handle == 200
    assert find_window(WINDOWS, "0xC8").handle == 200
    assert find_window(WINDOWS, "notepad").handle == 100
    assert find_window(WINDOWS, "BUDGET").handle == 200
    assert find_window(WINDOWS, "excel.exe").handle == 200


def test_find_window_exact_title_beats_substring():
    assert find_window(WINDOWS, "report.docx - word").handle == 300


def test_find_window_ambiguous_lists_candidates():
    with pytest.raises(WinMcpError) as exc:
        find_window(WINDOWS, "Report")
    assert "2 windows match" in str(exc.value) and "300" in str(exc.value)


def test_find_window_ignores_invisible_characters_and_dash_kinds():
    # Edge puts a zero-width space into its title; models type it without.
    edge = WindowInfo(500, "Neuer Tab - Profil 1 – Microsoft\u200b Edge", "msedge.exe", 5)
    windows = [*WINDOWS, edge]
    assert find_window(windows, "Neuer Tab - Profil 1 – Microsoft Edge").handle == 500
    assert find_window(windows, "Neuer Tab - Profil 1 - Microsoft Edge").handle == 500
    assert find_window(windows, "microsoft  edge").handle == 500
    assert "\u200b" not in edge.line() and "Microsoft Edge" in edge.line()


def test_find_window_missing():
    with pytest.raises(WinMcpError, match="list_windows"):
        find_window(WINDOWS, "Paint")
    with pytest.raises(WinMcpError, match="handle 999"):
        find_window(WINDOWS, "999")


# ---------------------------------------------------------------------------
# Gate (what the host allows right now)
# ---------------------------------------------------------------------------

GATE_FILE = {
    "enabled": True,
    "blocked": {"msedge": "browser", "Chrome.EXE": "browser", "aar-desktop": "own"},
    "blockUrls": True,
    "messages": {"off": "Switched off [off]", "browser": "No browser [browser]", "urls": "No web"},
}
EDGE = WindowInfo(500, "Inbox (3) - Mail - Microsoft Edge", "msedge.exe", 5)


def _gate_file(tmp_path, data) -> str:
    import json

    path = tmp_path / "gate.json"
    path.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")
    return str(path)


def test_no_gate_file_means_no_limits():
    gate = load_gate(None)
    gate.check()
    gate.program("https://example.org")
    assert gate.window(EDGE) is EDGE
    assert gate.split([EDGE]) == ([EDGE], [])


def test_gate_fails_closed(tmp_path):
    for broken in ("", "{", "[]", '{"enabled": true, "blocked": ["msedge"]}', '{"enabled": "yes"}'):
        gate = load_gate(_gate_file(tmp_path, broken))
        with pytest.raises(WinMcpError, match="switched off"):
            gate.check()
    with pytest.raises(WinMcpError, match="switched off"):
        load_gate(str(tmp_path / "gone.json")).check()
    # The host's own wording reaches the model.
    off = load_gate(_gate_file(tmp_path, {**GATE_FILE, "enabled": False}))
    with pytest.raises(WinMcpError, match=r"Switched off \[off\]"):
        off.check()


def test_gate_keeps_tools_away_from_blocked_programs(tmp_path):
    gate = load_gate(_gate_file(tmp_path, GATE_FILE))
    gate.check()
    assert gate.window(WINDOWS[0]) is WINDOWS[0]
    with pytest.raises(WinMcpError, match=r"No browser \[browser\]"):
        gate.window(EDGE)
    # Process names in any spelling, with or without path and .exe.
    for name in (
        "msedge",
        "MSEdge.exe",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        '"chrome"',
    ):
        with pytest.raises(WinMcpError, match="No browser"):
            gate.program(name)
    # A reason without its own message gets the general one.
    with pytest.raises(WinMcpError, match="must not touch this program"):
        gate.program("aar-desktop.exe")
    for url in ("https://example.org", "HTTP://x", "www.example.org", "microsoft-edge:https://x"):
        with pytest.raises(WinMcpError, match="No web"):
            gate.program(url)
    for fine in ("notepad", "Excel", r"C:\Users\x\Documents\httpd notes.txt", "mspaint.exe"):
        gate.program(fine)
    # Titles of blocked windows stay private; the model learns why they are missing.
    shown, notes = gate.split([WINDOWS[0], EDGE, EDGE])
    assert shown == [WINDOWS[0]]
    assert notes == ["(2 window(s) not listed: No browser [browser])"]


def test_gate_without_url_block_allows_addresses():
    Gate(blocked={"msedge": "browser"}).program("https://example.org")


# ---------------------------------------------------------------------------
# Tree rendering (fake backend: nested dicts)
# ---------------------------------------------------------------------------


def node(ctype, name="", aid="", value=None, states=(), children=()):
    # Like the UIA backend's describe(): names go through clean_text.
    info = NodeInfo(ctype, clean_text(name), aid, value, list(states))
    return {"info": info, "children": list(children)}


def render(root, **kw):
    return render_tree(root, lambda n: n["info"], lambda n: n["children"], **kw)


TREE = node(
    "Window",
    "Untitled - Notepad",
    children=[
        node("Pane", children=[node("Document", "Text editor", value="hello")]),
        node(
            "MenuBar",
            aid="MenuBar",
            children=[
                node(
                    "MenuItem",
                    "File",
                    "File",
                    states=["collapsed"],
                    children=[node("Text", "File")],
                ),
                node("MenuItem", "Edit", "Edit"),
            ],
        ),
        node("Button", "", "CloseButton", children=[node("Image")]),
        node("Text", ""),
        node("CheckBox", "Word wrap", states=["off", "disabled"]),
    ],
)


def test_render_flattens_structure_and_drops_noise():
    text, snap = render(TREE)
    lines = text.splitlines()
    assert lines[0] == 'Window "Untitled - Notepad"'
    assert lines[1] == 'e1 Document "Text editor" value="hello"'  # Pane flattened away
    assert lines[2] == "e2 MenuBar #MenuBar"
    assert lines[3] == '  e3 MenuItem "File" [collapsed]'  # automation id == name omitted
    assert lines[5] == "e5 Button #CloseButton"  # glyph-only name removed
    assert lines[6] == 'e6 CheckBox "Word wrap" [off,disabled]'
    assert len(lines) == 7  # repeated label and empty Text dropped
    assert set(snap.elements) == {f"e{i}" for i in range(1, 7)}
    assert snap.elements["e3"][0].name == "File"


def test_render_max_depth_reports_hidden_children():
    text, _ = render(TREE, max_depth=1)
    assert "e2 MenuBar #MenuBar (+2 children, raise max_depth)" in text
    assert "MenuItem" not in text


def test_render_max_nodes_truncates():
    text, snap = render(TREE, max_nodes=2)
    assert len(snap.elements) == 2
    assert "truncated after 2 elements" in text


def test_render_empty_window_hint():
    text, snap = render(node("Window", "Game"))
    assert "no accessible controls" in text
    assert not snap.elements


def test_render_max_visits_bounds_walk():
    wide = node("Window", "Grid", children=[node("Pane") for _ in range(1000)])
    text, _ = render(wide, max_nodes=10, max_visits=50)
    assert "truncated" in text


def test_clean_text():
    assert clean_text("  a\n b\tc ") == "a b c"
    assert clean_text(" Bold") == "Bold"
    assert clean_text("x" * 100, limit=10) == "x" * 9 + "…"
    assert clean_text(None) == ""


# ---------------------------------------------------------------------------
# Element addressing
# ---------------------------------------------------------------------------


def test_parse_element_ids():
    assert parse_element("e12") == ("id", "e12")
    assert parse_element("E7") == ("id", "e7")
    assert parse_element("3") == ("id", "e3")


def test_parse_element_selectors():
    assert parse_element("Save") == ("selector", {"name": "Save"})
    assert parse_element("type=ButtonControl; name=OK") == (
        "selector",
        {"control_type": "Button", "name": "OK"},
    )
    assert parse_element("automation_id=SettingsButton") == (
        "selector",
        {"automation_id": "SettingsButton"},
    )
    # An "=" inside a name that is not a selector key stays a name.
    assert parse_element("a=b") == ("selector", {"name": "a=b"})
    with pytest.raises(WinMcpError):
        parse_element("  ")


def test_lookup_id_errors_tell_model_what_to_do():
    with pytest.raises(WinMcpError, match="get_ui_tree"):
        lookup_id(None, "e1")
    snap = Snapshot({"e1": (NodeInfo("Button", "OK"), object())})
    assert lookup_id(snap, "e1")[0].name == "OK"
    with pytest.raises(WinMcpError, match="e1..e1"):
        lookup_id(snap, "e5")


CANDIDATES = [
    (NodeInfo("Button", "Save"), "save"),
    (NodeInfo("Button", "Save as..."), "saveas"),
    (NodeInfo("MenuItem", "Save"), "menusave"),
    (NodeInfo("Edit", "File name", "FileNameBox"), "edit"),
]


def test_match_selector():
    assert match_selector(CANDIDATES, {"name": "save", "control_type": "Button"})[1] == "save"
    assert match_selector(CANDIDATES, {"name": "save as"})[1] == "saveas"  # substring
    assert match_selector(CANDIDATES, {"automation_id": "filenamebox"})[1] == "edit"
    with pytest.raises(WinMcpError, match="2 elements match"):
        match_selector(CANDIDATES, {"name": "Save"})
    with pytest.raises(WinMcpError, match="No element matches"):
        match_selector(CANDIDATES, {"name": "Print"})


def test_ensure_fresh():
    info = NodeInfo("Button", "OK", "ok")
    ensure_fresh("e1", info, NodeInfo("Button", "OK", "ok", states=["disabled"]))
    with pytest.raises(WinMcpError, match="no longer available"):
        ensure_fresh("e1", info, NodeInfo("Button", "Cancel", "cancel"))
    with pytest.raises(WinMcpError, match="get_ui_tree again"):
        ensure_fresh("e1", info, None)


# ---------------------------------------------------------------------------
# Misc
# ---------------------------------------------------------------------------


def test_escape_for_typing():
    assert escape_for_typing("a{b}(c)\r\nd\te") == "a{{}b{}}{(}c{)}{Enter}d{Tab}e"


def test_pick_start_app():
    apps = [
        ("Calculator", "calc!App"),
        ("Calendar", "cal!App"),
        ("Paint", "paint!App"),
        ("Notepad", "notepad!App"),
    ]
    assert pick_start_app(apps, "calculator") == ("Calculator", "calc!App")
    assert pick_start_app(apps, "pai") == ("Paint", "paint!App")
    assert pick_start_app(apps, "notepad.exe") == ("Notepad", "notepad!App")  # .exe ignored
    assert pick_start_app(apps, '"Notepad"') == ("Notepad", "notepad!App")
    assert pick_start_app(apps, "Excel") is None
    assert pick_start_app(apps, "  ") is None
    with pytest.raises(WinMcpError, match="Calculator, Calendar"):
        pick_start_app(apps, "cal")  # ambiguous: say which ones


def _resolver(files=(), on_path=None, app_paths=None):
    on_path = {k.lower(): v for k, v in (on_path or {}).items()}
    app_paths = {k.lower(): v for k, v in (app_paths or {}).items()}

    def resolve(query):
        return resolve_program(
            query,
            which=lambda n: on_path.get(n.lower()),
            app_path=lambda n: app_paths.get(n.lower()),
            isfile=lambda p: p in files,
        )

    return resolve


def test_resolve_program_order():
    resolve = _resolver(
        files={r"C:\Tools\x.exe"},
        on_path={"notepad": r"C:\Windows\notepad.exe"},
        app_paths={"excel.exe": r"C:\Office\EXCEL.EXE"},
    )
    assert resolve(r'"C:\Tools\x.exe"') == r"C:\Tools\x.exe"  # existing path, quotes ok
    assert resolve("notepad") == r"C:\Windows\notepad.exe"  # PATH
    assert resolve("excel") == r"C:\Office\EXCEL.EXE"  # App Paths (keyed by .exe name)
    assert resolve("EXCEL.EXE") == r"C:\Office\EXCEL.EXE"
    assert resolve("Calculator") is None  # left to the shell / Start menu
    assert resolve(r"C:\missing\app.exe") is None  # a missing path is not searched for
    assert resolve("") is None


def test_resolve_program_tries_exe_suffix_on_path():
    resolve = _resolver(on_path={"charmap.exe": r"C:\Windows\System32\charmap.exe"})
    assert resolve("charmap") == r"C:\Windows\System32\charmap.exe"
    assert looks_like_path(r"C:\x\y.exe") and looks_like_path("./run.exe")
    assert not looks_like_path("notepad.exe")


def test_encode_png_roundtrip():
    # 2x1 image: red, blue (BGRA input)
    png = encode_png(2, 1, bytes([0, 0, 255, 255, 255, 0, 0, 255]))
    assert png.startswith(b"\x89PNG\r\n\x1a\n")
    width, height = struct.unpack(">II", png[16:24])
    assert (width, height) == (2, 1)
    idat_len = struct.unpack(">I", png[33:37])[0]
    raw = zlib.decompress(png[41 : 41 + idat_len])
    assert raw == bytes([0, 255, 0, 0, 0, 0, 255])


def test_clean_document_text_drops_object_placeholders_and_blank_lines():
    raw = "Title\r\n￼\r\n  First paragraph.  \r\r\n￼Button\nLast"
    assert clean_document_text(raw) == "Title\nFirst paragraph.\nButton\nLast"


def test_page_tells_the_model_how_to_read_on():
    text = "abcdefghij"
    assert page(text, 0, 20) == text
    first = page(text, 0, 4)
    assert first.startswith("abcd\n") and "offset=4" in first and "6 more" in first
    middle = page(text, 4, 4)
    assert middle.splitlines()[1] == "efgh" and "characters 4-8 of 10" in middle
    assert "offset=8" in middle
    assert page(text, 8, 4).endswith("ij")
    assert "no more text" in page(text, 10, 4)


def test_parse_points_accepts_what_models_send():
    want = [(0.1, 0.2), (0.9, 0.2)]
    assert parse_points([[0.1, 0.2], [0.9, 0.2]]) == want
    assert parse_points([{"x": 0.1, "y": 0.2}, {"x": 0.9, "y": 0.2}]) == want
    assert parse_points("[[0.1, 0.2], [0.9, 0.2]]") == want
    assert parse_points("0.1,0.2 0.9,0.2") == want
    for bad in ([], [[1, 2, 3]], "0.1 0.2 0.3", 5):
        with pytest.raises(WinMcpError, match="0 = left edge"):
            parse_points(bad)


def test_to_pixels_maps_fractions_into_the_rectangle():
    rect = (100, 50, 300, 151)  # 200 x 101
    assert to_pixels(rect, [(0, 0), (1, 1), (0.5, 0.5)]) == [(100, 50), (299, 150), (200, 100)]
    assert to_pixels(rect, [(1.01, -0.01)]) == [(299, 50)]  # rounding noise is clamped
    with pytest.raises(WinMcpError, match="outside 0..1"):
        to_pixels(rect, [(50, 50)])  # percent / pixels are refused, not clamped
    with pytest.raises(WinMcpError, match="no visible area"):
        to_pixels((0, 0, 0, 10), [(0, 0)])


def test_interpolate_fills_gaps_for_freehand_strokes():
    assert interpolate([(0, 0)]) == [(0, 0)]
    path = interpolate([(0, 0), (40, 0), (40, 20)], step=10)
    assert path[0] == (0, 0) and path[-1] == (40, 20)
    assert (40, 0) in path
    gaps = [max(abs(b[0] - a[0]), abs(b[1] - a[1])) for a, b in itertools.pairwise(path)]
    assert max(gaps) <= 10 and len(path) == 7


def test_free_area_beside_a_chat_window():
    work = (0, 0, 1920, 1040)
    chat = [(1500, 380, 1900, 1020)]  # always-on-top chat bottom right
    assert free_area(work, chat) == (0, 0, 1500, 1040)  # left of it is the largest part
    assert free_area(work, [(0, 0, 1700, 1040)]) is None  # 220 px left over: too small
    top_bar = [(0, 0, 1920, 300)]
    assert free_area(work, top_bar) == (0, 300, 1920, 1040)


def test_intersect():
    assert intersect((0, 0, 10, 10), (5, 5, 20, 20)) == (5, 5, 10, 10)
    assert intersect((0, 0, 10, 10), (10, 0, 20, 10)) is None  # touching is not overlapping


# ---------------------------------------------------------------------------
# Colours and shapes (paint_draw, color_map)
# ---------------------------------------------------------------------------


def test_parse_color_accepts_hex_rgb_and_names_in_three_languages():
    assert parse_color("#FF8800") == parse_color("ff8800") == parse_color("f80") == (255, 136, 0)
    assert parse_color("rgb(1, 2, 3)") == parse_color([1, 2, 3]) == (1, 2, 3)
    assert parse_color("Dark Blue") == parse_color("darkblue") == parse_color("dunkelblau")
    assert parse_color("himmelblau") == parse_color("sky-blue") == parse_color("天蓝")
    assert parse_color("Weiß") == (255, 255, 255)
    assert hex_color((255, 136, 0)) == "FF8800"
    for bad in ("sunsetish", "#12345", [1, 2, 300], "rgb(1,2)"):
        with pytest.raises(WinMcpError, match="Unknown colour"):
            parse_color(bad)


def test_color_name_picks_the_nearest_report_colour():
    assert color_name((250, 250, 250)) == "white"
    assert color_name((255, 120, 10)) == "orange"
    assert color_name((20, 50, 110)) == "dark blue"
    assert color_name((250, 230, 30)) == "yellow"


def _bgra(width, height, pixel):
    """Top-down BGRA bytes from pixel(x, y) -> (r, g, b)."""
    out = bytearray()
    for y in range(height):
        for x in range(width):
            r, g, b = pixel(x, y)
            out += bytes((b, g, r, 255))
    return bytes(out)


def test_color_map_shows_where_the_colours_are():
    # Sky blue above, dark blue sea below, a yellow sun in the middle of the horizon.
    def pixel(x, y):
        if (x - 60) ** 2 + (y - 40) ** 2 < 22**2:
            return (255, 230, 0)
        return (150, 210, 240) if y < 40 else (10, 20, 120)

    text = color_map(120, 80, _bgra(120, 80, pixel), columns=6, rows=4)
    head, *grid, legend = text.splitlines()
    assert "6 columns" in head and "4 rows" in head
    letters = dict(part.split(" = ") for part in legend.split(", "))
    name = {k: v.rsplit(" ", 1)[0] for k, v in letters.items()}
    sky, sea = grid[0].split(), grid[3].split()
    assert {name[c] for c in sky} == {"light blue"}
    assert {name[c] for c in sea} == {"dark blue"}
    assert "yellow" in {name[c] for c in grid[1].split() + grid[2].split()}
    assert legend.startswith("A = ")  # most frequent first, with a share
    assert legend.split(", ")[0].endswith("%")


def test_parse_shapes_accepts_what_models_send():
    shapes = parse_shapes(
        [
            {"shape": "rectangle", "from": [0, 0], "to": [1, 0.6], "color": "skyblue"},
            {"type": "Kreis", "center": [0.5, 0.6], "radius": 0.1, "color": "#ffcc00"},
            {"shape": "oval", "from": [0.1, 0.1], "to": [0.2, 0.2], "color": "red", "fill": False},
            {
                "shape": "triangle",
                "points": [[0.2, 0.5], [0.4, 0.3]],
                "color": "brown",
                "fill": "green",
            },
            {"shape": "stroke", "points": [[0, 0.9], [0.5, 0.95], [1, 0.9]], "color": "white"},
            {"shape": "fill", "at": [0.5, 0.5], "colour": "blau"},
            {"shape": "line", "start": [0, 1], "end": [1, 0]},
        ],
        aspect=2.0,
    )
    rect, circle, oval, tri, brush, fill, line = shapes
    assert rect.kind == "rectangle" and rect.fill == rect.color  # filled by default
    assert circle.kind == "circle"
    # radius 0.1 of the height = 0.05 of a picture twice as wide as high
    (x0, y0), (x1, y1) = circle.points
    assert (round(x0, 3), round(y0, 3), round(x1, 3), round(y1, 3)) == (0.45, 0.5, 0.55, 0.7)
    assert oval.fill is None
    assert tri.points == [(0.2, 0.5), (0.4, 0.3)] and tri.fill == parse_color("green")
    assert brush.kind == "brush" and len(brush.points) == 3
    assert fill.points == [(0.5, 0.5)] and fill.color == parse_color("blue")
    assert line.color == (0, 0, 0) and line.fill is None
    assert parse_shapes('[{"shape": "rect", "from": [0,0], "to": [1,1], "color": "red"}]')


def test_parse_shapes_refuses_with_a_useful_message():
    cases = [
        ([], "non-empty list"),
        ([{"shape": "spiral", "color": "red"}], "unknown shape 'spiral'"),
        ([{"shape": "rectangle", "from": [0, 0], "color": "red"}], "needs 'from' and 'to'"),
        ([{"shape": "circle", "center": [0.5, 0.5], "radius": 5}], "radius"),
        ([{"shape": "line", "from": [0, 0], "to": [120, 40]}], "outside 0..1"),
        ([{"shape": "brush", "points": [[0.1, 0.1]]}], "at least two points"),
        ([{"shape": "oval", "from": [0, 0], "to": [1, 1], "color": "sunsetish"}], "colour"),
    ]
    for shapes, message in cases:
        with pytest.raises(WinMcpError, match=message):
            parse_shapes(shapes)
    with pytest.raises(WinMcpError, match="Shape 2"):
        parse_shapes([{"shape": "fill", "at": [0, 0]}, {"shape": "nope"}])


RECT = (100, 100, 501, 301)  # canvas on screen: 401 x 201 px, handles at x 100/300/500


def _near_handle(p, radius=24):
    return any((p[0] - h[0]) ** 2 + (p[1] - h[1]) ** 2 < radius**2 for h in canvas_handles(RECT))


def test_canvas_handles_are_corners_and_edge_middles():
    assert canvas_handles(RECT) == [
        (100, 100),
        (300, 100),
        (500, 100),
        (100, 200),
        (500, 200),
        (100, 300),
        (300, 300),
        (500, 300),
    ]


def test_plan_strokes_never_starts_on_a_resize_handle():
    # A sky band across the whole width: both left corners and both right corners are
    # handles, so it starts at its lower edge (inside) and ends beyond the top corner.
    (stroke,) = plan_strokes("rectangle", [(100, 100), (500, 160)], RECT)
    assert not _near_handle(stroke[0])
    assert stroke[0][1] == 160 and stroke[-1][1] < 100  # end pushed outside: covers the edge

    # The whole picture: two halves that start on the top edge between the handles.
    halves = plan_strokes("rectangle", [(100, 100), (500, 300)], RECT)
    assert len(halves) == 2
    for start, end in halves:
        assert not _near_handle(start) and start[1] == 100
        assert end[1] > 300  # beyond the bottom edge
    assert {halves[0][1][0] < 100, halves[1][1][0] > 500} == {True}

    # An oval from corner to corner cannot be split: its start moves inwards instead.
    (stroke,) = plan_strokes("oval", [(100, 100), (500, 300)], RECT)
    assert not _near_handle(stroke[0]) and stroke[-1] == (506, 306)

    # Nothing near a handle: unchanged.
    assert plan_strokes("line", [(150, 150), (250, 250)], RECT) == [[(150, 150), (250, 250)]]
    # A freehand stroke keeps its points, only a dangerous start moves.
    brush = plan_strokes("brush", [(300, 100), (320, 120), (340, 140)], RECT)[0]
    assert not _near_handle(brush[0]) and brush[1:] == [(320, 120), (340, 140)]


# ---------------------------------------------------------------------------
# Server (any OS: the UI Automation backend is replaced by tests/windows_mcp_fake.py)
# ---------------------------------------------------------------------------

READ_ONLY = {
    "list_windows",
    "focus_window",
    "get_ui_tree",
    "read_text",
    "screenshot",
    "color_map",
}
CHANGING = {
    "launch_app",
    "close_window",
    "click_element",
    "set_text",
    "send_keys",
    "click_at",
    "drag",
    "paint_draw",
}
REPO = Path(__file__).resolve().parents[1]

# Starts the real server module on top of the fake backend (used over stdio).
FAKE_SERVER = (
    "import sys; "
    f"sys.path[:0] = [{str(REPO / 'tools')!r}, {str(REPO)!r}]; "
    "from tests import windows_mcp_fake; windows_mcp_fake.install(); "
    "from windows_mcp.server import mcp; mcp.run(transport='stdio')"
)


@pytest.fixture()
def fake_server(monkeypatch):
    pytest.importorskip("mcp")
    import importlib

    import windows_mcp

    from tests import windows_mcp_fake

    monkeypatch.setitem(sys.modules, "windows_mcp.uia", windows_mcp_fake)
    monkeypatch.setattr(windows_mcp, "uia", windows_mcp_fake, raising=False)
    monkeypatch.delitem(sys.modules, "windows_mcp.server", raising=False)
    windows_mcp_fake.state.update(text="", calls=[])
    yield importlib.import_module("windows_mcp.server"), windows_mcp_fake.state
    sys.modules.pop("windows_mcp.server", None)


def _check_annotations(tools):
    assert set(tools) == READ_ONLY | CHANGING
    for name in READ_ONLY:
        a = tools[name].annotations
        assert a.readOnlyHint is True and a.destructiveHint is False, name
        assert a.title, name
    for name in CHANGING:
        a = tools[name].annotations
        assert a.readOnlyHint is False, name
        assert a.destructiveHint is (name not in ("launch_app", "paint_draw")), name
        assert a.title, name


async def test_server_tool_annotations(fake_server):
    server, _ = fake_server
    _check_annotations({t.name: t for t in await server.mcp.list_tools()})


async def test_server_parameter_descriptions_reach_the_schema(fake_server):
    server, _ = fake_server
    tools = {t.name: t for t in await server.mcp.list_tools()}
    props = tools["click_element"].inputSchema["properties"]
    assert props["window"]["description"].startswith("Window handle")
    assert "get_ui_tree" in props["element"]["description"]
    assert tools["click_element"].inputSchema["required"] == ["window", "element"]


async def test_server_errors_are_readable(fake_server):
    from mcp.server.fastmcp.exceptions import ToolError

    server, state = fake_server
    with pytest.raises(ToolError, match="No visible window matches 'Paint'"):
        await server.mcp.call_tool("focus_window", {"window": "Paint"})
    # Unexpected backend exceptions become one short line, not a traceback.
    with pytest.raises(ToolError, match="RuntimeError: COM went away"):
        await server.mcp.call_tool("click_element", {"window": "Notepad", "element": "boom"})
    await server.mcp.call_tool("click_element", {"window": "Notepad", "element": "e2"})
    assert state["calls"][-1] == ("click", "e2", "auto")


async def test_server_screenshot_returns_png(fake_server):
    server, _ = fake_server
    content = await server.mcp.call_tool("screenshot", {"window": "Notepad"})
    kinds = [c.type for c in content]
    assert kinds == ["image", "text"]
    assert content[0].mimeType == "image/png"
    assert "Untitled - Notepad" in content[1].text


async def test_paint_draw_returns_the_picture(fake_server, monkeypatch):
    """A vision model must see what it drew; others read the colour map."""
    from tests import windows_mcp_fake

    server, _ = fake_server
    drawn, widths = [], []

    class FakePaint:
        moved = False

        def __init__(self, handle):
            pass

        def area(self):
            return (0, 0, 400, 200)

        def draw(self, shape):
            drawn.append(shape)

        def commit(self):
            pass

        def canvas_size(self):
            return "400 x 200px"

    def capture(handle, max_width, crop=None):
        widths.append(max_width)
        return 12, 8, b"\x00\x00\xff\xff" * 96

    monkeypatch.setattr(server, "_paint", lambda: types.SimpleNamespace(Paint=FakePaint))
    monkeypatch.setattr(windows_mcp_fake, "capture", capture, raising=False)
    monkeypatch.setattr(windows_mcp_fake, "_require_foreground", lambda *a: None, raising=False)
    content = await server.mcp.call_tool(
        "paint_draw",
        {"window": "Notepad", "shapes": [{"shape": "fill", "at": [0.5, 0.5], "color": "red"}]},
    )
    assert [c.type for c in content] == ["image", "text"]
    assert content[0].mimeType == "image/png"
    assert "Drew 1 shape(s)" in content[1].text and "red 100%" in content[1].text
    assert len(drawn) == 1 and widths == [1024]
    assert "Look at the picture" in server.mcp.instructions


async def test_server_pointer_tools(fake_server):
    server, state = fake_server
    tools = {t.name: t for t in await server.mcp.list_tools()}
    assert "0 = left edge" in tools["drag"].inputSchema["properties"]["points"]["description"]
    assert tools["drag"].inputSchema["required"] == ["window", "points"]
    await server.mcp.call_tool(
        "drag", {"window": "Notepad", "points": [[0, 0.5], [1, 0.5]], "element": "e1"}
    )
    assert state["calls"][-1] == ("drag", [[0, 0.5], [1, 0.5]], "e1", "left")
    await server.mcp.call_tool("click_at", {"window": "Notepad", "x": 0.25, "y": 0.75})
    assert state["calls"][-1] == ("click_at", 0.25, 0.75, None, "click")


def _text(result) -> str:
    """Text of a tool result (newer MCP SDKs return ``(content, structured)``)."""
    content = result[0] if isinstance(result, tuple) else result
    return "\n".join(c.text for c in content if getattr(c, "text", None))


@pytest.fixture()
def gated(fake_server, tmp_path, monkeypatch):
    """The server with a gate file; ``write(...)`` changes what the host allows."""
    import json

    from tests import windows_mcp_fake

    path = tmp_path / "gate.json"
    monkeypatch.setenv(GATE_ENV, str(path))
    monkeypatch.setattr(windows_mcp_fake, "WINDOWS", [*windows_mcp_fake.WINDOWS, EDGE])

    def write(**changes):
        path.write_text(json.dumps({**GATE_FILE, **changes}), encoding="utf-8")

    server, state = fake_server
    return server, state, write


async def test_server_switched_off_refuses_every_tool(gated):
    from mcp.server.fastmcp.exceptions import ToolError

    server, state, write = gated
    calls = {
        "list_windows": {},
        "focus_window": {"window": "Notepad"},
        "launch_app": {"name_or_path": "notepad"},
        "close_window": {"window": "Notepad"},
        "get_ui_tree": {"window": "Notepad"},
        "click_element": {"window": "Notepad", "element": "e2"},
        "set_text": {"window": "Notepad", "element": "e1", "text": "x"},
        "send_keys": {"window": "Notepad", "keys": "a"},
        "click_at": {"window": "Notepad", "x": 0.5, "y": 0.5},
        "drag": {"window": "Notepad", "points": [[0, 0], [1, 1]]},
        "read_text": {"window": "Notepad"},
        "screenshot": {"window": "Notepad"},
        "color_map": {"window": "Notepad"},
        "paint_draw": {"shapes": [{"shape": "fill", "at": [0.5, 0.5], "color": "red"}]},
    }
    assert set(calls) == READ_ONLY | CHANGING  # a new tool must be gated too
    # No gate file yet (the host is gone or has not written it): off.
    for write_first in (False, True):
        if write_first:
            write(enabled=False)
        for name, args in calls.items():
            with pytest.raises(ToolError, match="[Ss]witched off"):
                await server.mcp.call_tool(name, args)
    assert state["calls"] == []
    # Switched on while the server runs: the next call works.
    write()
    await server.mcp.call_tool("click_element", {"window": "Notepad", "element": "e2"})
    assert state["calls"] == [("click", "e2", "auto")]
    write(enabled=False)
    with pytest.raises(ToolError, match=r"Switched off \[off\]"):
        await server.mcp.call_tool("click_element", {"window": "Notepad", "element": "e2"})


async def test_server_keeps_away_from_the_browser(gated):
    from mcp.server.fastmcp.exceptions import ToolError

    server, state, write = gated
    write()
    listing = _text(await server.mcp.call_tool("list_windows", {}))
    assert "Notepad" in listing and "Inbox" not in listing and "msedge" not in listing
    assert "(1 window(s) not listed: No browser [browser])" in listing
    for name, args in {
        "focus_window": {},
        "close_window": {},
        "get_ui_tree": {},
        "read_text": {},
        "screenshot": {},
        "click_element": {"element": "e2"},
        "set_text": {"element": "e1", "text": "x"},
        "send_keys": {"keys": "a"},
        "click_at": {"x": 0.5, "y": 0.5},
        "drag": {"points": [[0, 0], [1, 1]]},
    }.items():
        for window in ("500", "Edge", "msedge"):
            with pytest.raises(ToolError, match=r"No browser \[browser\]"):
                await server.mcp.call_tool(name, {"window": window, **args})
    for target, message in (("msedge", "No browser"), ("https://example.org", "No web")):
        with pytest.raises(ToolError, match=message):
            await server.mcp.call_tool("launch_app", {"name_or_path": target})
    # The whole screen would show the browser window.
    with pytest.raises(ToolError, match="whole screen would show"):
        await server.mcp.call_tool("screenshot", {})
    assert state["calls"] == []
    # Other programs work as before, and the launch gets the gate for what it resolves.
    await server.mcp.call_tool("launch_app", {"name_or_path": "notepad"})
    await server.mcp.call_tool("screenshot", {"window": "Notepad"})
    assert state["calls"] == [("launch", "notepad")]
    # The user allows the browser: its windows are back.
    write(blocked={}, blockUrls=False)
    assert "Inbox" in _text(await server.mcp.call_tool("list_windows", {}))
    await server.mcp.call_tool("focus_window", {"window": "Edge"})
    await server.mcp.call_tool("screenshot", {})
    assert state["calls"][-1] == ("focus", 500)


async def test_aar_asks_before_desktop_changes_over_stdio():
    """Real MCP stdio round trip: server annotations -> aar bridge -> policy -> approval."""
    pytest.importorskip("mcp")
    from agent.core.config import SafetyConfig, ToolConfig
    from agent.core.events import ToolCall
    from agent.extensions.mcp import MCPBridge, MCPServerConfig
    from agent.safety.permissions import ApprovalResult
    from agent.tools.execution import ToolExecutor
    from agent.tools.registry import ToolRegistry
    from agent.tools.schema import SideEffect

    asked: list[str] = []
    answers = [ApprovalResult.DENIED, ApprovalResult.APPROVED, ApprovalResult.APPROVED]

    async def approve(spec, tc):
        asked.append(f"{spec.name} {tc.arguments.get('text', '')}".strip())
        return answers.pop(0)

    cfg = MCPServerConfig(
        name="windows", command=sys.executable, args=["-c", FAKE_SERVER], prefix_tools=True
    )
    async with MCPBridge([cfg]) as bridge:
        registry = ToolRegistry()
        assert await bridge.register_all(registry) == 14
        # The server's instructions reach the system prompt as a tool guideline.
        (guideline,) = registry.get_prompt_guidelines()
        assert guideline.startswith("MCP server 'windows': These tools control")
        for name in READ_ONLY:
            assert registry.get(f"windows__{name}").side_effects == [SideEffect.EXTERNAL]
        for name in CHANGING:
            assert SideEffect.EXECUTE in registry.get(f"windows__{name}").side_effects

        # Default SafetyConfig == "review": approval for writes and execute.
        executor = ToolExecutor(registry, ToolConfig(), SafetyConfig(), approval_callback=approve)

        async def call(tool, **args):
            (res,) = await executor.execute(
                [ToolCall(tool_name=f"windows__{tool}", arguments=args)]
            )
            return res

        assert "Untitled - Notepad" in (await call("list_windows")).output
        denied = await call("set_text", window="Notepad", element="e1", text="first")
        assert denied.is_error and "denied by user" in denied.output
        assert (await call("read_text", window="Notepad")).output == "(empty)"  # never ran
        assert not (await call("set_text", window="Notepad", element="e1", text="second")).is_error
        assert (await call("read_text", window="Notepad", element="e1")).output == "second"

        missing = await call("focus_window", window="Paint")  # read-only: no prompt
        assert missing.is_error and "No visible window matches 'Paint'" in missing.output
        failed = await call("launch_app", name_or_path="excel")
        assert failed.is_error and "Could not find a program called 'excel'" in failed.output

    assert asked == [
        "windows__set_text first",
        "windows__set_text second",
        "windows__launch_app",
    ]


@pytest.mark.skipif(sys.platform != "win32", reason="the real backend needs Windows")
async def test_real_server_imports_on_windows(monkeypatch):
    pytest.importorskip("mcp")
    pytest.importorskip("uiautomation")
    monkeypatch.delitem(sys.modules, "windows_mcp.server", raising=False)
    monkeypatch.delitem(sys.modules, "windows_mcp.uia", raising=False)
    from windows_mcp.server import mcp

    _check_annotations({t.name: t for t in await mcp.list_tools()})


# ---------------------------------------------------------------------------
# Offer server: one tool while desktop control is off (any OS, no backend)
# ---------------------------------------------------------------------------


async def test_offer_server_only_asks_for_desktop_control(tmp_path, monkeypatch):
    pytest.importorskip("mcp")
    import json

    from mcp.server.fastmcp.exceptions import ToolError

    monkeypatch.delitem(sys.modules, "windows_mcp.offer", raising=False)
    from windows_mcp import offer

    (tool,) = await offer.mcp.list_tools()
    assert tool.name == "request_desktop_control"
    assert tool.annotations.readOnlyHint is True  # a host must not ask before asking
    # Far smaller than the full server's tool list (the point of it).
    assert len(json.dumps(tool.model_dump(exclude_none=True))) + len(offer.mcp.instructions) < 1600

    gate = tmp_path / "gate.json"
    monkeypatch.setenv(GATE_ENV, str(gate))
    # No gate file (or an unreadable one): off, with the default message.
    with pytest.raises(ToolError, match="switched off"):
        await offer.mcp.call_tool("request_desktop_control", {"task": "paint a sunset"})
    # The host's own message and marker reach the model (and the host's UI).
    gate.write_text(json.dumps({**GATE_FILE, "enabled": False}), encoding="utf-8")
    with pytest.raises(ToolError, match=r"Switched off \[off\]"):
        await offer.mcp.call_tool("request_desktop_control", {})
    # Switched on meanwhile: the full tools come with the next message.
    gate.write_text(json.dumps({**GATE_FILE, "enabled": True}), encoding="utf-8")
    result = await offer.mcp.call_tool("request_desktop_control", {})
    content = result[0] if isinstance(result, tuple) else result
    assert content[0].text == offer.ON_NOW
