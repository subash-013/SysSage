"""Standard evidence gathering: plain SQL + Python statistics, no LLM (SPEC 10.6)."""

from __future__ import annotations

import logging
import math
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta, tzinfo
from typing import Any
from zoneinfo import ZoneInfo

from app.db.events_repo import EventsRepo, parse_process_list
from app.domain.constants import (
    METRIC_DEFS,
    NOTABLE_SEVERITIES,
    PROCESS_TOPICS,
    MetricDef,
    Topic,
)
from app.domain.diagnostics import (
    DEFAULT_DIAGNOSTIC_METRICS,
    DIAGNOSTIC_METRICS,
    DIAGNOSTIC_TOPICS,
)
from app.domain.models import (
    BucketCell,
    BucketRow,
    Bundle,
    EventGroup,
    HistoryInfo,
    MetricStat,
    TimeWindow,
    TopProcesses,
    ms_to_dt,
)
from app.errors import DbUnavailableError

logger = logging.getLogger(__name__)

MAX_EVENTS = 40
MAX_FAILED_SERVICES = 10
MAX_SNAPSHOTS = 5
MAX_BUCKET_METRICS = 8


def percentile(sorted_values: Sequence[float], pct: float) -> float:
    """Nearest-rank percentile of an ascending list."""
    rank = max(1, math.ceil(pct / 100 * len(sorted_values)))
    return sorted_values[rank - 1]


def compute_metric_stat(definition: MetricDef, rows: Sequence[dict[str, Any]]) -> MetricStat | None:
    series = [
        (int(row["ts_minute"]), float(row[definition.peak_col]))
        for row in rows
        if row.get(definition.peak_col) is not None
    ]
    if not series:
        return None
    worst_first = sorted(series, key=lambda point: point[1], reverse=not definition.lower_is_worse)
    values = sorted(reading for _, reading in series)
    avg: float | None = None
    if definition.avg_col:
        avgs = [
            float(row[definition.avg_col])
            for row in rows
            if row.get(definition.avg_col) is not None
        ]
        avg = sum(avgs) / len(avgs) if avgs else None
    p95 = None if definition.lower_is_worse else percentile(values, 95)
    return MetricStat(
        key=definition.key,
        label=definition.label,
        unit=definition.unit,
        avg=avg,
        p95=p95,
        peak=worst_first[0][1],
        peak_ts=worst_first[0][0],
        top_peaks=tuple(worst_first[:3]),
        lower_is_worse=definition.lower_is_worse,
        topic=definition.topic,
    )


def bucket_definitions(defs: Sequence[MetricDef]) -> list[MetricDef]:
    """Metrics shown in a breakdown table: all of them for one or two topics, else one per topic."""
    topics = list(dict.fromkeys(definition.topic for definition in defs))
    if len(topics) <= 2:
        return list(defs)[:MAX_BUCKET_METRICS]
    return [
        next(definition for definition in defs if definition.topic is topic) for topic in topics
    ][:MAX_BUCKET_METRICS]


def compute_buckets(
    defs: Sequence[MetricDef], rows: Sequence[dict[str, Any]], tz: tzinfo, unit: str
) -> list[BucketRow]:
    """Group minute rows by local day (or hour) and take each metric's worst value per group."""
    groups: dict[int, list[dict[str, Any]]] = {}
    for row in rows:
        local = datetime.fromtimestamp(int(row["ts_minute"]), tz=UTC).astimezone(tz)
        local = local.replace(minute=0, second=0, microsecond=0)
        if unit == "day":
            local = local.replace(hour=0)
        groups.setdefault(int(local.timestamp()), []).append(row)
    out: list[BucketRow] = []
    for start_ts in sorted(groups):
        members = groups[start_ts]
        cells: dict[str, BucketCell] = {}
        for definition in defs:
            series = [
                (int(member["ts_minute"]), float(member[definition.peak_col]))
                for member in members
                if member.get(definition.peak_col) is not None
            ]
            if not series:
                continue
            pick = min if definition.lower_is_worse else max
            ts, value = pick(series, key=lambda point: point[1])
            avgs = (
                [
                    float(member[definition.avg_col])
                    for member in members
                    if member.get(definition.avg_col) is not None
                ]
                if definition.avg_col
                else []
            )
            cells[definition.key] = BucketCell(value, ts, sum(avgs) / len(avgs) if avgs else None)
        out.append(BucketRow(start_ts, len(members), cells))
    return out


class Gatherer:
    def __init__(self, repo: EventsRepo, tz: tzinfo = UTC) -> None:
        self._repo = repo
        self._tz = tz

    async def history(self) -> HistoryInfo | None:
        raw = await self._repo.history()
        return HistoryInfo(*raw[:3], daemon_started_ts=raw[3]) if raw else None

    async def event_window(self, event_id: int, half_width: timedelta) -> TimeWindow | None:
        """A window centred on a recorded event, or ``None`` if it does not exist."""
        try:
            event = await self._repo.get_event(event_id)
        except DbUnavailableError:
            return None
        if event is None:
            return None
        centre = ms_to_dt(event.ts)
        return TimeWindow(
            centre - half_width,
            centre + half_width,
            False,
            f"window around event E{event_id}",
        )

    async def notable_groups(self, start: datetime, end: datetime) -> list[EventGroup]:
        """Warning-and-above events of every topic between two instants, grouped by kind."""
        try:
            return await self._repo.event_groups(
                int(start.timestamp() * 1000),
                int(end.timestamp() * 1000),
                severities=NOTABLE_SEVERITIES,
                limit=50,
            )
        except DbUnavailableError:
            return []

    async def gather(
        self,
        window: TimeWindow,
        topics: Sequence[Topic],
        granularity: str | None = None,
        diagnostic_metric: str | None = None,
    ) -> Bundle:
        bundle = Bundle(window=window, topics=list(topics), minutes_expected=window.minutes)
        bundle.diagnostic_metric = diagnostic_metric
        if not await self._repo.is_available():
            bundle.db_available = False
            return bundle
        try:
            await self._fill(bundle, granularity)
        except DbUnavailableError:
            bundle.db_available = False
        return bundle

    async def _fill(self, bundle: Bundle, granularity: str | None) -> None:
        window, topics = bundle.window, bundle.topics
        topic_names = [topic.value for topic in topics]
        start_s = window.start_ms // 1000 // 60 * 60
        end_s = window.end_ms // 1000

        bundle.history = await self.history()
        categories = [
            category_name
            for category_name, diagnostic_topic in DIAGNOSTIC_TOPICS.items()
            if diagnostic_topic in topic_names
        ]
        if await self._repo.has_diagnostics():
            bundle.diagnostic_coverage = await self._repo.diagnostic_coverage(
                window.start_ms,
                window.end_ms,
                categories,
            )
            available = {entry["category"] for entry in bundle.diagnostic_coverage}
            for coverage in bundle.diagnostic_coverage:
                status_rows = await self._repo.diagnostic_rows(
                    window.start_ms,
                    window.end_ms,
                    coverage["category"],
                    entity="coverage",
                    limit=1,
                )
                if status_rows:
                    coverage["latest_status"] = status_rows[0]["status"]
                    coverage["latest_details"] = status_rows[0]["values"]
            missing = set(categories) - available
            if missing:
                bundle.diagnostic_notice = "No extended history for: " + ", ".join(sorted(missing))
            for metric in DEFAULT_DIAGNOSTIC_METRICS:
                category, _, label, unit = DIAGNOSTIC_METRICS[metric]
                if category not in available:
                    continue
                peak_rows = await self._repo.diagnostic_rows(
                    window.start_ms,
                    window.end_ms,
                    category,
                    metric=metric,
                    limit=1,
                )
                if peak_rows:
                    row = peak_rows[0]
                    bundle.diagnostic_peaks.append(
                        {
                            "metric": metric,
                            "label": label,
                            "unit": unit,
                            "value": row["metric_value"],
                            "entity": row["entity"],
                            "ts": row["ts"],
                            "interval_ms": row["interval_ms"],
                        }
                    )
            if bundle.diagnostic_metric is not None:
                metric = bundle.diagnostic_metric
                category, _, label, unit = DIAGNOSTIC_METRICS[metric]
                metric_rows = await self._repo.diagnostic_rows(
                    window.start_ms,
                    window.end_ms,
                    category,
                    metric=metric,
                    limit=1,
                )
                bundle.diagnostic_peaks = [
                    {
                        "metric": metric,
                        "label": label,
                        "unit": unit,
                        "value": row["metric_value"],
                        "entity": row["entity"],
                        "ts": row["ts"],
                        "interval_ms": row["interval_ms"],
                    }
                    for row in metric_rows
                ]
                if granularity:
                    timezone = self._tz if isinstance(self._tz, ZoneInfo) else ZoneInfo("UTC")
                    bundle.diagnostic_buckets = await self._repo.diagnostic_buckets(
                        window,
                        metric,
                        granularity,
                        timezone,
                    )
        else:
            bundle.diagnostic_notice = (
                "Extended diagnostic history is unavailable: restart the updated daemon "
                "to migrate the database and begin collecting. Older history is not backfilled."
            )

        recorded = await self._repo.count_metric_rows(start_s, end_s)
        bundle.minutes_recorded = min(recorded, bundle.minutes_expected)

        defs = [metric_def for metric_def in METRIC_DEFS if metric_def.topic in topics]
        want_processes = bool(PROCESS_TOPICS & set(topics))
        columns = [
            column
            for metric_def in defs
            for column in (metric_def.peak_col, metric_def.avg_col)
            if column
        ]
        if want_processes:
            columns += ["cpu_pct_max", "mem_used_pct_max"]
        rows: list[dict[str, Any]] = []
        if columns and recorded:
            rows = await self._repo.metric_rows(start_s, end_s, columns)
            bundle.metrics_summary = [
                stat
                for metric_def in defs
                if (stat := compute_metric_stat(metric_def, rows)) is not None
            ]
        if granularity and rows and defs:
            chosen = bucket_definitions(defs)
            bundle.bucket_unit = granularity
            bundle.bucket_keys = [metric_def.key for metric_def in chosen]
            bundle.buckets = compute_buckets(chosen, rows, self._tz, granularity)
        if want_processes and rows:
            bundle.top_processes = await self._top_processes(rows, Topic.CPU in topics)

        bundle.events_total = await self._repo.count_events(
            window.start_ms, window.end_ms, topics=topic_names, severities=NOTABLE_SEVERITIES
        )
        bundle.events = await self._repo.query_events(
            window.start_ms,
            window.end_ms,
            topics=topic_names,
            severities=NOTABLE_SEVERITIES,
            limit=MAX_EVENTS,
        )
        bundle.events_truncated = bundle.events_total > len(bundle.events)
        bundle.event_groups = await self._repo.event_groups(
            window.start_ms, window.end_ms, topics=topic_names, severities=NOTABLE_SEVERITIES
        )

        if Topic.SERVICES in topics:
            failed = await self._repo.query_events(
                window.start_ms,
                window.end_ms,
                types=["service_failed"],
                by_severity=False,
                limit=MAX_FAILED_SERVICES + 1,
            )
            bundle.failed_truncated = len(failed) > MAX_FAILED_SERVICES
            bundle.failed_services = failed[:MAX_FAILED_SERVICES]

        snaps = await self._repo.query_events(
            window.start_ms,
            window.end_ms,
            topics=topic_names,
            require_context=True,
            by_severity=False,
            limit=MAX_SNAPSHOTS + 1,
        )
        bundle.snapshots_truncated = len(snaps) > MAX_SNAPSHOTS
        bundle.snapshots = snaps[:MAX_SNAPSHOTS]

    async def _top_processes(
        self, rows: Sequence[dict[str, Any]], prefer_cpu: bool
    ) -> TopProcesses | None:
        primary, secondary = ("cpu_pct_max", "mem_used_pct_max")
        if not prefer_cpu:
            primary, secondary = secondary, primary
        for column in (primary, secondary):
            candidates = [row for row in rows if row.get(column) is not None]
            if not candidates:
                continue
            peak = max(candidates, key=lambda row: float(row[column]))
            minute_ts = int(peak["ts_minute"])
            pair = await self._repo.top_processes_at(minute_ts)
            if pair is None:
                continue
            top_cpu, top_mem = parse_process_list(pair[0]), parse_process_list(pair[1])
            if top_cpu or top_mem:
                return TopProcesses(minute_ts=minute_ts, top_cpu=top_cpu, top_mem=top_mem)
        return None
