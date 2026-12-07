"""Formatting helpers shared by all TUI transports."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from rich.markup import escape

from agent.transports.themes.builtin import DEFAULT_THEME
from agent.transports.themes.models import Theme

if TYPE_CHECKING:
    from rich.text import Text


def _side_effect_badge(side_effects: list[str], theme: Theme) -> str:
    badges = theme.badges
    mapping = {
        "read": f"[{badges.read}][read][/]",
        "write": f"[{badges.write}][write][/]",
        "execute": f"[{badges.execute}][exec][/]",
        "network": f"[{badges.network}][net][/]",
        "external": f"[{badges.external}][ext][/]",
    }
    parts = [mapping[e] for e in side_effects if e in mapping]
    return " ".join(parts)


def _looks_like_path(s: str) -> bool:
    return len(s) < 120 and ("/" in s or "\\" in s)


_APPROVAL_MAX_VALUE_LEN = 120

_LARGE_VALUE_KEYS = {"content", "old_string", "new_string", "file_text", "new_content"}


def _format_args(
    arguments: dict[str, Any], verbose: bool = False, theme: Theme | None = None
) -> str:
    """Return Rich markup for tool arguments; keys and values are escaped."""
    t = theme or DEFAULT_THEME
    lines = []
    for k, v in arguments.items():
        val = str(v)
        if len(val) > 300:
            val = val[:300] + "..."
        if verbose and _looks_like_path(val):
            lines.append(f"[bold]{escape(k)}:[/] [{t.path_highlight}]{escape(val)}[/]")
        else:
            lines.append(f"[bold]{escape(k)}:[/] {escape(val)}")
    return "\n".join(lines) if lines else "(no arguments)"


def _format_approval_args(arguments: dict[str, Any], max_len: int = _APPROVAL_MAX_VALUE_LEN) -> str:
    """Format tool arguments for the approval prompt.

    Values are aggressively truncated because the full tool call is already
    displayed above the approval widget.  For known large-content keys the
    value is replaced with a byte-length note; other values are truncated to
    *max_len* characters.

    The result is Rich markup (callers embed it in a markup string), so keys
    and values are escaped: a command containing ``[...]`` must be shown as
    is, not swallowed as a style tag.
    """
    lines: list[str] = []
    for k, v in arguments.items():
        val = str(v)
        key = escape(k)
        if k in _LARGE_VALUE_KEYS and len(val) > max_len:
            n_lines = val.count("\n") + 1
            lines.append(f"  {key}: ({len(val)} chars, {n_lines} lines — shown above)")
        elif len(val) > max_len:
            lines.append(f"  {key}: {escape(val[:max_len])}…")
        else:
            lines.append(f"  {key}: {escape(val)}")
    return "\n".join(lines) if lines else "  (no arguments)"


def format_token_display(
    input_tokens: int,
    output_tokens: int,
    cost: float = 0.0,
    show_cost: bool = True,
) -> str:
    """Format token counts and optional cost for TUI display.

    Returns e.g. "150in / 80out ($0.0032)" or "150in / 80out" if no cost.
    """
    parts = f"{input_tokens}in / {output_tokens}out"
    if show_cost and cost > 0:
        if cost < 0.01:
            parts += f" (${cost:.4f})"
        else:
            parts += f" (${cost:.2f})"
    return parts


def is_over_warning_threshold(
    current: float,
    limit: float,
    threshold: float = 0.8,
) -> bool:
    """Check whether *current* has passed *threshold* fraction of *limit*.

    Returns False when *limit* is zero (disabled).
    """
    if limit <= 0:
        return False
    return current >= limit * threshold


def format_ctx_window_bar(
    ctx_tokens: int,
    ctx_window: int,
    msgs_dropped: int = 0,
    tokens_style: str = "dim",
    tokens_warning_mid_style: str = "bold yellow",
    tokens_warning_style: str = "bold red",
) -> "Text | None":
    """Build a Rich :class:`~rich.text.Text` fill bar for the context-window indicator.

    Returns ``None`` when *ctx_window* is 0 (window management disabled).

    Example output:  ``ctx: ████████░░ 4.1k/8.2k ↷2``

    Colour transitions:
    - < 60 % → *tokens_style*  (normal / dim)
    - 60–80 % → *tokens_warning_mid_style* (amber)
    - > 80 % → *tokens_warning_style* (red)
    """
    from rich.text import Text  # lazy to keep module importable without Rich installed

    if ctx_window <= 0:
        return None

    _BAR_W = 10
    fill = min(1.0, ctx_tokens / ctx_window)
    filled = round(fill * _BAR_W)
    bar = "█" * filled + "░" * (_BAR_W - filled)

    def _k(n: int) -> str:
        return f"{n / 1000:.1f}k" if n >= 1000 else str(n)

    label = f"{_k(ctx_tokens)}/{_k(ctx_window)}"
    if fill >= 0.8:
        style = tokens_warning_style
    elif fill >= 0.6:
        style = tokens_warning_mid_style
    else:
        style = tokens_style

    suffix = f" ↷{msgs_dropped}" if msgs_dropped > 0 else ""
    return Text(f"ctx: {bar} {label}{suffix}", style=style)
