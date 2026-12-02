"""Deterministic evidence renderers and descriptions.

Every figure here comes from ``events.db`` or from one of the fixed probes listed in
docs/DATA_SOURCES.md, so nothing can be invented.
"""

from __future__ import annotations

import json
import re
from zoneinfo import ZoneInfo

from app.domain.constants import METRIC_DEFS
from app.domain.diagnostics import DIAGNOSTIC_METRICS
from app.domain.models import Bundle, EventGroup, MetricStat, ms_to_dt
from app.services.bundle_renderer import (
    _multi_day,
    _procs_section,
    breakdown_table,
    diagnostic_lines,
    fmt_num,
    window_label,
)
from app.services.system_probes import ProbeResult, parse_gpus, parse_running_services

MAX_GROUPS_SHOWN = 8
MAX_SERVICES_SHOWN = 120
MESSAGE_CHARS = 160

SOURCE_METRICS = "`events.db` table `metrics_1m` (one row per minute)"
SOURCE_EVENTS = "`events.db` table `events` (warning, error and critical events)"


def with_source(text: str, source: str) -> str:
    return f"{text}\n\n_Data source: {source}_"


_SOURCE_FOOTER_RE = re.compile(r"\n*_Data source:.*_\s*$", re.S)


def strip_source_footer(text: str) -> str:
    """Remove the trailing data-source line so the model never sees (or copies) it."""
    return _SOURCE_FOOTER_RE.sub("", text).rstrip()


def window_line(bundle: Bundle, tz: ZoneInfo) -> str:
    w = bundle.window
    suffix = f" ({w.note})" if w.assumed and w.note else ""
    return f"Time window analyzed: {window_label(w.start, w.end, tz)}{suffix}"


def _local(ts_ms: int, tz: ZoneInfo, with_date: bool = True) -> str:
    fmt = "%m-%d %H:%M" if with_date else "%H:%M"
    return ms_to_dt(ts_ms).astimezone(tz).strftime(fmt)


def table_answer(bundle: Bundle, tz: ZoneInfo) -> str:
    """Per-day / per-hour table plus the overall extreme of every column, all computed in Python."""
    if bundle.diagnostic_metric:
        _, _, label, unit = DIAGNOSTIC_METRICS[bundle.diagnostic_metric]
        lines = [
            window_line(bundle, tz),
            "",
            f"| Period | Observed extreme: {label} ({unit.strip() or 'count'}) | Entity | Time |",
            "|---|---|---|---|",
        ]
        if not bundle.diagnostic_buckets:
            return report_answer(bundle, tz)
        for row in bundle.diagnostic_buckets:
            if row["value"] is None:
                lines.append(f"| {row['label']} | No recorded numeric evidence | - | - |")
            else:
                at = ms_to_dt(row["ts"]).astimezone(tz).strftime("%m-%d %H:%M:%S")
                entity = str(row["entity"]).replace("|", "\\|").replace("\n", " ")
                lines.append(f"| {row['label']} | {fmt_num(row['value'])} | `{entity}` | {at} |")
        lines += ["", *diagnostic_lines(bundle, tz)]
        return with_source("\n".join(lines), "`events.db` table `diagnostic_samples`")
    lines = [window_line(bundle, tz), "", breakdown_table(bundle, tz), ""]
    defs = [metric for metric in METRIC_DEFS if metric.key in bundle.bucket_keys]
    for metric in defs:
        cells = [row.cells[metric.key] for row in bundle.buckets if metric.key in row.cells]
        if not cells:
            continue
        best = (min if metric.lower_is_worse else max)(cells, key=lambda cell: cell.peak)
        word = "Lowest" if metric.lower_is_worse else "Highest"
        at = _local(best.peak_ts * 1000, tz)
        lines.append(f"- {word} {metric.label}: **{fmt_num(best.peak)}{metric.unit}** at {at}")
    if bundle.minutes_recorded < bundle.minutes_expected:
        lines += [
            "",
            f"Recorded metric data covers {bundle.minutes_recorded} of "
            f"{bundle.minutes_expected} minutes; missing periods are not shown.",
        ]
    return with_source("\n".join(lines).rstrip(), SOURCE_METRICS)


def disk_network_peak_answer(bundle: Bundle, tz: ZoneInfo) -> str:
    """Host-wide throughput peaks, directly from per-minute stored sample maxima."""
    labels = (
        ("disk_read", "Disk read"),
        ("disk_write", "Disk write"),
        ("net_rx", "Network received"),
        ("net_tx", "Network sent"),
    )
    stats = {stat.key: stat for stat in bundle.metrics_summary}
    lines = [
        window_line(bundle, tz),
        "",
        "| Metric | Highest recorded rate | Peak minute |",
        "|---|---:|---|",
    ]
    for key, label in labels:
        stat = stats.get(key)
        if stat is None:
            lines.append(f"| {label} | Not recorded | — |")
        else:
            at = ms_to_dt(stat.peak_ts * 1000).astimezone(tz).strftime("%Y-%m-%d %H:%M %Z")
            lines.append(f"| {label} | {stat.peak:,.2f} KiB/s | {at} |")
    lines += [
        "",
        f"Recorded metrics cover {bundle.minutes_recorded} of {bundle.minutes_expected} minutes. "
        "Rates are host-wide sums of monitored devices or interfaces, not individual device peaks; "
        "virtual interfaces can count the same traffic more than once. "
        "Peaks are sampled rates, with the minute of the sample shown.",
    ]
    return with_source("\n".join(lines), SOURCE_METRICS)


def _group_line(g: EventGroup, tz: ZoneInfo) -> str:
    message = g.last_message
    if len(message) > MESSAGE_CHARS:
        message = message[:MESSAGE_CHARS] + "…"
    times = (
        f"at {_local(g.last_ts, tz)}"
        if g.first_ts == g.last_ts
        else f"first {_local(g.first_ts, tz)}, last {_local(g.last_ts, tz)}"
    )
    return (
        f"- **{g.type}** ({g.topic}, {g.severity}) ×{g.occurrences}, {times}. "
        f"Latest [E{g.last_id}]: {message}"
    )


def _metric_text(stat: MetricStat, tz: ZoneInfo, with_date: bool) -> str:
    fmt = "%m-%d %H:%M" if with_date else "%H:%M"
    at = ms_to_dt(stat.peak_ts * 1000).astimezone(tz).strftime(fmt)
    word = "min" if stat.lower_is_worse else "max"
    avg = f"avg {fmt_num(stat.avg)}{stat.unit}, " if stat.avg is not None else ""
    if stat.key.startswith("psi_"):
        return f"{stat.label} (10-second average) {word} {fmt_num(stat.peak)}% at {at}"
    return f"{stat.label} {avg}{word} {fmt_num(stat.peak)}{stat.unit} at {at}"


def _metric_lines(bundle: Bundle, tz: ZoneInfo) -> list[str]:
    """One short line per topic; metrics that never rose above zero are left out as noise."""
    with_date = _multi_day(bundle, tz)
    lines: list[str] = []
    for topic in bundle.topics:
        stats = [
            stat
            for stat in bundle.metrics_summary
            if stat.topic is topic and (stat.lower_is_worse or stat.peak > 0)
        ]
        if stats:
            text = "; ".join(_metric_text(stat, tz, with_date) for stat in stats)
            lines.append(f"- {topic.value}: {text}")
    return lines


def _service_change_detail(group: EventGroup) -> tuple[str, bool]:
    if group.type != "service_state_changed" or not group.last_fields_json:
        return "", False
    try:
        fields = json.loads(group.last_fields_json)
    except (TypeError, ValueError):
        return "recorded service details could not be decoded", False
    if not isinstance(fields, dict):
        return "recorded service details are malformed", False
    previous, current = fields.get("previous"), fields.get("current")
    if not isinstance(previous, dict) or not isinstance(current, dict):
        return "previous or current service details are unavailable", False
    details: list[str] = []
    old_count, new_count = previous.get("NRestarts"), current.get("NRestarts")
    restart_increased = False
    if type(old_count) is int and type(new_count) is int and new_count > old_count:
        restart_increased = True
        details.append(
            f"automatic restart counter rose from {old_count} to {new_count} "
            f"(+{new_count - old_count} between these samples; not a whole-window total)"
        )
    active = current.get("active")
    if isinstance(active, str) and active:
        details.append(f"latest observed state: {active[:120]}")
    result = current.get("Result")
    if isinstance(result, str) and result:
        details.append(f"latest result: {result[:120]}")
    return "; ".join(details), restart_increased or active == "failed"


def report_answer(bundle: Bundle, tz: ZoneInfo) -> str:
    """Overall / abnormal-behaviour report for the window and topics of the question."""
    lines = [window_line(bundle, tz), ""]
    if bundle.minutes_recorded == 0 and not bundle.diagnostic_coverage and not bundle.events_total:
        lines.append(
            "No data was recorded in this window (the daemon may have been stopped), "
            "so nothing can be said about it."
        )
        if bundle.diagnostic_notice:
            lines.append(bundle.diagnostic_notice)
        return with_source("\n".join(lines), SOURCE_METRICS)

    if bundle.events_total == 0:
        lines.append(
            "**No abnormal behaviour was recorded:** there were no warning, error or critical "
            "events for these topics in this window."
        )
    else:
        by_sev: dict[str, int] = {}
        for g in bundle.event_groups:
            by_sev[g.severity] = by_sev.get(g.severity, 0) + g.rows
        counts = ", ".join(f"{group_rows} {sev}" for sev, group_rows in by_sev.items())
        lines.append(
            f"**{bundle.events_total} notable events** (warning or higher) were recorded: "
            f"{counts}. "
            "This includes collector/coverage events; it is not a count of system failures."
        )
    if bundle.minutes_recorded < bundle.minutes_expected * 0.9:
        lines.append(
            f"Data exists for {bundle.minutes_recorded} of {bundle.minutes_expected} minutes "
            "in this window."
        )

    if bundle.event_groups:
        if any(
            group.severity in {"warning", "error", "critical"}
            and (group.type == "service_failed" or _service_change_detail(group)[1])
            for group in bundle.event_groups
        ):
            lines.append(
                "Status guidance: Attention needed: a service restart counter increased or a "
                "service was observed failed. The impact and cause are not established."
            )
        lines += ["", "**Events**"]
        observed = [g for g in bundle.event_groups if g.type != "collector_error"]
        collection = [g for g in bundle.event_groups if g.type == "collector_error"]
        if observed:
            lines += ["**Observed system events**"]
            for group in observed[:MAX_GROUPS_SHOWN]:
                finding = group.type.replace("_", " ")
                evidence = (
                    (
                        f"{_local(group.last_ts, tz)} [E{group.last_id}]: "
                        f"{group.last_message[:MESSAGE_CHARS]}"
                    )
                    .replace("|", "\\|")
                    .replace("\n", " ")
                )
                detail, _ = _service_change_detail(group)
                if group.type == "service_state_changed" and group.last_unit:
                    unit = group.last_unit[:MESSAGE_CHARS].replace("|", "\\|").replace("\n", " ")
                    evidence += f"; latest unit: {unit}"
                if group.type == "service_failed" and group.last_unit:
                    unit = group.last_unit[:MESSAGE_CHARS].replace("|", "\\|").replace("\n", " ")
                    evidence += f"; latest failed unit: {unit}"
                if detail:
                    evidence += "; " + detail.replace("|", "\\|").replace("\n", " ")
                if group.type == "service_state_changed":
                    finding = "service state/restart changes (may involve multiple services)"
                elif group.type == "service_failed":
                    finding = "service failures (may involve multiple services)"
                meaning = (
                    "Tasks waited for CPU; not proof of high total CPU use or an outage."
                    if group.type == "pressure_high" and group.topic == "cpu"
                    else "Check the latest named service; impact is not established."
                    if group.type == "service_state_changed"
                    else "The named service entered a failed state; impact and cause are unknown."
                    if group.type == "service_failed"
                    else "Recorded event; impact and cause require supporting evidence."
                )
                lines.append(
                    f"- {finding}: {group.occurrences} occurrences. Latest: {evidence}. {meaning}"
                )
            if len(observed) > MAX_GROUPS_SHOWN:
                lines.append(f"- … and {len(observed) - MAX_GROUPS_SHOWN} more system event groups")
        else:
            lines.append("No non-collector warning/error event groups were returned.")
        if collection:
            lines += [
                "",
                "**Monitoring limitations (not evidence of workload failures)**",
                "Collector errors describe gaps/limits in monitoring. Rotating/bounded collection "
                "does not establish that a container, service or host failed.",
            ]
            lines += [_group_line(g, tz) for g in collection[:MAX_GROUPS_SHOWN]]
            if len(collection) > MAX_GROUPS_SHOWN:
                lines.append(
                    f"- … and {len(collection) - MAX_GROUPS_SHOWN} more collection event groups"
                )
    metrics = _metric_lines(bundle, tz)
    if metrics:
        lines += ["", "**Metrics**", *metrics]
    diagnostics = diagnostic_lines(bundle, tz)
    if diagnostics:
        lines += ["", "**Extended diagnostics**", *diagnostics]
    procs = _procs_section(bundle.top_processes, tz, _multi_day(bundle, tz))
    if procs:
        lines += ["", f"**{procs[0].capitalize()}**", *procs[1:]]
    return with_source(
        "\n".join(lines),
        f"{SOURCE_METRICS}, {SOURCE_EVENTS} and recorded `diagnostic_samples` when available",
    )


def services_answer(result: ProbeResult) -> str:
    services = parse_running_services(result.output) if result.ok else []
    if not result.ok or not services:
        reason = result.output or "no output"
        text = f"I could not list the running services: `{reason}`"
    else:
        shown = services[:MAX_SERVICES_SHOWN]
        lines = [f"**{len(services)} services are running** (systemd, state `running`):", ""]
        lines += [
            f"- `{service.unit}`: {service.description}"
            if service.description
            else f"- `{service.unit}`"
            for service in shown
        ]
        if len(services) > len(shown):
            lines.append(f"- … and {len(services) - len(shown)} more")
        text = "\n".join(lines)
    return with_source(text, f"live command `{result.command}`")


def capabilities_answer(retention_days: int, model: str) -> str:
    """What SysSage can answer and which data each kind of answer is analysed from."""
    text = f"""\
I'm **SysSage**, a local, read-only troubleshooting assistant for this Linux machine. Everything \
stays on this machine. I use recorded evidence and approved live diagnostics.

**What I can do, and the data I analyze for it**

- **Overall health and abnormal behaviour** ("any abnormal behaviour in the past 3 days?", \
"overall health summary"): I analyze the per-minute metrics and the warning, error and critical \
events recorded in `events.db`.
- **Usage and peaks** ("highest CPU usage in the past 14 days", "memory status"): I analyze \
`metrics_1m` for CPU, load, memory, swap, disk, network and pressure, with the time each peak \
happened.
- **Per-day or per-hour tables** ("highest CPU per day for the past 5 days in a table"): I group \
the per-minute metrics by local day or hour.
- **Why something happened** ("why was the CPU pressure high yesterday?"): I send the matching \
events, metrics and top processes to the local language model (`{model}`), which explains the \
likely cause and cites event IDs like [E123]. It can look up more events, metrics, logs and \
process snapshots if needed.
- **Running services** ("what services are running as daemons?"): I run \
`systemctl list-units --type=service --state=running` right now. Failed services come from \
recorded systemd events.
- **journald** ("what about journald?"): I check the journal events and collector errors in \
`events.db`.
- **GPU** ("what is the GPU status?"): I run `nvidia-smi` right now.
- **Live diagnostics** ("details for PID 123", "which ports are listening?", \
"status of nginx.service"): the local model selects approved read-only tools for OS and CPU \
hardware, uptime/load, current CPU sampling, hardware temperature sensors, RAM/swap, pressure, \
processes, disks/mounts, \
network addresses/counters/routes/sockets, service state and recent journal entries.
- **Additional live queries**: the model can propose commands within reviewed read-only \
argument rules, including established connections and GPU index/field selection. It receives \
each command's output or error, retrieves more evidence if needed, then answers your question.
- **How long I have been recording** ("since when are you running?"): I read the first and last \
recorded minute from `events.db`.
- **Follow-ups**: "and the network?" or "an hour earlier" reuse the previous time window.

**Limits**

- I keep {retention_days} days of history. If you ask for longer (for example "last month"), I \
answer from the stored {retention_days} days and say so.
- I am a retrieval system: I refuse requests to change configuration, restart services, \
kill processes, install software or delete files. I cannot execute arbitrary commands, \
use sudo or read arbitrary file paths.
- Live diagnostics describe now, not the past. Tools may be unavailable or lack permissions; \
I report these limits rather than invent results.
- GPU history, service state/restarts, CPU modes, VM activity, per-device latency, inodes, \
network/TCP counters, selected process I/O/descriptors, cgroups and temperature are recorded \
by the updated daemon when accessible. This begins after installation; missing data is not \
backfilled and hardware/permission limits are reported."""
    return text


def gpu_answer(result: ProbeResult) -> str:
    gpus = parse_gpus(result.output) if result.ok else []
    if not gpus:
        text = (
            "I could not read the GPU status. The `nvidia-smi` command reported:\n\n"
            f"> {(result.output or 'no output').replace(chr(10), chr(10) + '> ')}\n\n"
            "This live probe needs a working NVIDIA driver. Historical GPU answers use only "
            "telemetry previously recorded by the updated daemon; failed or missing collection "
            "cannot be reconstructed."
        )
    else:
        lines = ["**GPU status right now:**", ""]
        for g in gpus:
            lines.append(
                f"- GPU {g.index} ({g.name}): utilization {g.util_pct}%, memory "
                f"{g.mem_used_mb}/{g.mem_total_mb} MB, temperature {g.temp_c} °C"
            )
        text = "\n".join(lines)
    return with_source(text, f"live command `{result.command}`")


def journal_answer(
    groups: list[EventGroup],
    daemon_started_ms: int | None,
    can_read: bool,
    retention_days: int,
    tz: ZoneInfo,
) -> str:
    errors = [g for g in groups if g.type == "collector_error" and "journal" in g.last_message]
    journal_events = [g for g in groups if g.source == "journald"]
    failing = bool(errors) and (
        daemon_started_ms is None or errors[0].last_ts >= daemon_started_ms - 60_000
    )
    if failing:
        err = errors[0]
        lines = [
            "**journald is not being collected right now.** The daemon's `journal` collector "
            f"cannot read the journal: [E{err.last_id}] {err.last_message} "
            f"(seen {err.occurrences} times, latest {_local(err.last_ts, tz)}).",
            "",
            "Because of that, SysSage has no journal-derived events (OOM kills, disk I/O "
            "errors, segfaults, SSH and sudo activity, service failures).",
            "",
            "To fix it, add the daemon's user to the `systemd-journal` group "
            "(`sudo usermod -aG systemd-journal <user>`), log in again and restart the daemon.",
        ]
        if not can_read:
            lines.append(
                "The account running SysSage is currently not in `adm` or `systemd-journal`."
            )
    elif journal_events:
        lines = [
            f"**journald is being collected.** Notable journal events in the past "
            f"{retention_days} days:",
            "",
            *[_group_line(g, tz) for g in journal_events[:MAX_GROUPS_SHOWN]],
        ]
    else:
        lines = [
            f"**journald is being collected**, and no warning-or-higher journal events were "
            f"recorded in the past {retention_days} days."
        ]
    return with_source(
        "\n".join(lines),
        f"{SOURCE_EVENTS}, event source `journald` and `collector_error`, plus a check of the "
        "account's `adm`/`systemd-journal` group membership",
    )
