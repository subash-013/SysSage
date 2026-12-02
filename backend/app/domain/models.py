"""Domain dataclasses shared across layers."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from app.domain.constants import Topic


def ms_to_dt(ms: int) -> datetime:
    return datetime.fromtimestamp(ms / 1000, tz=UTC)


def dt_to_ms(moment: datetime) -> int:
    return int(moment.timestamp() * 1000)


@dataclass(frozen=True)
class TimeWindow:
    """UTC-aware half-open window ``[start, end)``."""

    start: datetime
    end: datetime
    assumed: bool = False
    note: str = ""

    @property
    def start_ms(self) -> int:
        return dt_to_ms(self.start)

    @property
    def end_ms(self) -> int:
        return dt_to_ms(self.end)

    @property
    def minutes(self) -> int:
        return max(1, -(-int((self.end - self.start).total_seconds()) // 60))


@dataclass(frozen=True)
class EventRow:
    id: int
    ts: int
    topic: str
    severity: str
    source: str
    type: str
    message: str
    count: int = 1
    unit: str | None = None
    pid: int | None = None
    process_name: str | None = None
    fields_json: str | None = None
    context_json: str | None = None

    def brief(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "ts": ms_to_dt(self.ts).isoformat(),
            "topic": self.topic,
            "severity": self.severity,
            "type": self.type,
            "message": self.message,
            "count": self.count,
        }


@dataclass(frozen=True)
class MetricStat:
    key: str
    label: str
    unit: str
    avg: float | None
    p95: float | None
    peak: float
    peak_ts: int  # epoch seconds
    top_peaks: tuple[tuple[int, float], ...]
    lower_is_worse: bool
    topic: Topic


@dataclass(frozen=True)
class TopProcesses:
    minute_ts: int  # epoch seconds
    top_cpu: list[dict[str, Any]]
    top_mem: list[dict[str, Any]]


@dataclass(frozen=True)
class BucketCell:
    peak: float  # the lowest value for metrics where lower is worse
    peak_ts: int  # epoch seconds
    avg: float | None


@dataclass(frozen=True)
class BucketRow:
    """Per-day or per-hour aggregate of the metric rows that fall in one local-time bucket."""

    start_ts: int  # epoch seconds of the bucket start (local midnight / top of the hour)
    minutes: int
    cells: dict[str, BucketCell]


@dataclass(frozen=True)
class HistoryInfo:
    """What the events database actually holds, independent of the question's window."""

    first_minute_ts: int  # epoch seconds
    last_minute_ts: int
    minutes_recorded: int
    daemon_started_ts: int | None  # epoch ms of the latest daemon_started event


@dataclass(frozen=True)
class EventGroup:
    """Notable events of one (type, topic, severity, source) collapsed into a single line."""

    type: str
    topic: str
    severity: str
    source: str
    rows: int
    occurrences: int
    first_ts: int  # epoch ms
    last_ts: int
    last_id: int
    last_message: str
    last_unit: str | None = None
    last_fields_json: str | None = None


@dataclass
class Bundle:
    window: TimeWindow
    topics: list[Topic]
    db_available: bool = True
    minutes_recorded: int = 0
    minutes_expected: int = 0
    metrics_summary: list[MetricStat] = field(default_factory=list)
    events: list[EventRow] = field(default_factory=list)
    events_total: int = 0
    snapshots: list[EventRow] = field(default_factory=list)
    failed_services: list[EventRow] = field(default_factory=list)
    top_processes: TopProcesses | None = None
    events_truncated: bool = False
    snapshots_truncated: bool = False
    failed_truncated: bool = False
    history: HistoryInfo | None = None
    bucket_unit: str | None = None  # "day" | "hour"
    bucket_keys: list[str] = field(default_factory=list)
    buckets: list[BucketRow] = field(default_factory=list)
    event_groups: list[EventGroup] = field(default_factory=list)
    diagnostic_coverage: list[dict[str, Any]] = field(default_factory=list)
    diagnostic_peaks: list[dict[str, Any]] = field(default_factory=list)
    diagnostic_notice: str = ""
    diagnostic_metric: str | None = None
    diagnostic_buckets: list[dict[str, Any]] = field(default_factory=list)

    @property
    def event_ids(self) -> list[int]:
        seen: dict[int, None] = {}
        for ev in (*self.events, *self.snapshots, *self.failed_services):
            seen[ev.id] = None
        for group in self.event_groups:
            seen[group.last_id] = None
        return list(seen)


@dataclass
class SessionState:
    last_window: tuple[int, int] | None = None  # (start_ms, end_ms)
    last_topics: list[str] = field(default_factory=list)
    last_event_ids: list[int] = field(default_factory=list)
    timezone: str = "Asia/Kolkata"
    last_window_assumed: bool = False

    def to_json_obj(self) -> dict[str, Any]:
        window = (
            {"start": self.last_window[0], "end": self.last_window[1]} if self.last_window else None
        )
        return {
            "last_window": window,
            "last_topics": self.last_topics,
            "last_event_ids": self.last_event_ids,
            "timezone": self.timezone,
            "last_window_assumed": self.last_window_assumed,
        }

    @classmethod
    def from_json_obj(
        cls, payload: dict[str, Any], default_tz: str = "Asia/Kolkata"
    ) -> SessionState:
        raw = payload.get("last_window")
        window: tuple[int, int] | None = None
        if (
            isinstance(raw, dict)
            and isinstance(raw.get("start"), int)
            and isinstance(raw.get("end"), int)
        ):
            window = (raw["start"], raw["end"])
        return cls(
            last_window=window,
            last_topics=[str(topic) for topic in payload.get("last_topics", [])],
            last_event_ids=[int(i) for i in payload.get("last_event_ids", [])],
            timezone=str(payload.get("timezone", default_tz)),
            last_window_assumed=bool(payload.get("last_window_assumed", False)),
        )


@dataclass(frozen=True)
class ChatSession:
    id: str
    title: str
    created_at: int
    last_active: int
    state: SessionState = field(default_factory=SessionState)


@dataclass(frozen=True)
class ChatMessage:
    id: int
    session_id: str
    role: str
    content: str
    ts: int
    meta: dict[str, Any] | None = None


@dataclass(frozen=True)
class Extraction:
    """Result of time/topic extraction."""

    window: TimeWindow | None
    topics: list[Topic]
    notice: str | None = None
