"""Render a :class:`Bundle` as compact text for the LLM (hard character budget)."""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from app.domain.constants import METRIC_DEFS
from app.domain.models import (
    BucketCell,
    Bundle,
    EventRow,
    HistoryInfo,
    MetricStat,
    TopProcesses,
    ms_to_dt,
)

DEFAULT_BUDGET = 12_000
SNAPSHOT_CHARS = 600
MESSAGE_CHARS = 240
TRUNCATION_MARK = "more lines omitted to fit the evidence budget)"


def _mark(omitted: int) -> str:
    return f"… ({omitted} {TRUNCATION_MARK}"


def fmt_num(value: float) -> str:
    if abs(value) >= 100:
        return str(round(value))
    return f"{value:.1f}".removesuffix(".0")


def window_label(start: datetime, end: datetime, tz: ZoneInfo) -> str:
    window_start, window_end = start.astimezone(tz), end.astimezone(tz)
    end_part = (
        window_end.strftime("%H:%M")
        if window_start.date() == window_end.date()
        else window_end.strftime("%Y-%m-%d %H:%M")
    )
    return f"{window_start.strftime('%Y-%m-%d %H:%M')} – {end_part} {window_start.strftime('%Z')}"


def event_line(event: EventRow, tz: ZoneInfo, with_date: bool) -> str:
    when = ms_to_dt(event.ts).astimezone(tz).strftime("%m-%d %H:%M:%S" if with_date else "%H:%M:%S")
    message = (
        event.message
        if len(event.message) <= MESSAGE_CHARS
        else event.message[:MESSAGE_CHARS] + "…"
    )
    repeat = f" (x{event.count})" if event.count > 1 else ""
    return f"[E{event.id}] {when} {event.topic}/{event.severity} {event.type}: {message}{repeat}"


def _names(processes: Sequence[dict[str, Any]], value_key: str, unit: str, limit: int = 3) -> str:
    parts = []
    for process in processes[:limit]:
        value = process.get(value_key)
        shown = f" {fmt_num(float(value))}{unit}" if isinstance(value, int | float) else ""
        parts.append(f"{process.get('name', '?')}{shown}")
    return ", ".join(parts)


def summarize_context(raw: str | None, limit: int = SNAPSHOT_CHARS) -> str:
    """One-line summary of a context snapshot JSON, truncated to ``limit`` characters."""
    if not raw:
        return ""
    try:
        ctx = json.loads(raw)
    except json.JSONDecodeError:
        return raw[:limit]
    if not isinstance(ctx, dict):
        return raw[:limit]
    parts: list[str] = []
    if ctx.get("top_cpu"):
        parts.append("top_cpu: " + _names(ctx["top_cpu"], "cpu_pct", "%"))
    if ctx.get("top_mem"):
        parts.append("top_mem: " + _names(ctx["top_mem"], "rss_mb", " MB"))
    psi = ctx.get("psi")
    if isinstance(psi, dict):
        parts.extend(f"psi {name} {fmt_num(float(value))}" for name, value in psi.items() if value)
    mem = ctx.get("memory")
    if isinstance(mem, dict):
        if "avail_mb" in mem:
            parts.append(f"avail {fmt_num(float(mem['avail_mb']))} MB")
        if mem.get("swap_used_mb"):
            parts.append(f"swap {fmt_num(float(mem['swap_used_mb']))} MB")
    load = ctx.get("load")
    if isinstance(load, dict) and "l1" in load:
        parts.append(f"load1 {fmt_num(float(load['l1']))}")
    disk = ctx.get("disk")
    if isinstance(disk, dict):
        parts.append(
            ", ".join(
                f"disk {name} {fmt_num(float(value))}"
                for name, value in disk.items()
                if isinstance(value, int | float) and name in {"util_pct", "used_pct", "write_kbps"}
            )
        )
    if ctx.get("failed_units"):
        parts.append("failed units: " + ", ".join(map(str, ctx["failed_units"][:5])))
    logs = ctx.get("recent_logs")
    if logs:
        parts.append("recent logs: " + " | ".join(str(entry)[:120] for entry in logs[-5:]))
    text = "; ".join(part for part in parts if part)
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _multi_day(bundle: Bundle, tz: ZoneInfo) -> bool:
    return bundle.window.start.astimezone(tz).date() != bundle.window.end.astimezone(tz).date()


def diagnostic_lines(bundle: Bundle, tz: ZoneInfo) -> list[str]:
    lines: list[str] = []
    if bundle.diagnostic_notice:
        lines.append(bundle.diagnostic_notice)
    if bundle.diagnostic_coverage:
        lines.append(
            "Extended diagnostic history is sampled, not exhaustive. Rates apply to the "
            "observation interval; unavailability is not zero. Process history is selected "
            "processes only. Service restart counters may reset; they are not restart totals."
        )
    for row in bundle.diagnostic_peaks:
        at = ms_to_dt(row["ts"]).astimezone(tz).strftime("%Y-%m-%d %H:%M:%S %Z")
        word = "Minimum" if row["metric"] == "free_bytes" else "Maximum observed"
        lines.append(
            f"- {word} {row['label']}: {fmt_num(row['value'])}{row['unit']}, "
            f"entity `{row['entity']}`, {at}, interval {row['interval_ms'] / 1000:g}s."
        )
    for row in bundle.diagnostic_coverage:
        first = ms_to_dt(row["first_ts"]).astimezone(tz).strftime("%m-%d %H:%M")
        last = ms_to_dt(row["last_ts"]).astimezone(tz).strftime("%m-%d %H:%M")
        interval = row.get("expected_interval_ms")
        expected = (
            max(1, int((bundle.window.end_ms - bundle.window.start_ms) / interval))
            if interval
            else None
        )
        coverage = f"{row['observations']}/{expected}" if expected else str(row["observations"])
        lines.append(
            f"- {row['category']} coverage: {coverage} observations, {first} to {last}; "
            f"{row['unavailable']} unavailable, {row['partial']} partial, "
            f"{row['warming_up']} warming-up entity samples."
        )
        if row.get("latest_status") in {"partial", "unavailable"}:
            lines.append(
                f"- {row['category']} latest collection limit: "
                f"{json.dumps(row.get('latest_details', {}), ensure_ascii=False)[:300]}"
            )
    return lines


def _metric_segment(stat: MetricStat, tz: ZoneInfo, with_date: bool = False) -> str:
    fmt = "%m-%d %H:%M" if with_date else "%H:%M"

    def at(ts: int) -> str:
        return ms_to_dt(ts * 1000).astimezone(tz).strftime(fmt)

    u = stat.unit
    bits: list[str] = []
    if stat.avg is not None:
        bits.append(f"avg {fmt_num(stat.avg)}{u}")
    if stat.p95 is not None:
        bits.append(f"p95 {fmt_num(stat.p95)}{u}")
    word = "min" if stat.lower_is_worse else "max"
    bits.append(f"{word} {fmt_num(stat.peak)}{u} at {at(stat.peak_ts)}")
    text = f"{stat.label} {', '.join(bits)}"
    others = [f"{at(ts)} {fmt_num(peak)}{u}" for ts, peak in stat.top_peaks[1:]]
    if others:
        text += f" (also {', '.join(others)})"
    return text


def _metrics_section(bundle: Bundle, tz: ZoneInfo) -> list[str]:
    if not bundle.metrics_summary:
        return []
    lines = ["METRICS"]
    with_date = _multi_day(bundle, tz)
    for topic in bundle.topics:
        segs = [
            _metric_segment(stat, tz, with_date)
            for stat in bundle.metrics_summary
            if stat.topic is topic
        ]
        if segs:
            lines.append(f"- {topic.value}: " + "; ".join(segs))
    return lines


def _events_section(bundle: Bundle, tz: ZoneInfo, with_date: bool) -> list[str]:
    if not bundle.events:
        return ["EVENTS: none with severity warning or above for these topics in this window"]
    lines = [f"EVENTS (showing {len(bundle.events)} of {bundle.events_total})"]
    lines += [
        event_line(event, tz, with_date)
        for event in sorted(bundle.events, key=lambda event: event.ts)
    ]
    return lines


def _failed_section(bundle: Bundle, tz: ZoneInfo, with_date: bool) -> list[str]:
    shown = {event.id for event in bundle.events}
    extra = [event for event in bundle.failed_services if event.id not in shown]
    if not extra:
        return []
    return ["FAILED SERVICES"] + [event_line(event, tz, with_date) for event in extra]


def _snapshots_section(bundle: Bundle, tz: ZoneInfo) -> list[str]:
    if not bundle.snapshots:
        return []
    lines = ["CONTEXT SNAPSHOTS"]
    for ev in bundle.snapshots:
        lines.append(f"[E{ev.id}] {summarize_context(ev.context_json)}")
    return lines


def _procs_section(top: TopProcesses | None, tz: ZoneInfo, with_date: bool = False) -> list[str]:
    if top is None:
        return []
    fmt = "%m-%d %H:%M" if with_date else "%H:%M"
    at = ms_to_dt(top.minute_ts * 1000).astimezone(tz).strftime(fmt)
    lines = [f"TOP PROCESSES (at peak minute {at})"]
    lines.append(
        "Context snapshot, not each process's full-window peak. A large RSS alone is not "
        "memory pressure or a fault; correlate with available RAM, swap, PSI or OOM evidence."
    )
    if top.top_cpu:
        lines.append("- by cpu: " + _names(top.top_cpu, "cpu_pct", "%", 5))
    if top.top_mem:
        lines.append("- by memory: " + _names(top.top_mem, "rss_mb", " MB", 5))
    return lines


def _duration(seconds: int) -> str:
    days, rest = divmod(max(seconds, 0), 86400)
    hours, rest = divmod(rest, 3600)
    minutes = rest // 60
    if days:
        return f"{days} days {hours} hours"
    if hours:
        return f"{hours} hours {minutes} minutes"
    return f"{minutes} minutes"


def _history_line(history: HistoryInfo, tz: ZoneInfo) -> str:
    def local(ts: int) -> str:
        return ms_to_dt(ts * 1000).astimezone(tz).strftime("%Y-%m-%d %H:%M %Z")

    span = history.last_minute_ts - history.first_minute_ts
    text = (
        f"DATABASE HISTORY: the daemon has been recording since {local(history.first_minute_ts)} "
        f"(latest sample {local(history.last_minute_ts)}, a span of {_duration(span)}; "
        f"{history.minutes_recorded} minutes of data recorded)"
    )
    if history.daemon_started_ts is not None:
        started = history.daemon_started_ts // 1000
        text += (
            f"; the current daemon process started {local(started)} "
            f"({_duration(history.last_minute_ts - started)} before the latest sample)"
        )
    return text


def _cell_text(cell: BucketCell | None, unit: str, tz: ZoneInfo) -> str:
    if cell is None:
        return "-"
    at = ms_to_dt(cell.peak_ts * 1000).astimezone(tz).strftime("%H:%M")
    return f"{fmt_num(cell.peak)}{unit} (at {at})"


def _bucket_table(bundle: Bundle, tz: ZoneInfo) -> list[str]:
    if not bundle.buckets or bundle.bucket_unit is None:
        return []
    defs = [metric for metric in METRIC_DEFS if metric.key in bundle.bucket_keys]
    per_day = bundle.bucket_unit == "day"
    columns = ["Day" if per_day else "Hour", "Minutes recorded"]
    for metric in defs:
        columns.append(f"{metric.label} {'min' if metric.lower_is_worse else 'max'}")
        if metric.avg_col:
            columns.append(f"{metric.label} avg")
    fmt = "%Y-%m-%d" if per_day else "%Y-%m-%d %H:00"
    lines = ["| " + " | ".join(columns) + " |", "|" + "---|" * len(columns)]
    for row in bundle.buckets:
        label = ms_to_dt(row.start_ts * 1000).astimezone(tz).strftime(fmt)
        cells = [label, str(row.minutes)]
        for metric in defs:
            cell = row.cells.get(metric.key)
            cells.append(_cell_text(cell, metric.unit, tz))
            if metric.avg_col:
                avg = cell.avg if cell else None
                cells.append("-" if avg is None else f"{fmt_num(avg)}{metric.unit}")
        lines.append("| " + " | ".join(cells) + " |")
    return lines


def breakdown_table(bundle: Bundle, tz: ZoneInfo) -> str:
    """The per-day / per-hour Markdown table, built in Python so the numbers are exact."""
    return "\n".join(_bucket_table(bundle, tz))


def _header(bundle: Bundle, tz: ZoneInfo) -> list[str]:
    window = bundle.window
    label = window_label(window.start, window.end, tz)
    suffix = f" ({window.note})" if window.assumed and window.note else ""
    lines = [
        f"TIME WINDOW: {label}{suffix}",
        "TOPICS: " + ", ".join(topic.value for topic in bundle.topics),
    ]
    if not bundle.db_available:
        lines.append(
            "DATA COVERAGE: the events database is not available (the daemon may not be "
            "running or has not recorded anything yet). No evidence could be gathered; "
            "report this to the user and do not guess."
        )
        return lines
    lines.append(
        f"DATA COVERAGE: {bundle.minutes_recorded}/{bundle.minutes_expected} minutes recorded"
    )
    if bundle.history is not None:
        lines.append(_history_line(bundle.history, tz))
    if bundle.minutes_recorded == 0 and not bundle.diagnostic_coverage:
        window_start = window.start.astimezone(tz).strftime("%H:%M")
        window_end = window.end.astimezone(tz).strftime("%H:%M")
        short = f"{window_start}–{window_end}"
        lines.append(
            f"No data recorded for {short}; daemon may have been stopped. "
            "Report this to the user and do not guess."
        )
    return lines


def _fit(lines: list[str], budget: int) -> tuple[list[str], int]:
    """Keep whole lines while they fit in ``budget`` characters (newlines included)."""
    total = sum(len(line) + 1 for line in lines)
    if total <= budget:
        return lines, budget - total
    reserve = len(_mark(len(lines))) + 1
    out: list[str] = []
    used = 0
    for line in lines:
        if used + len(line) + 1 + reserve > budget:
            break
        out.append(line)
        used += len(line) + 1
    if len(out) < 2:  # a bare section title is useless
        return [], budget
    mark = _mark(len(lines) - len(out))
    return [*out, mark], budget - used - len(mark) - 1


def render_bundle(bundle: Bundle, tz: ZoneInfo, budget: int = DEFAULT_BUDGET) -> str:
    """Render the bundle; sections are dropped lowest priority first when over budget.

    Priority (high to low): header, events (incl. failed services), snapshots, metrics, processes.
    """
    with_date = _multi_day(bundle, tz)
    header = _header(bundle, tz)
    events = _events_section(bundle, tz, with_date) + _failed_section(bundle, tz, with_date)
    sections: dict[str, list[str]] = {
        "events": events if bundle.db_available else [],
        "diagnostics": diagnostic_lines(bundle, tz),
        "snapshots": _snapshots_section(bundle, tz),
        "metrics": _metrics_section(bundle, tz),
        "processes": _procs_section(bundle.top_processes, tz, with_date),
    }
    separators = 2 * 5
    remaining = budget - sum(len(line) + 1 for line in header) - separators
    fitted: dict[str, list[str]] = {}
    for name in ("events", "diagnostics", "snapshots", "metrics", "processes"):
        fitted[name], remaining = _fit(sections[name], max(remaining, 0))

    blocks = [
        header,
        fitted["metrics"],
        fitted["diagnostics"],
        fitted["events"],
        fitted["snapshots"],
        fitted["processes"],
    ]
    return "\n\n".join("\n".join(block) for block in blocks if block)
