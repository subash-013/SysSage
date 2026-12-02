from __future__ import annotations

import json
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from app.db.events_repo import EventsRepo
from app.llm.schemas import ToolCall
from app.services.tools import ToolArgError, ToolResult, ToolRunner, sanitize_fts_query
from tests.conftest import fixed_clock

START = "2026-10-30T21:00:00Z"
END = "2026-10-30T22:00:00Z"


@pytest.fixture
def runner(events_repo: EventsRepo) -> ToolRunner:
    return ToolRunner(events_repo, ZoneInfo("Asia/Kolkata"), 14, fixed_clock)


async def call(runner: ToolRunner, name: str, **args: Any) -> tuple[ToolResult, dict[str, Any]]:
    result = await runner.run(ToolCall(name=name, arguments=args))
    return result, json.loads(result.content)


def test_specs_cover_all_tools() -> None:
    names = {spec["function"]["name"] for spec in ToolRunner.specs()}
    assert names == {
        "get_events",
        "get_metrics",
        "get_context_snapshot",
        "search_logs",
        "get_top_processes",
        "get_diagnostics",
    }
    for spec in ToolRunner.specs():
        assert spec["type"] == "function"
        assert spec["function"]["parameters"]["type"] == "object"


async def test_unknown_tool(runner: ToolRunner) -> None:
    result, payload = await call(runner, "drop_tables")
    assert result.is_error and "unknown tool" in payload["error"]


async def test_get_events_filters(runner: ToolRunner) -> None:
    result, payload = await call(runner, "get_events", start=START, end=END, topic="memory")
    assert [event["id"] for event in payload["events"]] == [4412]
    assert result.event_ids == [4412]
    _, payload = await call(runner, "get_events", start=START, end=END, severity_min="error")
    assert {event["id"] for event in payload["events"]} == {4412, 4415, 4416}
    _, payload = await call(runner, "get_events", start=START, end=END, unit="nginx.service")
    assert [event["id"] for event in payload["events"]] == [4418]
    _, payload = await call(runner, "get_events", start=START, end=END)
    stamps = [event["ts"] for event in payload["events"]]
    assert stamps == sorted(stamps)
    assert {"id", "ts", "topic", "severity", "type", "message", "count"} <= set(
        payload["events"][0]
    )


async def test_get_events_limit_is_clamped(runner: ToolRunner) -> None:
    _, payload = await call(runner, "get_events", start=START, end=END, limit=2)
    assert payload["count"] == 2
    _, payload = await call(runner, "get_events", start=START, end=END, limit="1")
    assert payload["count"] == 1
    _, payload = await call(runner, "get_events", start=START, end=END, limit=10_000)
    assert payload["count"] <= 50
    _, payload = await call(runner, "get_events", start=START, end=END, limit=-5)
    assert payload["count"] == 1


@pytest.mark.parametrize(
    "args",
    [
        {"start": "garbage", "end": END},
        {"start": START},
        {"start": END, "end": START},
        {"start": START, "end": END, "topic": "nope"},
        {"start": START, "end": END, "severity_min": "fatal"},
        {"start": START, "end": END, "unit": 5},
        {"start": START, "end": END, "limit": "many"},
        {"start": START, "end": END, "topic": "cpu'; DROP TABLE events;--"},
    ],
)
async def test_get_events_rejects_bad_arguments(runner: ToolRunner, args: dict[str, Any]) -> None:
    result, payload = await call(runner, "get_events", **args)
    assert result.is_error and "error" in payload


async def test_time_is_clamped_to_retention_and_now(runner: ToolRunner) -> None:
    _, payload = await call(
        runner, "get_events", start="2000-01-01T00:00:00Z", end="2999-01-01T00:00:00Z"
    )
    assert payload["count"] > 0
    result, payload = await call(
        runner, "get_events", start="2000-01-01T00:00:00Z", end="2001-01-01T00:00:00Z"
    )
    assert result.is_error  # entirely older than retention


async def test_naive_timestamps_use_local_timezone(runner: ToolRunner) -> None:
    _, payload = await call(
        runner, "get_events", start="2026-10-31T02:30:00", end="2026-10-31T03:30:00", topic="memory"
    )
    assert [event["id"] for event in payload["events"]] == [4412]


async def test_get_metrics_series_and_summary(runner: ToolRunner) -> None:
    result, payload = await call(
        runner, "get_metrics", start=START, end=END, metrics=["cpu_pct_max", "mem_avail_mb_min"]
    )
    assert not result.is_error
    assert payload["resolution_minutes"] == 1
    assert len(payload["points"]) == 60
    assert payload["summary"]["cpu_pct_max"]["max"] == 97.0
    assert payload["summary"]["mem_avail_mb_min"]["min"] == 390.0


async def test_get_metrics_downsamples(runner: ToolRunner) -> None:
    _, payload = await call(
        runner,
        "get_metrics",
        start=START,
        end=END,
        metrics=["cpu_pct_max", "net_errdrop_total"],
        resolution="15m",
    )
    assert payload["resolution_minutes"] == 15
    assert len(payload["points"]) == 4
    assert max(point["cpu_pct_max"] for point in payload["points"]) == 97.0
    assert sum(point["net_errdrop_total"] for point in payload["points"]) == 7


async def test_get_metrics_point_cap(runner: ToolRunner) -> None:
    _, payload = await call(
        runner, "get_metrics", start="2026-10-25T00:00:00Z", end=END, metrics=["cpu_pct_avg"]
    )
    assert payload["resolution_minutes"] == 15
    assert len(payload["points"]) <= 120


async def test_get_metrics_empty_range(runner: ToolRunner) -> None:
    _, payload = await call(
        runner,
        "get_metrics",
        start="2026-10-20T00:00:00Z",
        end="2026-10-20T01:00:00Z",
        metrics=["cpu_pct_avg"],
    )
    assert payload["points"] == [] and "no metrics" in payload["note"]


@pytest.mark.parametrize(
    "args",
    [
        {"metrics": []},
        {"metrics": ["cpu_pct_avg; DROP TABLE events"]},
        {"metrics": ["top_cpu_json"]},
        {"metrics": "bogus"},
        {"metrics": ["cpu_pct_avg"], "resolution": "2m"},
        {},
    ],
)
async def test_get_metrics_validation(runner: ToolRunner, args: dict[str, Any]) -> None:
    result, _ = await call(runner, "get_metrics", start=START, end=END, **args)
    assert result.is_error


async def test_get_metrics_accepts_single_string_metric(runner: ToolRunner) -> None:
    result, payload = await call(runner, "get_metrics", start=START, end=END, metrics="cpu_pct_avg")
    assert not result.is_error and payload["points"]


async def test_get_context_snapshot(runner: ToolRunner) -> None:
    result, payload = await call(runner, "get_context_snapshot", event_id=4412)
    assert payload["event"]["id"] == 4412
    assert "java" in payload["context"]
    assert result.event_ids == [4412]
    _, payload = await call(runner, "get_context_snapshot", event_id="E4411")
    assert payload["event"]["id"] == 4411


@pytest.mark.parametrize("event_id", [4415, 999999, "abc", None, "1; DROP"])
async def test_get_context_snapshot_errors(runner: ToolRunner, event_id: Any) -> None:
    result, _ = await call(runner, "get_context_snapshot", event_id=event_id)
    assert result.is_error


async def test_search_logs(runner: ToolRunner) -> None:
    _, payload = await call(runner, "search_logs", query="OOM-killed")
    assert [event["id"] for event in payload["events"]] == [4412]
    _, payload = await call(runner, "search_logs", query="failed password", start=START, end=END)
    assert [event["id"] for event in payload["events"]] == [4410]
    _, payload = await call(runner, "search_logs", query='"link is down"')
    assert [event["id"] for event in payload["events"]] == [4417]
    _, payload = await call(runner, "search_logs", query="sshd")  # process_name column
    assert [event["id"] for event in payload["events"]] == [4410]


@pytest.mark.parametrize(
    "query",
    [
        'nginx" OR "1"="1',
        "message:oom*",
        "NEAR(java oom)",
        "a AND NOT b",
        "*",
        "(((",
        '"unterminated',
        "java -- ; DROP TABLE events; --",
        "^java",
        "\x00 null",
    ],
)
async def test_search_logs_injection_attempts_never_error(runner: ToolRunner, query: str) -> None:
    result, payload = await call(runner, "search_logs", query=query)
    if result.is_error:
        assert "query must contain" in payload["error"]
    else:
        assert "events" in payload
    # the events table is intact
    _, after = await call(runner, "get_events", start=START, end=END)
    assert after["count"] > 0


async def test_search_logs_operators_are_neutralised(runner: ToolRunner) -> None:
    # Unquoted this would be "worker OR zzzz"; as quoted terms every word must match.
    _, payload = await call(runner, "search_logs", query="worker OR zzzz")
    assert payload["count"] == 0
    _, payload = await call(runner, "search_logs", query="worker AND restarted")
    assert [event["id"] for event in payload["events"]] == [4418]


@pytest.mark.parametrize("query", ["", "   ", "!!! ???", None, 5])
async def test_search_logs_rejects_empty_queries(runner: ToolRunner, query: Any) -> None:
    result, _ = await call(runner, "search_logs", query=query)
    assert result.is_error


async def test_search_logs_limit(runner: ToolRunner) -> None:
    _, payload = await call(runner, "search_logs", query="error", limit=1)
    assert payload["count"] <= 1


async def test_get_top_processes(runner: ToolRunner) -> None:
    _, payload = await call(runner, "get_top_processes", ts="2026-10-30T21:28:30Z")
    assert payload["top_cpu"][0]["name"] == "java"
    assert payload["top_mem"][0]["pid"] == 4211
    result, _ = await call(runner, "get_top_processes", ts="2026-10-20T00:00:00Z")
    assert result.is_error
    result, _ = await call(runner, "get_top_processes")
    assert result.is_error


def test_sanitize_fts_query() -> None:
    assert sanitize_fts_query("out of memory") == '"out" "of" "memory"'
    assert sanitize_fts_query('"out of memory" java') == '"out of memory" "java"'
    assert sanitize_fts_query("a:b*c") == '"a" "b" "c"'
    assert len(sanitize_fts_query(" ".join(["w"] * 50)).split()) == 8
    with pytest.raises(ToolArgError):
        sanitize_fts_query("()*:")


async def test_oversized_results_are_truncated(events_repo: EventsRepo, runner: ToolRunner) -> None:
    payload: dict[str, Any] = {"events": [{"message": "x" * 500} for _ in range(100)]}
    text = ToolRunner._fit(payload, "events")
    assert len(text) <= 6000
    assert json.loads(text)["truncated"] is True
