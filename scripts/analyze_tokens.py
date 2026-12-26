#!/usr/bin/env python3
"""Token breakdown analyser for Aar session JSONL files.

Usage:
    python scripts/analyze_tokens.py [path/to/session.jsonl]
    python scripts/analyze_tokens.py .agent/sessions          # summary of all sessions
    python scripts/analyze_tokens.py .agent/sessions --per-session
    python scripts/analyze_tokens.py              # auto-finds latest session

What it shows
-------------
For a folder: one summary over all sessions (time span, tokens, cache,
tool calls, errors, share per session); --per-session adds each full report.
Events that compactions moved to <id>.archive.jsonl are included.

For a single session:
- Per-step actual input/output/cache tokens from ProviderMeta events
- Estimated size of each message component at every step boundary
- Context growth delta between steps with component attribution
- Top token waste contributors ranked by cost
- For local servers (Ollama) that cache the prompt prefix implicitly and
  report no cache counters: KV-cache hits/misses inferred from timing
- Optionally uses Anthropic count_tokens API for exact system/tools measurement
  (pass --exact; needs ANTHROPIC_API_KEY and the default provider to be Anthropic)

Interpretation guide
--------------------
The agent re-sends the *entire* conversation every step.  Input tokens for
step N include:
    [system_prompt] + [tool_schemas] + [user_msg] + [all prior turns]

So the input grows with each step.  The delta between steps equals whatever
new content was added in the previous turn (tool calls + tool results +
assistant text), plus the static system/tool overhead re-sent again.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

CHAR_PER_TOKEN = 4  # rough English heuristic


def est(text: Any) -> int:
    """Estimate token count from raw text or any JSON-serialisable value."""
    return len(str(text)) // CHAR_PER_TOKEN


def bar(ratio: float, width: int = 30, fill: str = "█", empty: str = "░") -> str:
    filled = round(ratio * width)
    return fill * filled + empty * (width - filled)


def pct(part: int, total: int) -> str:
    if total == 0:
        return "  n/a"
    return f"{part / total * 100:5.1f}%"


# ---------------------------------------------------------------------------
# JSONL loading
# ---------------------------------------------------------------------------


def load_jsonl(path: Path) -> tuple[dict, list[dict]]:
    """Return (meta_row, list_of_events) from a session JSONL file."""
    meta: dict = {}
    events: list[dict] = []
    with path.open(encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            obj = json.loads(line)
            if obj.get("_meta"):
                meta = obj
            else:
                events.append(obj)
    return meta, events


ARCHIVE_SUFFIX = ".archive.jsonl"


def load_session(path: Path) -> tuple[dict, list[dict]]:
    """Like :func:`load_jsonl`, with the events that compactions moved to the archive.

    ``<id>.archive.jsonl`` next to ``<id>.jsonl`` comes first. The summaries
    that replaced those events are left out, so the result is the full log.
    """
    meta, events = load_jsonl(path)
    archive = path.with_name(path.stem + ARCHIVE_SUFFIX)
    if path.name.endswith(ARCHIVE_SUFFIX) or not archive.is_file():
        return meta, events
    events = load_jsonl(archive)[1] + events
    return meta, [
        e
        for e in events
        if not (e.get("type") == "user_message" and (e.get("data") or {}).get("compaction_id"))
    ]


def session_files(files: Iterable[Path]) -> list[Path]:
    """*files* without archives, which :func:`load_session` reads itself."""
    return sorted(f for f in files if not f.name.endswith(ARCHIVE_SUFFIX))


def auto_find_jsonl() -> Path | None:
    """Search common locations for the most recently modified session JSONL."""
    candidates = session_files(Path(".").rglob(".agent/sessions/*.jsonl"))
    if not candidates:
        return None
    return max(candidates, key=lambda p: p.stat().st_mtime)


# ---------------------------------------------------------------------------
# Step reconstruction
# ---------------------------------------------------------------------------

SKIP_IN_CONTEXT = {"stream_chunk", "context_window", "reasoning"}


def split_into_steps(events: list[dict]) -> list[dict]:
    """Split the flat event list into per-step dicts.

    Each step dict has:
        meta      — the provider_meta event (or None for the final tail)
        events    — events that belong to that step (excludes stream/reasoning)
    """
    steps: list[dict] = []
    bucket: list[dict] = []
    for e in events:
        t = e.get("type", "")
        if t == "provider_meta":
            steps.append({"meta": e, "events": bucket})
            bucket = []
        elif t not in SKIP_IN_CONTEXT:
            bucket.append(e)
    if bucket:
        steps.append({"meta": None, "events": bucket})
    return steps


def estimate_event_tokens(e: dict) -> int:
    """Estimate the token cost of a single event as it appears in the context."""
    t = e.get("type", "")
    if t == "user_message":
        return est(e.get("content", ""))
    if t == "assistant_message":
        return est(e.get("content", ""))
    if t == "tool_call":
        # tool_use block: name + id + arguments JSON
        return est(e.get("tool_name", "")) + est(json.dumps(e.get("arguments", {})))
    if t == "tool_result":
        # tool_result block: output text
        return est(e.get("output", ""))
    return 0


# ---------------------------------------------------------------------------
# Optional: Anthropic count_tokens for exact system+tools measurement
# ---------------------------------------------------------------------------


def _percentile(values: list[float], q: float) -> float:
    s = sorted(values)
    return s[min(len(s) - 1, max(0, round(q * (len(s) - 1))))]


def estimate_kv_cache(step_data: list[dict], miss_threshold_s: float) -> dict[str, Any] | None:
    """Infer KV-prefix-cache hits and misses from request timing.

    Local servers (Ollama / llama.cpp) keep the KV cache of the previous
    request and only prefill the part of the prompt after the first changed
    token. They do not report this in the usage block, so it is inferred:

    * decode rate  = 90th percentile of output/duration (requests where the
      prefill was negligible, i.e. cache hits, generate at full speed)
    * prefill time = duration - output / decode rate
    * miss         = prefill time >= *miss_threshold_s*
    * prefill rate = 10th percentile of input/prefill time over misses
      (excluding step 1, which may include model loading). A miss can
      recompute at most the whole prompt, so input/prefill time is an upper
      bound on the rate; full re-prefills sit at the low end.

    Recomputed tokens are the prompt delta for hits and
    ``min(input, prefill_time * prefill_rate)`` for misses.
    """
    rates = [
        sd["out"] / (sd["dur"] / 1000) for sd in step_data if sd["out"] >= 20 and sd["dur"] > 0
    ]
    if not rates:
        return None
    decode_rate = _percentile(rates, 0.9)

    prev = 0
    for sd in step_data:
        sd["prefill_s"] = max(0.0, sd["dur"] / 1000 - sd["out"] / decode_rate)
        sd["delta"] = sd["inp"] - prev
        sd["kv_miss"] = sd["prefill_s"] >= miss_threshold_s
        prev = sd["inp"]

    misses = [sd for sd in step_data if sd["kv_miss"]]
    rate_samples = [sd["inp"] / sd["prefill_s"] for sd in misses if sd is not step_data[0]]
    prefill_rate = _percentile(rate_samples, 0.1) if rate_samples else 0.0
    recomputed = 0
    wasted = 0
    for sd in step_data:
        if sd["kv_miss"] and prefill_rate:
            r = min(sd["inp"], int(sd["prefill_s"] * prefill_rate))
            recomputed += r
            wasted += max(0, r - max(0, sd["delta"]))
        else:
            recomputed += max(0, sd["delta"])

    return {
        "decode_rate": decode_rate,
        "prefill_rate": prefill_rate,
        "hits": len(step_data) - len(misses),
        "misses": len(misses),
        # Prompt got shorter than before → an earlier message was rewritten
        # (truncation/compaction), which breaks the cached prefix.
        "shrink_misses": sum(1 for sd in misses if sd["delta"] < 0 and sd is not step_data[0]),
        "cold_start": bool(step_data) and step_data[0]["kv_miss"],
        "recomputed": recomputed,
        "wasted": wasted,
        "miss_prefill_s": sum(sd["prefill_s"] for sd in misses),
        "threshold_s": miss_threshold_s,
    }


def count_tokens_exact(model: str) -> dict[str, int] | None:
    """Use Anthropic count_tokens endpoint to measure static components.

    Returns {"system_prompt": N, "tool_schemas": N} or None on failure.
    Requires:  pip install anthropic  and  ANTHROPIC_API_KEY set.
    """
    try:
        import anthropic  # type: ignore

        from agent.core.config import load_config
        from agent.tools.registry import build_default_registry
    except ImportError:
        return None

    api_key = os.environ.get("ANTHROPIC_API_KEY")
    if not api_key:
        return None

    try:
        cfg = load_config()
        system_prompt = cfg.system_prompt

        registry = build_default_registry(cfg)
        tool_schemas = registry.to_provider_schemas() or []

        client = anthropic.Anthropic(api_key=api_key)

        # 1. system prompt only
        r_sys = client.messages.count_tokens(
            model=model,
            system=system_prompt,
            messages=[{"role": "user", "content": "hi"}],
        )
        # 2. system prompt + tools
        r_tools = client.messages.count_tokens(
            model=model,
            system=system_prompt,
            tools=tool_schemas,  # type: ignore[arg-type]
            messages=[{"role": "user", "content": "hi"}],
        )
        # Minimal baseline (no system, no tools)
        r_base = client.messages.count_tokens(
            model=model,
            messages=[{"role": "user", "content": "hi"}],
        )

        base = r_base.input_tokens
        sys_only = r_sys.input_tokens - base
        tools_only = r_tools.input_tokens - r_sys.input_tokens

        return {"system_prompt": sys_only, "tool_schemas": tools_only, "base_msg": base}
    except Exception as exc:
        print(f"  [count_tokens failed: {exc}]", file=sys.stderr)
        return None


# ---------------------------------------------------------------------------
# Report rendering
# ---------------------------------------------------------------------------

W = 72  # total report width

# Providers where caching needs explicit cache_control markers from the client
# (enabled with "extra": {"prompt_caching": true}) and is reported in usage.
EXPLICIT_CACHE_PROVIDERS = {"anthropic"}
# Local servers that reuse the KV cache of an unchanged prompt prefix on their
# own and report no cache counters — hits/misses are inferred from timing.
IMPLICIT_KV_PROVIDERS = {"ollama"}


def hline(char: str = "─") -> str:
    return char * W


def section(title: str) -> str:
    pad = W - len(title) - 4
    return f"┌─ {title} {'─' * pad}┐"


def row(*cols: str, widths: list[int]) -> str:
    cells = [c.ljust(w)[:w] for c, w in zip(cols, widths)]
    return "│ " + " │ ".join(cells) + " │"


def print_report(
    meta: dict,
    steps: list[dict],
    exact: dict[str, int] | None = None,
    miss_threshold_s: float = 5.0,
) -> None:
    total_input = meta.get("total_input_tokens", 0)
    total_output = meta.get("total_output_tokens", 0)
    total_cost = meta.get("total_cost", 0.0)
    model = ""
    provider = ""
    cache_write_total = 0
    cache_read_total = 0

    step_data: list[dict] = []
    for i, step in enumerate(steps):
        m = step["meta"]
        if m is None:
            continue
        u = m.get("usage", {})
        inp = u.get("input_tokens", 0)
        out = u.get("output_tokens", 0)
        cw = u.get("cache_write_tokens", u.get("cache_creation_input_tokens", 0))
        cr = u.get("cache_read_tokens", u.get("cache_read_input_tokens", 0))
        dur = m.get("duration_ms", 0)
        model = m.get("model", model)
        provider = m.get("provider", provider)
        cache_write_total += cw
        cache_read_total += cr
        step_data.append(
            {
                "step": i + 1,
                "inp": inp,
                "out": out,
                "cw": cw,
                "cr": cr,
                "dur": dur,
                "request_id": m.get("request_id", ""),
                "events": step["events"],
            }
        )

    caching_active = cache_write_total > 0 or cache_read_total > 0

    # Detect Vertex AI proxy from request_id prefix ("msg_vrtx_…").
    # Vertex AI silently drops cache_control markers — caching is a no-op there.
    request_ids = [sd.get("request_id", "") for sd in step_data]
    via_vertex = any("vrtx" in rid.lower() for rid in request_ids)
    implicit_kv = provider in IMPLICIT_KV_PROVIDERS
    explicit_cache = provider in EXPLICIT_CACHE_PROVIDERS
    kv = estimate_kv_cache(step_data, miss_threshold_s) if implicit_kv else None

    print()
    print("=" * W)
    print("  AAR TOKEN BREAKDOWN ANALYSIS")
    print("=" * W)
    print(f"  Session : {meta.get('session_id', '?')}")
    print(f"  Model   : {provider + '/' if provider else ''}{model}")
    print(f"  Steps   : {meta.get('step_count', len(step_data))}")
    print(
        f"  Total   : {total_input:,} in / {total_output:,} out = {total_input + total_output:,} total"
    )
    print(f"  Cost    : ${total_cost:.4f}")
    if caching_active:
        caching_status = f"ACTIVE  write={cache_write_total:,}  read={cache_read_total:,}"
    elif via_vertex:
        caching_status = (
            "CONFIGURED but INACTIVE — Vertex AI proxy ignores cache_control markers\n"
            "             Request IDs contain 'vrtx': caching only works on api.anthropic.com"
        )
    elif implicit_kv:
        caching_status = (
            f"IMPLICIT — {provider} reuses the KV cache of an unchanged prompt prefix\n"
            "             but reports no cache counters; hits/misses inferred from timing"
        )
    elif explicit_cache:
        caching_status = 'INACTIVE — set "extra": {"prompt_caching": true} in provider config'
    else:
        caching_status = f"NOT REPORTED — provider '{provider or '?'}' returns no cache counters"
    print(f"  Cache   : {caching_status}")
    print()

    if not step_data:
        errors = [e for s in steps for e in s["events"] if e.get("type") == "error"]
        print("  No LLM responses in this session — nothing to analyse.")
        for e in errors:
            print(f"  error: {e.get('message', '')}")
        print()
        print("=" * W)
        print()
        return

    # ── Section 1: per-step token table ─────────────────────────────────────
    print(section("Per-step token usage"))
    if kv:
        # Local KV cache: show inferred hit/miss instead of the (always empty)
        # cache counters.
        W5 = [5, 7, 7, 7, 7, 4, 6, 18]
        print(
            row(
                "Step", "Input", "Output", "Δ Input", "Prefill", "KV", "ms", "Tool calls", widths=W5
            )
        )
    else:
        W5 = [5, 7, 7, 7, 7, 8, 6, 18]
        print(
            row(
                "Step",
                "Input",
                "Output",
                "Δ Input",
                "Cch-W",
                "Cch-R",
                "ms",
                "Tool calls",
                widths=W5,
            )
        )
    print("├" + "─" * (W - 2) + "┤")
    prev_inp = 0
    for sd in step_data:
        tc_summary = _tc_summary(sd["events"])
        delta = sd["inp"] - prev_inp
        prev_inp = sd["inp"]
        if kv:
            c5 = f"{sd['prefill_s']:.1f}s"
            c6 = "MISS" if sd["kv_miss"] else "hit"
        else:
            c5 = str(sd["cw"]) if sd["cw"] else "—"
            c6 = str(sd["cr"]) if sd["cr"] else "—"
        print(
            row(
                str(sd["step"]),
                f"{sd['inp']:,}",
                f"{sd['out']:,}",
                f"{delta:+,}",
                c5,
                c6,
                f"{sd['dur']:.0f}",
                tc_summary,
                widths=W5,
            )
        )
    print("└" + "─" * (W - 2) + "┘")
    print()

    # ── Section 2: Step 1 context composition ───────────────────────────────
    s1 = step_data[0]
    user_msg_est = 0
    for e in s1["events"]:
        if e.get("type") == "user_message":
            user_msg_est = est(e.get("content", ""))
            break

    static_est = s1["inp"] - user_msg_est - 20  # 20 ≈ framing
    if exact:
        sys_est = exact["system_prompt"]
        tools_est = exact["tool_schemas"]
    else:
        # Heuristic split: system ~70%, tools ~30% of static
        sys_est = int(static_est * 0.70)
        tools_est = static_est - sys_est

    print(section(f"Step 1 context composition  (actual input = {s1['inp']:,} tokens)"))
    components = [
        ("System prompt", sys_est, "re-sent every step" + (" (estimated)" if not exact else "")),
        ("Tool schemas", tools_est, "re-sent every step" + (" (estimated)" if not exact else "")),
        ("User message (plan text)", user_msg_est, "static per session"),
        ("Framing / JSON overhead", s1["inp"] - sys_est - tools_est - user_msg_est, ""),
    ]
    for label, tokens, note in components:
        b = bar(tokens / s1["inp"] if s1["inp"] else 0, width=20)
        print(f"│  {label:<28} {tokens:>6,} tok  {b}  {pct(tokens, s1['inp'])}  {note}")
    print("└" + "─" * (W - 2) + "┘")
    if not exact:
        print("  ↳ tip: run with --exact (needs ANTHROPIC_API_KEY) for precise system/tools split")
    print()

    # ── Section 3: context growth per step ──────────────────────────────────
    print(section("Context growth between steps"))
    prev = 0
    for sd in step_data:
        delta = sd["inp"] - prev
        prev = sd["inp"]
        if sd["step"] == 1:
            continue
        # The events that caused this delta live in the CURRENT step's bucket
        # (events emitted between the *previous* API response and *this* API call).
        cur_step = step_data[sd["step"] - 1]
        new_events = cur_step["events"]
        tc_tok = sum(estimate_event_tokens(e) for e in new_events if e["type"] == "tool_call")
        tr_tok = sum(estimate_event_tokens(e) for e in new_events if e["type"] == "tool_result")
        am_tok = sum(
            estimate_event_tokens(e) for e in new_events if e["type"] == "assistant_message"
        )
        content_est = tc_tok + tr_tok + am_tok
        overhead_est = delta - content_est
        print(f"│  Step {sd['step'] - 1} → {sd['step']}   Δ = {delta:+,} tokens")
        if tc_tok:
            print(f"│    tool_call args    {tc_tok:>6,} ~{pct(tc_tok, delta)}")
        if tr_tok:
            print(f"│    tool_results      {tr_tok:>6,} ~{pct(tr_tok, delta)}")
        if am_tok:
            print(f"│    assistant text    {am_tok:>6,} ~{pct(am_tok, delta)}")
        print(f"│    JSON framing      {overhead_est:>6,} ~{pct(overhead_est, delta)}")
    print("└" + "─" * (W - 2) + "┘")
    print()

    # ── Section 3b: inferred KV-cache behaviour (local servers) ────────────
    if implicit_kv:
        print(section(f"KV cache ({provider}, inferred from timing)"))
        if kv is None:
            print("│  not enough data (no request with ≥ 20 output tokens)")
        else:
            n = kv["hits"] + kv["misses"]
            print(f"│  Requests            {n:>8,}")
            print(f"│  Cache hits          {kv['hits']:>8,}  {pct(kv['hits'], n)}")
            print(
                f"│  Cache misses        {kv['misses']:>8,}  {pct(kv['misses'], n)}"
                f"   (prefill ≥ {kv['threshold_s']:g}s)"
            )
            if kv["cold_start"]:
                print("│    incl. step 1      (cold start: full prompt prefill is expected)")
            print(
                f"│    prompt shrank     {kv['shrink_misses']:>8,}   earlier messages were rewritten"
            )
            print(f"│  Decode rate         {kv['decode_rate']:>8,.1f} tok/s  (p90)")
            if kv["prefill_rate"]:
                print(f"│  Prefill rate        {kv['prefill_rate']:>8,.0f} tok/s  (p10 of misses)")
            print(f"│  Time lost to misses {kv['miss_prefill_s']:>8,.0f} s")
            print(
                f"│  Tokens recomputed  ~{kv['recomputed']:>9,}  {pct(kv['recomputed'], total_input)}"
                " of reported input"
            )
            print(f"│    beyond new content ~{kv['wasted']:>7,}  re-prefill caused by misses")
        print("└" + "─" * (W - 2) + "┘")
        print(
            "  ↳ reported input_tokens count the full prompt; only the recomputed part costs time"
        )
        print()

    # ── Section 4: waste analysis ────────────────────────────────────────────
    n_steps = len(step_data)

    # Waste 1: static overhead re-sent every extra step
    static_resend = static_est * (n_steps - 1)
    # If caching were active, cache_read costs ~10% of input price → 90% savings
    cache_savings = int(static_est * (n_steps - 1) * 0.90)

    # Waste 2: plan read-back. Tool results land in step_data[1]["events"]
    # (events emitted after step 1's API response, before step 2's API call).
    first_step_tr = (
        [
            e
            for e in step_data[1]["events"]
            if e.get("type") == "tool_result" and e.get("tool_name") == "read_file"
        ]
        if len(step_data) > 1
        else []
    )
    plan_readback = max(
        (est(e.get("output", "")) for e in first_step_tr if len(e.get("output", "")) > 500),
        default=0,
    )
    plan_readback_waste = plan_readback * (n_steps - 1)

    # Waste 3: line-number prefix overhead in read_file output
    linenum_overhead = sum(e.get("output", "").count("\n") * 2 for e in first_step_tr)
    linenum_tok = linenum_overhead // CHAR_PER_TOKEN

    # Waste 4: output token overhead from reasoning blocks (generated but never in context)
    reasoning_tokens = 0
    for step in steps:
        for e in step["events"]:
            if e.get("type") == "reasoning":
                reasoning_tokens += est(e.get("content", ""))

    print(section("Top waste contributors"))
    if implicit_kv:
        # The server caches the prefix itself; only misses cause re-prefill.
        cache_item = (
            "KV-cache misses: prompt prefix re-prefilled",
            kv["wasted"] if kv else 0,
            "estimated from timing — see KV cache section",
        )
    elif caching_active:
        cache_item = ("", 0, "")
    else:
        cache_item = (
            "No prompt caching: system+tools re-sent every step",
            static_resend,
            f"~{cache_savings:,} tok saveable with prompt_caching enabled"
            if explicit_cache or via_vertex
            else f"provider '{provider or '?'}' reports no cache counters — may or may not be cached",
        )
    waste_items = [
        cache_item,
        (
            "Plan file read-back duplication",
            plan_readback_waste,
            f"plan in user_msg + read_file result ~{plan_readback:,} tok × {n_steps - 1} steps",
        ),
        (
            "Line-number prefixes in read_file output",
            linenum_tok * (n_steps - 1),
            '"     1\\t" added to every line, carried through remaining steps',
        ),
        (
            "Reasoning blocks (output tokens, never re-sent)",
            reasoning_tokens,
            "generated & discarded — pure output cost with no context value",
        ),
    ]
    waste_items_sorted = sorted(
        [(label, tok, note) for label, tok, note in waste_items if tok > 0],
        key=lambda x: x[1],
        reverse=True,
    )
    seen = set()
    rank = 1
    for label, tok, note in waste_items_sorted:
        if label in seen:
            continue
        seen.add(label)
        b = bar(tok / total_input if total_input else 0, width=16)
        print(f"│  #{rank}  {label}")
        print(f"│       ≈ {tok:,} tokens  {b}  {pct(tok, total_input)} of total input")
        if note:
            print(f"│       → {note}")
        rank += 1
    print("└" + "─" * (W - 2) + "┘")
    print()

    # ── Section 5: quick wins ────────────────────────────────────────────────
    print(section("Quick wins"))
    wins = []
    if implicit_kv:
        # Step 1 is a cold prefill by nature; only later misses are avoidable.
        avoidable = (kv["misses"] - int(kv["cold_start"])) if kv else 0
        if kv and kv["shrink_misses"]:
            wins.append(
                f"  ✦  {kv['shrink_misses']} of {avoidable} KV-cache misses followed a shrinking prompt:\n"
                f"       earlier messages were rewritten, invalidating the cached prefix.\n"
                f'       Keep history append-only — "compaction": {{"truncate_old_results": false}}.'
            )
        elif avoidable > 0:
            wins.append(
                f"  ✦  {avoidable} KV-cache misses without a shrinking prompt.\n"
                f"       Check for model reloads/evictions (keep_alive, OLLAMA_MAX_LOADED_MODELS,\n"
                f"       num_ctx changes) or content that changes early in the prompt."
            )
    elif not caching_active:
        savings_pct = cache_savings / total_input * 100 if total_input else 0
        if via_vertex:
            wins.append(
                f"  ✦  Prompt caching IS configured but Vertex AI proxy drops the markers.\n"
                f"       ~{cache_savings:,} tokens (~{savings_pct:.0f}% of input) could be saved at 10% price.\n"
            )
        elif explicit_cache:
            wins.append(
                f"  ✦  Enable prompt caching  →  save ~{cache_savings:,} tokens "
                f"(~{savings_pct:.0f}% of input) at ~10% cache_read price\n"
                f'       Set  "extra": {{"prompt_caching": true}}  in your provider config.'
            )
    if plan_readback > 0:
        wins.append(
            f"  ✦  Skip reading plan file if already in user message  →  save "
            f"~{plan_readback_waste:,} tokens\n"
            f"       The plan was inlined in the prompt AND read back via read_file."
        )
    if linenum_tok > 10:
        wins.append(
            f"  ✦  Strip line-number prefixes from read_file output  →  save "
            f"~{linenum_tok * (n_steps - 1):,} tokens\n"
            f"       Or add a tool param strip_line_numbers=true."
        )
    if reasoning_tokens > 0:
        wins.append(
            f"  ✦  Reasoning blocks cost {reasoning_tokens:,} output tokens but are never re-sent.\n"
            f'       Consider  thinking: {{"type": "disabled"}}  for mechanical tasks.'
        )
    for w in wins:
        print(w)
    if not wins:
        print("  ✦  No obvious quick wins — session looks well optimised.")
    print()
    print("=" * W)
    print()


# ---------------------------------------------------------------------------
# Tool-call summary helper
# ---------------------------------------------------------------------------


def _tc_summary(events: list[dict]) -> str:
    counts: dict[str, int] = {}
    for e in events:
        if e.get("type") == "tool_call":
            n = e.get("tool_name", "?")
            counts[n] = counts.get(n, 0) + 1
    if not counts:
        return "—"
    parts = [f"{v}× {k}" for k, v in sorted(counts.items(), key=lambda x: -x[1])]
    return ", ".join(parts)


# ---------------------------------------------------------------------------
# Folder mode: aggregate statistics over all sessions in a directory
# ---------------------------------------------------------------------------


def _fmt_ts(ts: float | None) -> str:
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S") if ts else "—"


def _fmt_dur(sec: float) -> str:
    sec = int(round(sec))
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f"{h}h {m:02d}m {s:02d}s" if h else f"{m}m {s:02d}s"


def summarize_session(path: Path, miss_threshold_s: float) -> dict[str, Any]:
    """Condense one session JSONL into the numbers the folder report needs."""
    meta, events = load_session(path)
    ts = [e["timestamp"] for e in events if "timestamp" in e]
    pm = [e for e in events if e.get("type") == "provider_meta"]
    step_data = [
        {
            "inp": e.get("usage", {}).get("input_tokens", 0),
            "out": e.get("usage", {}).get("output_tokens", 0),
            "dur": e.get("duration_ms", 0),
        }
        for e in pm
    ]
    providers = {e.get("provider", "") for e in pm}
    implicit_kv = bool(providers) and providers <= IMPLICIT_KV_PROVIDERS
    ctx = [e for e in events if e.get("type") == "context_window"]
    return {
        "id": meta.get("session_id", path.stem),
        "state": meta.get("state", "?"),
        "start": min(ts) if ts else None,
        "end": max(ts) if ts else None,
        "calls": len(pm),
        "inp": sum(sd["inp"] for sd in step_data),
        "out": sum(sd["out"] for sd in step_data),
        "cw": sum(
            e.get("usage", {}).get(
                "cache_write_tokens", e.get("usage", {}).get("cache_creation_input_tokens", 0)
            )
            for e in pm
        ),
        "cr": sum(
            e.get("usage", {}).get(
                "cache_read_tokens", e.get("usage", {}).get("cache_read_input_tokens", 0)
            )
            for e in pm
        ),
        "cost": meta.get("total_cost", 0.0),
        "llm_s": sum(sd["dur"] for sd in step_data) / 1000,
        "max_inp": max((sd["inp"] for sd in step_data), default=0),
        "peak_ctx": max((e.get("ctx_tokens", 0) for e in ctx), default=0),
        "ctx_window": max((e.get("ctx_window", 0) for e in ctx), default=0),
        "models": Counter(f"{e.get('provider', '?')}/{e.get('model', '?')}" for e in pm),
        "tools": Counter(e.get("tool_name", "?") for e in events if e.get("type") == "tool_call"),
        "user_msgs": sum(1 for e in events if e.get("type") == "user_message"),
        "errors": [e.get("message", "") for e in events if e.get("type") == "error"],
        "reasoning": sum(est(e.get("content", "")) for e in events if e.get("type") == "reasoning"),
        "kv": estimate_kv_cache(step_data, miss_threshold_s) if implicit_kv else None,
    }


def print_folder_report(folder: Path, files: list[Path], miss_threshold_s: float) -> None:
    rows = sorted(
        (summarize_session(f, miss_threshold_s) for f in files),
        key=lambda r: r["start"] or 0,
    )
    WF = 118
    print()
    print("=" * WF)
    print(f"  AAR SESSION FOLDER SUMMARY — {folder}")
    print("=" * WF)
    print(
        f"{'Session':<18}{'State':<11}{'Start':<20}{'End':<20}{'Duration':>11}"
        f"{'Calls':>7}{'Input':>13}{'Output':>10}{'Tools':>7}{'KV miss':>9}"
    )
    print("-" * WF)
    for r in rows:
        dur = (r["end"] - r["start"]) if r["start"] else 0
        kv_miss = f"{r['kv']['misses']}/{r['calls']}" if r["kv"] else "—"
        print(
            f"{r['id'][:17]:<18}{r['state'][:10]:<11}{_fmt_ts(r['start']):<20}{_fmt_ts(r['end']):<20}"
            f"{_fmt_dur(dur):>11}{r['calls']:>7}{r['inp']:>13,}{r['out']:>10,}"
            f"{sum(r['tools'].values()):>7}{kv_miss:>9}"
        )
    print("-" * WF)

    timed = [r for r in rows if r["start"]]
    tot_in = sum(r["inp"] for r in rows)
    tot_out = sum(r["out"] for r in rows)
    tot_calls = sum(r["calls"] for r in rows)
    tot_llm_s = sum(r["llm_s"] for r in rows)
    tot_wall = sum(r["end"] - r["start"] for r in timed)
    tools = sum((r["tools"] for r in rows), Counter())
    models = sum((r["models"] for r in rows), Counter())
    states = Counter(r["state"] for r in rows)

    print()
    print("Time")
    if timed:
        first = min(r["start"] for r in timed)
        last = max(r["end"] for r in timed)
        print(f"  First session started   : {_fmt_ts(first)}")
        print(f"  Last session ended      : {_fmt_ts(last)}")
        print(f"  Overall span            : {_fmt_dur(last - first)}")
        print(f"  Sum of session runtimes : {_fmt_dur(tot_wall)}")
        if tot_wall:
            print(
                f"  Sum of LLM time         : {_fmt_dur(tot_llm_s)}  "
                f"({tot_llm_s / tot_wall * 100:.0f}% of runtime)"
            )
    print()
    print("Sessions")
    print(
        f"  Count                   : {len(rows)}  "
        f"({', '.join(f'{k}: {v}' for k, v in states.most_common())})"
    )
    print(f"  With LLM responses      : {sum(1 for r in rows if r['calls'])}")
    print(f"  User messages           : {sum(r['user_msgs'] for r in rows)}")
    if models:
        print(
            f"  Models                  : "
            f"{', '.join(f'{k} ({v} calls)' for k, v in models.most_common())}"
        )
    print()
    print("Tokens")
    print(f"  Input                   : {tot_in:>14,}")
    print(f"  Output                  : {tot_out:>14,}")
    print(f"  Total                   : {tot_in + tot_out:>14,}")
    if tot_out:
        print(f"  Input : Output          : {tot_in / tot_out:,.0f} : 1")
    print(f"  LLM calls               : {tot_calls:>14,}")
    if tot_calls:
        print(f"  Avg input per call      : {tot_in / tot_calls:>14,.0f}")
        print(f"  Avg output per call     : {tot_out / tot_calls:>14,.0f}")
        print(f"  Largest single request  : {max(r['max_inp'] for r in rows):>14,}")
    pk = max(rows, key=lambda r: r["peak_ctx"])
    if pk["peak_ctx"]:
        print(f"  Peak context            : {pk['peak_ctx']:,} / {pk['ctx_window']:,} ({pk['id']})")
    print(f"  Reasoning (estimated)   : ~{sum(r['reasoning'] for r in rows):,}")
    if tot_llm_s:
        print(f"  Output rate             : {tot_out / tot_llm_s:,.1f} tok/s (over LLM time)")
    print(f"  Cost                    : ${sum(r['cost'] for r in rows):.4f}")

    cw = sum(r["cw"] for r in rows)
    cr = sum(r["cr"] for r in rows)
    kvs = [r["kv"] for r in rows if r["kv"]]
    print()
    print("Cache")
    if cw or cr:
        print(f"  Reported cache write    : {cw:>14,}")
        print(f"  Reported cache read     : {cr:>14,}  ({pct(cr, tot_in).strip()} of input)")
    if kvs:
        kv_calls = sum(k["hits"] + k["misses"] for k in kvs)
        misses = sum(k["misses"] for k in kvs)
        kv_in = sum(r["inp"] for r in rows if r["kv"])
        recomputed = sum(k["recomputed"] for k in kvs)
        print(f"  KV cache (inferred from timing, prefill ≥ {miss_threshold_s:g}s = miss)")
        print(
            f"    hits / misses         : {kv_calls - misses:,} / {misses:,}  ({pct(misses, kv_calls).strip()} misses)"
        )
        print(
            f"    misses after shrink   : {sum(k['shrink_misses'] for k in kvs):,}  (earlier messages rewritten)"
        )
        print(f"    time lost to misses   : {_fmt_dur(sum(k['miss_prefill_s'] for k in kvs))}")
        print(
            f"    tokens recomputed     : ~{recomputed:,}  ({pct(recomputed, kv_in).strip()} of reported input)"
        )
        print(f"    re-prefill by misses  : ~{sum(k['wasted'] for k in kvs):,}")
    if not (cw or cr or kvs):
        print("  no cache data reported")

    print()
    print(f"Tool calls: {sum(tools.values()):,}")
    for name, n in tools.most_common():
        print(f"  {name:<28}{n:>6}  {pct(n, sum(tools.values()))}")

    errs = Counter(m for r in rows for m in r["errors"])
    print()
    print("Errors / cancellations")
    for m, n in errs.most_common():
        print(f"  {n}×  {m[:100]}")
    if not errs:
        print("  none")

    print()
    print("Share of token usage")
    for r in sorted((r for r in rows if r["calls"]), key=lambda r: -(r["inp"] + r["out"])):
        t = r["inp"] + r["out"]
        share = t / (tot_in + tot_out) * 100 if tot_in + tot_out else 0
        print(f"  {r['id'][:17]:<18}{t:>13,}  {share:5.1f}%  {'█' * round(share / 2)}")
    print("=" * WF)
    print()


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "jsonl",
        nargs="?",
        help="Session .jsonl file, or a folder to summarise all *.jsonl in it. "
        "Omit to auto-find the latest session.",
    )
    parser.add_argument(
        "--per-session",
        action="store_true",
        help="Folder mode: also print the full report for every session.",
    )
    parser.add_argument(
        "--exact",
        action="store_true",
        help="Use Anthropic count_tokens API for exact system+tools size (needs ANTHROPIC_API_KEY).",
    )
    parser.add_argument(
        "--miss-threshold",
        type=float,
        default=5.0,
        metavar="SEC",
        help="Prefill time that counts as a KV-cache miss for local providers (default: 5).",
    )
    args = parser.parse_args()

    if args.jsonl and Path(args.jsonl).is_dir():
        folder = Path(args.jsonl)
        files = session_files(folder.glob("*.jsonl"))
        if not files:
            print(f"No *.jsonl files in {folder}", file=sys.stderr)
            sys.exit(1)
        if args.per_session:
            for f in files:
                meta, events = load_session(f)
                print_report(meta, split_into_steps(events), miss_threshold_s=args.miss_threshold)
        print_folder_report(folder, files, args.miss_threshold)
        return

    if args.jsonl:
        path = Path(args.jsonl)
    else:
        path = auto_find_jsonl()
        if path is None:
            print("No session JSONL found. Pass a path explicitly.", file=sys.stderr)
            sys.exit(1)
        print(f"Auto-selected: {path}")

    meta, events = load_session(path)
    steps = split_into_steps(events)

    exact: dict[str, int] | None = None
    if args.exact:
        model = ""
        for e in events:
            if e.get("type") == "provider_meta":
                model = e.get("model", "")
                break
        print(f"  Measuring exact system/tools size via count_tokens (model={model})…")
        exact = count_tokens_exact(model)
        if exact:
            print(
                f"  → system_prompt={exact['system_prompt']:,}  tool_schemas={exact['tool_schemas']:,}"
            )
        else:
            print("  → count_tokens unavailable, falling back to estimates.")

    print_report(meta, steps, exact=exact, miss_threshold_s=args.miss_threshold)


if __name__ == "__main__":
    main()
