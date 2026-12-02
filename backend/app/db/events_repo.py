"""Read-only repository over the daemon's events.db. SQL lives only here (SPEC 10.1)."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from app.db.sqlite import EventsDb
from app.domain.constants import METRIC_COLUMNS
from app.domain.diagnostics import DIAGNOSTIC_METRICS, DIAGNOSTIC_TOPICS
from app.domain.models import EventGroup, EventRow, TimeWindow
from app.errors import DbUnavailableError

_EVENT_COLS = (
    "id, ts, topic, severity, source, type, unit, pid, process_name, message, count, "
    "fields_json, context_json"
)
_SEVERITY_ORDER = (
    "CASE severity WHEN 'critical' THEN 0 WHEN 'error' THEN 1 WHEN 'warning' THEN 2 ELSE 3 END"
)


def _event(row: sqlite3.Row) -> EventRow:
    return EventRow(
        id=row["id"],
        ts=row["ts"],
        topic=row["topic"],
        severity=row["severity"],
        source=row["source"],
        type=row["type"],
        unit=row["unit"],
        pid=row["pid"],
        process_name=row["process_name"],
        message=row["message"],
        count=row["count"],
        fields_json=row["fields_json"],
        context_json=row["context_json"],
    )


def _in_clause(column: str, values: Sequence[str] | None, params: list[Any]) -> str | None:
    if not values:
        return None
    params.extend(values)
    return f"{column} IN ({','.join('?' * len(values))})"


class EventsRepo:
    def __init__(self, db: EventsDb) -> None:
        self._db = db

    async def has_diagnostics(self) -> bool:
        return bool(
            await self._db.select(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='diagnostic_samples'"
            )
        )

    async def diagnostic_coverage(
        self,
        start_ms: int,
        end_ms: int,
        categories: Sequence[str],
    ) -> list[dict[str, Any]]:
        if not categories or not await self.has_diagnostics():
            return []
        if any(category not in DIAGNOSTIC_TOPICS for category in categories):
            raise ValueError("unknown diagnostic category")
        params: list[Any] = [start_ms, end_ms]
        where = _in_clause("category", categories, params)
        rows = await self._db.select(
            "SELECT category, MIN(ts) AS first_ts, MAX(ts) AS last_ts, "
            "COUNT(DISTINCT ts) AS observations, COUNT(*) AS entity_samples, "
            "SUM(status='unavailable') AS unavailable, SUM(status='partial') AS partial, "
            "SUM(status='warming_up') AS warming_up, "
            "MAX(json_extract(values_json,'$.expected_interval_ms')) AS expected_interval_ms "
            f"FROM diagnostic_samples WHERE ts >= ? AND ts < ? AND {where} GROUP BY category",
            params,
        )
        return [dict(row) for row in rows]

    async def diagnostic_rows(
        self,
        start_ms: int,
        end_ms: int,
        category: str,
        *,
        entity: str | None = None,
        metric: str | None = None,
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        if category not in DIAGNOSTIC_TOPICS:
            raise ValueError("unknown diagnostic category")
        params: list[Any] = [start_ms, end_ms, category]
        condition = ""
        if entity is not None:
            condition = " AND entity = ?"
            params.append(entity)
        order = "ts DESC, entity"
        selected = ""
        if metric is not None:
            if metric not in DIAGNOSTIC_METRICS or DIAGNOSTIC_METRICS[metric][0] != category:
                raise ValueError("metric does not belong to diagnostic category")
            path = DIAGNOSTIC_METRICS[metric][1]
            selected = ", json_extract(values_json, ?) AS metric_value"
            params.insert(0, path)
            condition += " AND json_type(values_json, ?) IN ('integer','real')"
            params.append(path)
            order = f"metric_value {'ASC' if metric == 'free_bytes' else 'DESC'}, ts DESC, entity"
        params.append(max(1, min(51, limit)))
        rows = await self._db.select(
            f"SELECT ts, category, topic, entity, status, interval_ms, values_json{selected} "
            "FROM diagnostic_samples WHERE ts >= ? AND ts < ? AND category = ?"
            f"{condition} ORDER BY {order} LIMIT ?",
            params,
        )
        result = []
        for row in rows:
            diagnostic_row = dict(row)
            diagnostic_row["values"] = json.loads(diagnostic_row.pop("values_json"))
            result.append(diagnostic_row)
        return result

    async def diagnostic_buckets(
        self,
        window: TimeWindow,
        metric: str,
        unit: str,
        tz: ZoneInfo,
    ) -> list[dict[str, Any]]:
        if metric not in DIAGNOSTIC_METRICS or unit not in {"day", "hour"}:
            raise ValueError("unknown diagnostic metric or bucket unit")
        category, path, _, _ = DIAGNOSTIC_METRICS[metric]
        cursor = window.start.astimezone(tz).replace(minute=0, second=0, microsecond=0)
        if unit == "day":
            cursor = cursor.replace(hour=0)
        boundaries: list[tuple[int, int, str]] = []
        while cursor < window.end and len(boundaries) < 337:
            end = (
                cursor + timedelta(days=1)
                if unit == "day"
                else datetime.fromtimestamp(cursor.timestamp() + 3600, tz)
            )
            label = cursor.strftime("%Y-%m-%d" if unit == "day" else "%Y-%m-%d %H:00 %Z")
            boundaries.append(
                (
                    max(window.start_ms, int(cursor.timestamp() * 1000)),
                    min(window.end_ms, int(end.timestamp() * 1000)),
                    label,
                )
            )
            cursor = end
        if cursor < window.end:
            raise ValueError("too many diagnostic buckets; use daily grouping")
        params: list[Any] = [value for first, last, _ in boundaries for value in (first, last)]
        params += [path, category, path]
        placeholders = ",".join("(?,?)" for _ in boundaries)
        order = "ASC" if metric == "free_bytes" else "DESC"
        rows = await self._db.select(
            f"WITH bounds(first,last) AS (VALUES {placeholders}), observations AS ("
            "SELECT bounds.first, d.ts, d.entity, "
            "json_extract(d.values_json,?) AS value FROM bounds JOIN diagnostic_samples d "
            "ON d.ts >= bounds.first AND d.ts < bounds.last "
            "WHERE d.category=? AND json_type(d.values_json,?) IN ('integer','real')), "
            "ranked AS (SELECT *, COUNT(*) OVER (PARTITION BY first) AS samples, "
            f"ROW_NUMBER() OVER (PARTITION BY first ORDER BY value {order},ts,entity) AS rank "
            "FROM observations) SELECT first,ts,entity,value,samples "
            "FROM ranked WHERE rank=1 ORDER BY first",
            params,
        )
        indexed = {row["first"]: dict(row) for row in rows}
        return [
            {
                **indexed.get(first, {"first": first, "value": None, "samples": 0}),
                "label": label,
            }
            for first, _, label in boundaries
        ]

    async def is_available(self) -> bool:
        try:
            rows = await self._db.select(
                "SELECT name FROM sqlite_master WHERE type='table' AND name IN "
                "('events','metrics_1m')"
            )
        except DbUnavailableError:
            return False
        return len(rows) == 2

    async def status(self) -> str:
        """``ok`` | ``missing`` | ``error`` for the health endpoint."""
        try:
            await self._db.select("SELECT 1 FROM events LIMIT 1")
        except DbUnavailableError as exc:
            return "missing" if "exist" in exc.message or "no data" in exc.message else "error"
        return "ok"

    async def last_metric_ts(self) -> int | None:
        try:
            rows = await self._db.select("SELECT MAX(ts_minute) AS ts FROM metrics_1m")
        except DbUnavailableError:
            return None
        value = rows[0]["ts"] if rows else None
        return int(value) if value is not None else None

    async def history(self) -> tuple[int, int, int, int | None] | None:
        """(first minute, last minute, minute count, latest daemon_started ts in ms) from the DB."""
        try:
            rows = await self._db.select(
                "SELECT MIN(ts_minute) AS first, MAX(ts_minute) AS last, COUNT(*) AS n "
                "FROM metrics_1m"
            )
            started = await self._db.select(
                "SELECT MAX(ts) AS ts FROM events WHERE type = 'daemon_started'"
            )
        except DbUnavailableError:
            return None
        if not rows or rows[0]["first"] is None:
            return None
        ts = started[0]["ts"] if started else None
        return (
            int(rows[0]["first"]),
            int(rows[0]["last"]),
            int(rows[0]["n"]),
            int(ts) if ts is not None else None,
        )

    async def metric_rows(
        self, start_s: int, end_s: int, columns: Sequence[str]
    ) -> list[dict[str, Any]]:
        """Rows of ``metrics_1m`` with ``start_s <= ts_minute < end_s`` for whitelisted columns."""
        bad = [column for column in columns if column not in METRIC_COLUMNS]
        if bad:
            raise ValueError(f"unknown metric columns: {bad}")
        cols = ", ".join(dict.fromkeys(columns))
        select = f"ts_minute{', ' + cols if cols else ''}"
        sql = (
            f"SELECT {select} FROM metrics_1m "
            "WHERE ts_minute >= ? AND ts_minute < ? ORDER BY ts_minute"
        )
        rows = await self._db.select(sql, (start_s, end_s))
        return [dict(row) for row in rows]

    async def count_metric_rows(self, start_s: int, end_s: int) -> int:
        rows = await self._db.select(
            "SELECT COUNT(*) AS n FROM metrics_1m WHERE ts_minute >= ? AND ts_minute < ?",
            (start_s, end_s),
        )
        return int(rows[0]["n"])

    async def top_processes_at(self, minute_ts: int) -> tuple[str | None, str | None] | None:
        rows = await self._db.select(
            "SELECT top_cpu_json, top_mem_json FROM metrics_1m WHERE ts_minute = ?",
            (minute_ts,),
        )
        if not rows:
            return None
        return rows[0]["top_cpu_json"], rows[0]["top_mem_json"]

    def _event_filter(
        self,
        start_ms: int,
        end_ms: int,
        topics: Sequence[str] | None,
        severities: Sequence[str] | None,
        unit: str | None,
        types: Sequence[str] | None,
        require_context: bool,
    ) -> tuple[str, list[Any]]:
        params: list[Any] = [start_ms, end_ms]
        clauses = ["ts >= ?", "ts <= ?"]
        for clause in (
            _in_clause("topic", topics, params),
            _in_clause("severity", severities, params),
            _in_clause("type", types, params),
        ):
            if clause:
                clauses.append(clause)
        if unit:
            clauses.append("unit = ?")
            params.append(unit)
        if require_context:
            clauses.append("context_json IS NOT NULL")
        return " AND ".join(clauses), params

    async def query_events(
        self,
        start_ms: int,
        end_ms: int,
        *,
        topics: Sequence[str] | None = None,
        severities: Sequence[str] | None = None,
        unit: str | None = None,
        types: Sequence[str] | None = None,
        require_context: bool = False,
        by_severity: bool = True,
        limit: int = 40,
    ) -> list[EventRow]:
        where, params = self._event_filter(
            start_ms, end_ms, topics, severities, unit, types, require_context
        )
        order = f"{_SEVERITY_ORDER}, ts DESC" if by_severity else "ts DESC"
        rows = await self._db.select(
            f"SELECT {_EVENT_COLS} FROM events WHERE {where} ORDER BY {order}, id DESC LIMIT ?",
            (*params, int(limit)),
        )
        return [_event(row) for row in rows]

    async def count_events(
        self,
        start_ms: int,
        end_ms: int,
        *,
        topics: Sequence[str] | None = None,
        severities: Sequence[str] | None = None,
        unit: str | None = None,
        types: Sequence[str] | None = None,
        require_context: bool = False,
    ) -> int:
        where, params = self._event_filter(
            start_ms, end_ms, topics, severities, unit, types, require_context
        )
        rows = await self._db.select(f"SELECT COUNT(*) AS n FROM events WHERE {where}", params)
        return int(rows[0]["n"])

    async def event_groups(
        self,
        start_ms: int,
        end_ms: int,
        *,
        topics: Sequence[str] | None = None,
        severities: Sequence[str] | None = None,
        limit: int = 12,
    ) -> list[EventGroup]:
        """Events collapsed by (type, topic, severity, source), most severe then most frequent."""
        where, params = self._event_filter(start_ms, end_ms, topics, severities, None, None, False)
        rows = await self._db.select(
            "SELECT type, topic, severity, source, COUNT(*) AS n, SUM(count) AS occ, "
            "MIN(ts) AS first_ts, MAX(ts) AS last_ts "
            f"FROM events WHERE {where} GROUP BY type, topic, severity, source "
            f"ORDER BY {_SEVERITY_ORDER}, n DESC LIMIT ?",
            (*params, int(limit)),
        )
        groups: list[EventGroup] = []
        for group_row in rows:
            last_rows = await self._db.select(
                f"SELECT {_EVENT_COLS} FROM events WHERE {where} "
                "AND type = ? AND topic = ? AND severity = ? AND source = ? "
                "ORDER BY ts DESC, id DESC LIMIT 1",
                (
                    *params,
                    group_row["type"],
                    group_row["topic"],
                    group_row["severity"],
                    group_row["source"],
                ),
            )
            if not last_rows:
                raise DbUnavailableError(
                    "The event group changed while it was being read; please try again."
                )
            last = _event(last_rows[0])
            groups.append(
                EventGroup(
                    type=str(group_row["type"]),
                    topic=str(group_row["topic"]),
                    severity=str(group_row["severity"]),
                    source=str(group_row["source"]),
                    rows=int(group_row["n"]),
                    occurrences=int(group_row["occ"] or group_row["n"]),
                    first_ts=int(group_row["first_ts"]),
                    last_ts=int(group_row["last_ts"]),
                    last_id=last.id,
                    last_message=last.message,
                    last_unit=last.unit,
                    last_fields_json=last.fields_json,
                )
            )
        return groups

    async def get_event(self, event_id: int) -> EventRow | None:
        rows = await self._db.select(
            f"SELECT {_EVENT_COLS} FROM events WHERE id = ?", (int(event_id),)
        )
        return _event(rows[0]) if rows else None

    async def search_events(
        self, match: str, start_ms: int, end_ms: int, limit: int
    ) -> list[EventRow]:
        """Full-text search. ``match`` must already be a sanitized FTS5 expression."""
        cols = ", ".join(f"e.{column.strip()}" for column in _EVENT_COLS.split(","))
        rows = await self._db.select(
            f"SELECT {cols} FROM events_fts JOIN events e ON e.id = events_fts.rowid "
            "WHERE events_fts MATCH ? AND e.ts >= ? AND e.ts <= ? "
            "ORDER BY e.ts DESC LIMIT ?",
            (match, start_ms, end_ms, int(limit)),
        )
        return [_event(row) for row in rows]


def parse_process_list(raw: str | None) -> list[dict[str, Any]]:
    if not raw:
        return []
    try:
        processes = json.loads(raw)
    except json.JSONDecodeError:
        return []
    return (
        [process for process in processes if isinstance(process, dict)]
        if isinstance(processes, list)
        else []
    )
