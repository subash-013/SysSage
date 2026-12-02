from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from app.db.events_repo import EventsRepo
from app.domain.constants import Topic
from app.domain.models import TimeWindow
from app.llm.schemas import ToolCall
from app.services.bundle_renderer import render_bundle
from app.services.direct_answers import report_answer, table_answer
from app.services.gatherer import Gatherer
from app.services.tools import ToolRunner
from tests.conftest import fixed_clock

START = "2026-10-30T21:00:00Z"
END = "2026-10-30T22:00:00Z"
START_MS = 1793394000000
END_MS = START_MS + 3600000


def create_diagnostics(path: Path) -> None:
    with sqlite3.connect(path) as db:
        db.executescript("""
            CREATE TABLE diagnostic_samples (
                ts INTEGER, category TEXT, topic TEXT, entity TEXT, status TEXT,
                interval_ms INTEGER, values_json TEXT,
                PRIMARY KEY(ts,category,entity)
            );
            CREATE INDEX idx_diagnostics_category_ts ON diagnostic_samples(category,ts);
        """)


def insert(
    path: Path,
    ts: int,
    category: str,
    topic: str,
    entity: str,
    values: dict[str, object],
    status: str = "ok",
) -> None:
    with sqlite3.connect(path) as db:
        db.execute(
            "INSERT INTO diagnostic_samples VALUES (?,?,?,?,?,?,?)",
            (
                ts,
                category,
                topic,
                entity,
                status,
                60000,
                json.dumps({"expected_interval_ms": 60000, **values}),
            ),
        )


@pytest.fixture
def diagnostic_db(events_db_path: Path) -> Path:
    create_diagnostics(events_db_path)
    insert(events_db_path, START_MS - 1, "disk_device", "disk", "sda", {"await_ms": 9000})
    insert(events_db_path, START_MS, "disk_device", "disk", "sda", {"await_ms": 80})
    insert(events_db_path, START_MS + 60000, "disk_device", "disk", "sdb", {"await_ms": 10})
    insert(events_db_path, START_MS + 120000, "disk_device", "disk", "sda", {"await_ms": 2})
    insert(events_db_path, END_MS, "disk_device", "disk", "sda", {"await_ms": 9999})
    insert(
        events_db_path,
        START_MS,
        "gpu",
        "kernel",
        "coverage",
        {"error": "NVML driver mismatch"},
        "unavailable",
    )
    insert(events_db_path, START_MS, "filesystem", "disk", "/", {"available_bytes": 2048})
    insert(events_db_path, START_MS + 60000, "filesystem", "disk", "/", {"available_bytes": 1024})
    return events_db_path


async def test_history_schema_one_is_an_explicit_unavailable_result(
    events_repo: EventsRepo,
) -> None:
    assert not await events_repo.has_diagnostics()
    tools = ToolRunner(events_repo, ZoneInfo("UTC"), 14, fixed_clock)
    result = await tools.run(
        ToolCall(
            "get_diagnostics",
            {"start": START, "end": END, "category": "gpu"},
        )
    )
    assert result.is_error
    assert "updated daemon" in result.content


async def test_full_window_peak_and_half_open_boundaries(
    diagnostic_db: Path,
    events_repo: EventsRepo,
) -> None:
    rows = await events_repo.diagnostic_rows(
        START_MS,
        END_MS,
        "disk_device",
        metric="disk_latency",
        limit=1,
    )
    assert rows[0]["metric_value"] == 80
    assert rows[0]["ts"] == START_MS and rows[0]["entity"] == "sda"
    latest = await events_repo.diagnostic_rows(START_MS, END_MS, "disk_device", limit=1)
    assert latest[0]["values"]["await_ms"] == 2
    smallest = await events_repo.diagnostic_rows(
        START_MS,
        END_MS,
        "filesystem",
        metric="free_bytes",
        limit=1,
    )
    assert smallest[0]["metric_value"] == 1024


async def test_entity_filters_and_metric_paths_are_validated(
    diagnostic_db: Path,
    events_repo: EventsRepo,
) -> None:
    rows = await events_repo.diagnostic_rows(
        START_MS,
        END_MS,
        "disk_device",
        entity="sdb",
        metric="disk_latency",
    )
    assert len(rows) == 1 and rows[0]["metric_value"] == 10
    assert not await events_repo.diagnostic_rows(
        START_MS,
        END_MS,
        "disk_device",
        entity="' OR 1=1 --",
    )
    with pytest.raises(ValueError):
        await events_repo.diagnostic_rows(START_MS, END_MS, "disk_device", metric="cpu_iowait")
    with pytest.raises(ValueError):
        await events_repo.diagnostic_rows(START_MS, END_MS, "malicious")


async def test_coverage_reports_unavailable_as_unavailable_not_zero(
    diagnostic_db: Path,
    events_repo: EventsRepo,
) -> None:
    rows = await events_repo.diagnostic_coverage(START_MS, END_MS, ["gpu", "disk_device"])
    gpu = next(row for row in rows if row["category"] == "gpu")
    assert gpu["unavailable"] == 1 and gpu["observations"] == 1
    disk = next(row for row in rows if row["category"] == "disk_device")
    assert disk["first_ts"] == START_MS and disk["last_ts"] == START_MS + 120000
    assert disk["expected_interval_ms"] == 60000


async def test_gathered_reports_include_peaks_time_entity_and_coverage(
    diagnostic_db: Path,
    events_repo: EventsRepo,
) -> None:
    window = TimeWindow(
        datetime.fromtimestamp(START_MS / 1000, UTC), datetime.fromtimestamp(END_MS / 1000, UTC)
    )
    bundle = await Gatherer(events_repo).gather(window, [Topic.DISK, Topic.KERNEL])
    peak = next(row for row in bundle.diagnostic_peaks if row["metric"] == "disk_latency")
    assert peak["value"] == 80 and peak["entity"] == "sda" and peak["ts"] == START_MS
    text = report_answer(bundle, ZoneInfo("UTC"))
    assert "80 ms" in text and "sda" in text and "NVML driver mismatch" in text
    assert "1/60 observations" in text and "1 unavailable" in text
    prompt = render_bundle(bundle, ZoneInfo("UTC"))
    assert "Disk mean request latency" in prompt
    assert "sampled, not exhaustive" in prompt
    assert "NVML driver mismatch" in prompt


async def test_tool_returns_bounded_results_and_truncation_notice(
    diagnostic_db: Path,
    events_repo: EventsRepo,
) -> None:
    tools = ToolRunner(events_repo, ZoneInfo("UTC"), 14, fixed_clock)
    result = await tools.run(
        ToolCall(
            "get_diagnostics",
            {
                "start": START,
                "end": END,
                "category": "disk_device",
                "metric": "disk_latency",
                "limit": 1,
            },
        )
    )
    payload = json.loads(result.content)
    assert not result.is_error
    assert payload["rows"][0]["metric_value"] == 80
    assert payload["truncated"] is True
    assert payload["scope"] == "recorded"


@pytest.mark.parametrize(
    "extra",
    [
        {"category": "unknown"},
        {"metric": "$.secret"},
        {"entity": 1},
        {"limit": True},
        {"limit": 0},
        {"limit": 51},
        {"command": "reboot"},
    ],
)
async def test_bad_history_arguments_never_query_dynamic_sql(
    extra: dict[str, object],
    events_repo: EventsRepo,
) -> None:
    tools = ToolRunner(events_repo, ZoneInfo("UTC"), 14, fixed_clock)
    result = await tools.run(
        ToolCall(
            "get_diagnostics",
            {
                "start": START,
                "end": END,
                "category": "disk_device",
                **extra,
            },
        )
    )
    assert result.is_error


async def test_history_tool_clamps_to_retention(
    diagnostic_db: Path,
    events_repo: EventsRepo,
) -> None:
    insert(
        diagnostic_db,
        int((fixed_clock() - timedelta(days=15)).timestamp() * 1000),
        "disk_device",
        "disk",
        "sda",
        {"await_ms": 123456},
    )
    tools = ToolRunner(events_repo, ZoneInfo("UTC"), 14, fixed_clock)
    result = await tools.run(
        ToolCall(
            "get_diagnostics",
            {
                "start": (fixed_clock() - timedelta(days=20)).isoformat(),
                "end": fixed_clock().isoformat(),
                "category": "disk_device",
                "metric": "disk_latency",
            },
        )
    )
    payload = json.loads(result.content)
    assert payload["start_ms"] == int((fixed_clock() - timedelta(days=14)).timestamp() * 1000)
    assert all(row["metric_value"] != 123456 for row in payload["rows"])


async def test_hourly_diagnostic_table_uses_local_buckets_and_preserves_empty_hours(
    diagnostic_db: Path,
    events_repo: EventsRepo,
) -> None:
    window = TimeWindow(
        datetime.fromtimestamp((START_MS - 1800000) / 1000, UTC),
        datetime.fromtimestamp((END_MS + 3600000) / 1000, UTC),
    )
    bundle = await Gatherer(events_repo, ZoneInfo("Asia/Kolkata")).gather(
        window,
        [Topic.DISK],
        "hour",
        "disk_latency",
    )
    assert len(bundle.diagnostic_buckets) == 3
    assert bundle.diagnostic_buckets[0]["label"] == "2026-10-31 02:00 IST"
    assert bundle.diagnostic_buckets[0]["value"] == 9000  # just before START, inside this window
    assert bundle.diagnostic_buckets[1]["value"] == 9999
    assert bundle.diagnostic_buckets[2]["value"] is None
    table = table_answer(bundle, ZoneInfo("Asia/Kolkata"))
    assert "Disk mean request latency" in table and "No recorded numeric evidence" in table
    assert "disk_read_kbps" not in table


async def test_daily_diagnostic_table_computes_extremes_not_recent_prefix(
    diagnostic_db: Path,
    events_repo: EventsRepo,
) -> None:
    window = TimeWindow(
        datetime.fromtimestamp(START_MS / 1000, UTC),
        datetime.fromtimestamp(END_MS / 1000, UTC),
    )
    rows = await events_repo.diagnostic_buckets(
        window,
        "disk_latency",
        "day",
        ZoneInfo("Asia/Kolkata"),
    )
    assert len(rows) == 1 and rows[0]["value"] == 80
    assert rows[0]["entity"] == "sda" and rows[0]["samples"] == 3
    tools = ToolRunner(events_repo, ZoneInfo("Asia/Kolkata"), 14, fixed_clock)
    result = await tools.run(
        ToolCall(
            "get_diagnostics",
            {
                "start": START,
                "end": END,
                "category": "disk_device",
                "metric": "disk_latency",
                "group_by": "day",
            },
        )
    )
    assert json.loads(result.content)["rows"][0]["value"] == 80


async def test_dst_hour_buckets_are_distinct_and_not_lost(
    diagnostic_db: Path,
    events_repo: EventsRepo,
) -> None:
    window = TimeWindow(
        datetime(2026, 11, 1, 4, tzinfo=UTC),
        datetime(2026, 11, 1, 8, tzinfo=UTC),
    )
    rows = await events_repo.diagnostic_buckets(
        window,
        "disk_latency",
        "hour",
        ZoneInfo("America/New_York"),
    )
    assert len(rows) == 4
    assert rows[1]["label"] == "2026-11-01 01:00 EDT"
    assert rows[2]["label"] == "2026-11-01 01:00 EST"
