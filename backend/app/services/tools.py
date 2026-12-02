"""LLM function-calling tools: read-only, validated, row-limited, time-clamped (SPEC 10.6).

The model never supplies SQL; every argument is validated and bound as a parameter.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from app.db.events_repo import EventsRepo, parse_process_list
from app.domain.constants import METRIC_COLUMNS, REAL_TOPICS, SEVERITIES
from app.domain.diagnostics import DIAGNOSTIC_METRICS, DIAGNOSTIC_TOPICS
from app.domain.models import TimeWindow, dt_to_ms, ms_to_dt
from app.errors import DbUnavailableError
from app.llm.schemas import ToolCall, ToolSpec
from app.services.bundle_renderer import summarize_context
from app.services.live_diagnostics import COMMAND_TOOL_SPEC, LIVE_TOOL_SPEC, parse_live_result
from app.services.system_probes import PROBE_NAMES, ProbeResult, SystemProbes

MAX_RESULT_CHARS = 6000
MAX_SERIES_POINTS = 120
_RESOLUTION_MINUTES = {"1m": 1, "5m": 5, "15m": 15}
_WORD_RE = re.compile(r"\w+", re.UNICODE)
_PHRASE_OR_WORD_RE = re.compile(r'"([^"]*)"|(\w+)', re.UNICODE)
MAX_FTS_TERMS = 8
logger = logging.getLogger(__name__)


class ToolArgError(ValueError):
    """Invalid tool arguments; reported back to the model as an error result."""


@dataclass
class ToolResult:
    content: str
    event_ids: list[int] = field(default_factory=list)
    is_error: bool = False
    notices: list[str] = field(default_factory=list)


def sanitize_fts_query(query: str) -> str:
    """Turn free text into a safe FTS5 expression of quoted word/phrase terms (implicit AND).

    Every term is double-quoted and stripped to word characters, so FTS5 operators
    (AND/OR/NOT/NEAR, ``*``, ``^``, ``:`` column filters, parentheses) lose their meaning.
    """
    terms: list[str] = []
    for phrase, word in _PHRASE_OR_WORD_RE.findall(query):
        words = _WORD_RE.findall(phrase or word)
        if words:
            terms.append('"' + " ".join(words) + '"')
        if len(terms) >= MAX_FTS_TERMS:
            break
    if not terms:
        raise ToolArgError("query must contain at least one word")
    return " ".join(terms)


def _compact_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _compact_json_text(text: str) -> str | None:
    """Minified JSON, or ``None`` when the text is not valid JSON (it is then squeezed as text)."""
    try:
        return _compact_json(json.loads(text))
    except ValueError:
        return None


def _squeeze_output(text: str) -> str:
    """Drop whitespace that only pads columns or indents JSON, so more evidence fits."""
    stripped = text.strip()
    if stripped.startswith(("{", "[")):
        compacted = _compact_json_text(stripped)
        if compacted is not None:
            return compacted
    return "\n".join(re.sub(r"[ \t]{2,}", " ", line).rstrip() for line in text.splitlines())


def _spec(name: str, description: str, properties: dict[str, Any], required: list[str]) -> ToolSpec:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {"type": "object", "properties": properties, "required": required},
        },
    }


_TIME = {"type": "string", "description": "ISO8601 timestamp, e.g. 2026-10-30T02:30:00+05:30"}

TOOL_SPECS: list[ToolSpec] = [
    _spec(
        "get_diagnostics",
        "Read extended recorded diagnostic history: CPU modes, VM/swap, device latency/IOPS, "
        "filesystem bytes/inodes, interfaces/TCP, selected process IO/FDs, cgroups, thermals, "
        "GPU history and service state/restarts. A metric sorts numeric observations worst-first "
        "over the entire requested window, not merely recent rows. Includes coverage limits.",
        {
            "start": _TIME,
            "end": _TIME,
            "category": {"type": "string", "enum": list(DIAGNOSTIC_TOPICS)},
            "entity": {"type": "string", "description": "exact entity; process PID:start_ticks"},
            "metric": {"type": "string", "enum": list(DIAGNOSTIC_METRICS)},
            "group_by": {
                "type": "string",
                "enum": ["day", "hour"],
                "description": "Optional full-window buckets; requires metric and no entity filter",
            },
            "limit": {"type": "integer", "minimum": 1, "maximum": 50},
        },
        ["start", "end", "category"],
    ),
    _spec(
        "get_events",
        "List recorded events in a time range, most severe first.",
        {
            "start": _TIME,
            "end": _TIME,
            "topic": {"type": "string", "enum": [topic.value for topic in REAL_TOPICS]},
            "severity_min": {"type": "string", "enum": list(SEVERITIES)},
            "unit": {"type": "string", "description": "systemd unit, e.g. nginx.service"},
            "limit": {"type": "integer", "description": "max rows, at most 50"},
        },
        ["start", "end"],
    ),
    _spec(
        "get_metrics",
        "Get a downsampled per-minute metric series plus summary statistics.",
        {
            "start": _TIME,
            "end": _TIME,
            "metrics": {
                "type": "array",
                "items": {"type": "string", "enum": sorted(METRIC_COLUMNS)},
            },
            "resolution": {"type": "string", "enum": list(_RESOLUTION_MINUTES)},
        },
        ["start", "end", "metrics"],
    ),
    _spec(
        "get_context_snapshot",
        "Get the full context snapshot (top processes, pressure, logs) of an event by its ID.",
        {"event_id": {"type": "integer", "description": "numeric ID without the E prefix"}},
        ["event_id"],
    ),
    _spec(
        "search_logs",
        "Full-text search over recorded event messages, units and process names.",
        {
            "query": {"type": "string", "description": "plain words or a quoted phrase"},
            "start": _TIME,
            "end": _TIME,
            "limit": {"type": "integer", "description": "max rows, at most 30"},
        },
        ["query"],
    ),
    _spec(
        "get_top_processes",
        "Get the top CPU and memory processes recorded for one minute.",
        {"ts": _TIME},
        ["ts"],
    ),
]


def _as_int(value: Any, name: str, default: int, low: int, high: int) -> int:
    if value is None or value == "":
        return default
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise ToolArgError(f"{name} must be an integer") from exc
    return max(low, min(high, number))


class ToolRunner:
    def __init__(
        self,
        repo: EventsRepo,
        tz: ZoneInfo,
        retention_days: int,
        clock: Callable[[], datetime] | None = None,
        probes: SystemProbes | None = None,
    ) -> None:
        self._repo = repo
        self._tz = tz
        self._retention = timedelta(days=retention_days)
        self._clock: Callable[[], datetime] = clock or (lambda: datetime.now(UTC))
        self._probes = probes or SystemProbes()
        self._handlers: dict[str, Callable[[dict[str, Any]], Awaitable[ToolResult]]] = {
            "get_diagnostics": self._get_diagnostics,
            "get_events": self._get_events,
            "get_metrics": self._get_metrics,
            "get_context_snapshot": self._get_context_snapshot,
            "search_logs": self._search_logs,
            "get_top_processes": self._get_top_processes,
        }

    @staticmethod
    def specs(*, live: bool = False) -> list[ToolSpec]:
        return [LIVE_TOOL_SPEC, COMMAND_TOOL_SPEC] if live else TOOL_SPECS

    async def run(self, call: ToolCall, *, live: bool = False) -> ToolResult:
        if live:
            if call.name not in {"get_live_system", "run_readonly_command"}:
                return self._error("Only approved live retrieval tools are available here.")
            try:
                if call.name == "run_readonly_command":
                    if call.arguments.keys() != {"argv"}:
                        raise ToolArgError("only argv is accepted for generated commands")
                    result = await self._probes.run_command(call.arguments["argv"])
                    return self._live_payload("generated_command", result)
                return await self._get_live_system(call.arguments)
            except (ValueError, KeyError) as exc:
                logger.warning(
                    "diagnostic request rejected", extra={"tool": call.name, "error": str(exc)}
                )
                return self._error(f"invalid diagnostic arguments: {exc}")
        handler = self._handlers.get(call.name)
        if handler is None:
            return self._error(f"unknown tool '{call.name}'")
        try:
            return await handler(call.arguments)
        except ToolArgError as exc:
            return self._error(str(exc))
        except DbUnavailableError as exc:
            return self._error(f"data unavailable: {exc.message}")

    async def _get_live_system(self, args: dict[str, Any]) -> ToolResult:
        probe = args.get("probe")
        if not isinstance(probe, str) or probe not in PROBE_NAMES:
            raise ToolArgError("probe must name an approved read-only diagnostic")
        arguments = {key: value for key, value in args.items() if key != "probe"}
        limit: int | None = None
        if probe == "processes" and "lines" in arguments:
            # A row limit for the CPU-sorted list; it never reaches the command line.
            limit = arguments.pop("lines")
            if type(limit) is not int or not 1 <= limit <= 100:
                raise ToolArgError("lines must be an integer between 1 and 100")
        result = await self._probes.run(probe, **arguments)
        return self._live_payload(probe, result, row_limit=limit)

    def _live_payload(
        self, probe: str, result: ProbeResult, row_limit: int | None = None
    ) -> ToolResult:
        payload = parse_live_result(probe, result)
        if row_limit is not None and isinstance(payload.get("data"), list):
            payload["data"] = payload["data"][:row_limit]
            payload["row_limit"] = f"first {row_limit} rows, sorted by CPU, highest first"
        payload["observed_at"] = self._clock().isoformat()
        if "error" in payload:
            error = str(payload["error"])
            limit = 2000
            while True:
                payload["error"] = error[:limit]
                if limit < len(error):
                    payload["error"] += " (error output truncated)"
                text = json.dumps(payload, ensure_ascii=False)
                if len(text) <= MAX_RESULT_CHARS:
                    return ToolResult(text, is_error=True)
                limit //= 2
        text = _compact_json(payload)
        notices: list[str] = []
        if probe == "temperature" and len(text) > MAX_RESULT_CHARS:
            rows = payload["data"]
            total = len(rows)
            payload["total_sensors"] = total
            payload["truncated"] = True
            while rows and len(_compact_json(payload)) > MAX_RESULT_CHARS:
                rows.pop()
                payload["omitted_sensors"] = total - len(rows)
                payload["returned_records"] = len(rows)
            if not rows:
                return self._error("temperature sensor output exceeded the analysis limit")
            notices.append(
                f"Temperature output omitted {total - len(rows)} sensor readings before analysis."
            )
            return ToolResult(_compact_json(payload), notices=notices)
        if len(text) > MAX_RESULT_CHARS:
            raw = (
                _compact_json(payload["data"])
                if probe == "login_sessions" or result.command in {"w", "w --ip-addr"}
                else result.output
            )
            raw = _squeeze_output(raw)
            payload["data"] = raw
            payload["format"] = "text"
            cut = raw
            while len(_compact_json(payload | {"data": cut, "truncated": True})) > MAX_RESULT_CHARS:
                cut = cut[: int(len(cut) * 0.95)]
            if len(cut) < len(raw):
                payload["data"] = cut
                payload["truncated"] = True
                payload["notice"] = "Only a prefix is included; omitted rows cannot be analyzed."
                payload["format"] = "text_prefix"
                notices.append(
                    f"{probe}: diagnostic output was truncated before analysis; "
                    "this answer cannot be treated as a complete listing."
                )
        return ToolResult(_compact_json(payload), notices=notices)

    async def _get_diagnostics(self, args: dict[str, Any]) -> ToolResult:
        start, end = self._clamped_range(args)
        if args.keys() - {"start", "end", "category", "entity", "metric", "limit", "group_by"}:
            raise ToolArgError("unknown diagnostic history argument")
        category = args.get("category")
        if not isinstance(category, str) or category not in DIAGNOSTIC_TOPICS:
            raise ToolArgError("unknown diagnostic category")
        entity, metric = args.get("entity"), args.get("metric")
        if entity is not None and (not isinstance(entity, str) or len(entity) > 512):
            raise ToolArgError("entity must be a string of at most 512 characters")
        if metric is not None and (
            not isinstance(metric, str)
            or metric not in DIAGNOSTIC_METRICS
            or DIAGNOSTIC_METRICS[metric][0] != category
        ):
            raise ToolArgError("metric must belong to the selected category")
        if not await self._repo.has_diagnostics():
            return self._error(
                "Extended diagnostic history unavailable; updated daemon not started."
            )
        limit = args.get("limit", 20)
        if type(limit) is not int or not 1 <= limit <= 50:
            raise ToolArgError("limit must be an integer from 1 to 50")
        group_by = args.get("group_by")
        if group_by is not None:
            if group_by not in ("day", "hour") or metric is None or entity is not None:
                raise ToolArgError("group_by requires a metric, day/hour and no entity filter")
            try:
                rows = await self._repo.diagnostic_buckets(
                    TimeWindow(ms_to_dt(start), ms_to_dt(end)),
                    metric,
                    group_by,
                    self._tz,
                )
            except ValueError as exc:
                raise ToolArgError(str(exc)) from exc
        else:
            rows = await self._repo.diagnostic_rows(
                start,
                end,
                category,
                entity=entity,
                metric=metric,
                limit=limit + 1,
            )
        coverage = await self._repo.diagnostic_coverage(start, end, [category])
        payload = {
            "scope": "recorded",
            "start_ms": start,
            "end_ms": end,
            "coverage": coverage,
            "rows": rows[:limit],
            "truncated": len(rows) > limit,
            "notice": (
                "Snapshots/rates are sampled, not exhaustive. Unavailable, partial and warming_up "
                "are not healthy zeros. Process history is selected top processes only. "
                "Counters are cumulative; rates apply to interval_ms. NRestarts counts automatic "
                "restarts and may reset. GPU history begins only after collector installation."
            ),
        }
        return ToolResult(self._fit(payload, "rows"))

    # ------------------------------------------------------------------ helpers

    @staticmethod
    def _error(message: str) -> ToolResult:
        return ToolResult(json.dumps({"error": message}), is_error=True)

    def _parse_time(self, value: Any, name: str) -> datetime:
        if not isinstance(value, str) or not value.strip():
            raise ToolArgError(f"{name} must be an ISO8601 timestamp")
        try:
            moment = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError as exc:
            raise ToolArgError(f"{name} is not a valid ISO8601 timestamp") from exc
        return (moment.replace(tzinfo=self._tz) if moment.tzinfo is None else moment).astimezone(
            UTC
        )

    def _clamped_range(self, args: dict[str, Any], required: bool = True) -> tuple[int, int]:
        """Parse start/end and clamp to ``[now - retention, now]``."""
        now = self._clock()
        floor = now - self._retention
        if not required and args.get("start") in (None, ""):
            start = floor
        else:
            start = self._parse_time(args.get("start"), "start")
        if not required and args.get("end") in (None, ""):
            end = now
        else:
            end = self._parse_time(args.get("end"), "end")
        start, end = max(start, floor), min(end, now)
        if start >= end:
            raise ToolArgError("the time range is empty or outside the retained history")
        return dt_to_ms(start), dt_to_ms(end)

    @staticmethod
    def _fit(payload: dict[str, Any], list_key: str) -> str:
        text = json.dumps(payload, default=str)
        entries: list[Any] = payload.get(list_key, [])
        while len(text) > MAX_RESULT_CHARS and entries:
            entries.pop()
            payload["truncated"] = True
            text = json.dumps(payload, default=str)
        return text[:MAX_RESULT_CHARS]

    # -------------------------------------------------------------------- tools

    async def _get_events(self, args: dict[str, Any]) -> ToolResult:
        start_ms, end_ms = self._clamped_range(args)
        topic = args.get("topic")
        if topic is not None and topic not in {known.value for known in REAL_TOPICS}:
            raise ToolArgError(f"topic must be one of {[known.value for known in REAL_TOPICS]}")
        severity_min = args.get("severity_min")
        if severity_min is not None and severity_min not in SEVERITIES:
            raise ToolArgError(f"severity_min must be one of {list(SEVERITIES)}")
        unit = args.get("unit")
        if unit is not None and not isinstance(unit, str):
            raise ToolArgError("unit must be a string")
        limit = _as_int(args.get("limit"), "limit", 20, 1, 50)
        severities = SEVERITIES[SEVERITIES.index(severity_min) :] if severity_min else None
        events = await self._repo.query_events(
            start_ms,
            end_ms,
            topics=[topic] if topic else None,
            severities=severities,
            unit=unit or None,
            limit=limit,
        )
        events.sort(key=lambda event: event.ts)
        payload = {"count": len(events), "events": [event.brief() for event in events]}
        return ToolResult(self._fit(payload, "events"), [event.id for event in events])

    async def _get_metrics(self, args: dict[str, Any]) -> ToolResult:
        start_ms, end_ms = self._clamped_range(args)
        raw = args.get("metrics")
        if isinstance(raw, str):
            raw = [raw]
        if not isinstance(raw, list) or not raw:
            raise ToolArgError("metrics must be a non-empty list of metric column names")
        bad = [metric for metric in raw if metric not in METRIC_COLUMNS]
        if bad:
            raise ToolArgError(f"unknown metrics {bad}; allowed: {sorted(METRIC_COLUMNS)}")
        columns = list(dict.fromkeys(raw))[:8]
        resolution = args.get("resolution") or "1m"
        if resolution not in _RESOLUTION_MINUTES:
            raise ToolArgError(f"resolution must be one of {list(_RESOLUTION_MINUTES)}")
        rows = await self._repo.metric_rows(start_ms // 1000 // 60 * 60, end_ms // 1000, columns)
        if not rows:
            return ToolResult(
                json.dumps({"points": [], "note": "no metrics recorded in this range"})
            )
        step = _RESOLUTION_MINUTES[resolution]
        span_minutes = (end_ms - start_ms) / 60000
        while span_minutes / step > MAX_SERIES_POINTS and step < 15:
            step = 5 if step < 5 else 15
        buckets: dict[int, list[dict[str, Any]]] = {}
        for row in rows:
            buckets.setdefault(int(row["ts_minute"]) // (step * 60) * (step * 60), []).append(row)
        points = [
            {"ts": datetime.fromtimestamp(ts, UTC).isoformat(), **self._aggregate(group, columns)}
            for ts, group in sorted(buckets.items())
        ][-MAX_SERIES_POINTS:]
        summary = {
            column: self._summary([row[column] for row in rows if row.get(column) is not None])
            for column in columns
        }
        payload = {"resolution_minutes": step, "summary": summary, "points": points}
        return ToolResult(self._fit(payload, "points"))

    @staticmethod
    def _aggregate(group: list[dict[str, Any]], columns: list[str]) -> dict[str, float | None]:
        out: dict[str, float | None] = {}
        for col in columns:
            readings = [float(row[col]) for row in group if row.get(col) is not None]
            if not readings:
                out[col] = None
            elif col.endswith("_min"):
                out[col] = round(min(readings), 2)
            elif col.endswith("_avg"):
                out[col] = round(sum(readings) / len(readings), 2)
            elif col.endswith("_total"):
                out[col] = round(sum(readings), 2)
            else:
                out[col] = round(max(readings), 2)
        return out

    @staticmethod
    def _summary(values: list[Any]) -> dict[str, float] | None:
        if not values:
            return None
        nums = [float(value) for value in values]
        return {
            "min": round(min(nums), 2),
            "avg": round(sum(nums) / len(nums), 2),
            "max": round(max(nums), 2),
        }

    async def _get_context_snapshot(self, args: dict[str, Any]) -> ToolResult:
        raw = str(args.get("event_id", "")).strip().lstrip("Ee")
        if not raw.isdigit():
            raise ToolArgError("event_id must be an integer")
        event = await self._repo.get_event(int(raw))
        if event is None:
            raise ToolArgError(f"no event with id {raw}")
        if not event.context_json:
            raise ToolArgError(f"event {raw} has no context snapshot")
        payload = {
            "event": event.brief(),
            "context": summarize_context(event.context_json, 3000),
        }
        return ToolResult(json.dumps(payload, default=str)[:MAX_RESULT_CHARS], [event.id])

    async def _search_logs(self, args: dict[str, Any]) -> ToolResult:
        query = args.get("query")
        if not isinstance(query, str):
            raise ToolArgError("query must be a string")
        match = sanitize_fts_query(query)
        start_ms, end_ms = self._clamped_range(args, required=False)
        limit = _as_int(args.get("limit"), "limit", 15, 1, 30)
        events = await self._repo.search_events(match, start_ms, end_ms, limit)
        payload = {"count": len(events), "events": [event.brief() for event in events]}
        return ToolResult(self._fit(payload, "events"), [event.id for event in events])

    async def _get_top_processes(self, args: dict[str, Any]) -> ToolResult:
        moment = self._parse_time(args.get("ts"), "ts")
        minute = int(moment.timestamp()) // 60 * 60
        pair = await self._repo.top_processes_at(minute)
        if pair is None:
            raise ToolArgError("no metrics recorded for that minute")
        payload = {
            "minute": ms_to_dt(minute * 1000).isoformat(),
            "top_cpu": parse_process_list(pair[0]),
            "top_mem": parse_process_list(pair[1]),
        }
        return ToolResult(json.dumps(payload)[:MAX_RESULT_CHARS])
