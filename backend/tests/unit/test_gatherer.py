from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

from app.db.events_repo import EventsRepo
from app.db.sqlite import EventsDb
from app.domain.constants import METRIC_DEFS, REAL_TOPICS, Topic
from app.domain.models import TimeWindow
from app.services.gatherer import Gatherer, compute_metric_stat, percentile

START = datetime(2026, 10, 30, 21, 0, tzinfo=UTC)


def window(start: datetime = START, minutes: int = 60) -> TimeWindow:
    return TimeWindow(start, start + timedelta(minutes=minutes))


async def test_cpu_memory_bundle(events_repo: EventsRepo) -> None:
    bundle = await Gatherer(events_repo).gather(window(), [Topic.CPU, Topic.MEMORY])
    assert bundle.db_available
    assert (bundle.minutes_recorded, bundle.minutes_expected) == (60, 60)

    stats = {stat.key: stat for stat in bundle.metrics_summary}
    assert set(stats) == {
        "cpu_pct",
        "load1",
        "psi_cpu_some",
        "mem_used_pct",
        "mem_avail_mb",
        "swap_used_mb",
        "psi_mem_some",
        "psi_mem_full",
    }
    cpu = stats["cpu_pct"]
    assert cpu.peak == 97.0
    assert cpu.peak_ts == 1793394000 + 28 * 60
    assert [peak for _, peak in cpu.top_peaks] == [97.0, 95.0, 94.0]
    assert cpu.p95 is not None and cpu.p95 <= 97.0
    assert cpu.avg is not None and 30 <= cpu.avg <= 40
    avail = stats["mem_avail_mb"]
    assert avail.peak == 390.0 and avail.lower_is_worse and avail.p95 is None

    assert [event.id for event in bundle.events] == [4412, 4411]  # critical first, info excluded
    assert bundle.events_total == 2
    assert not bundle.events_truncated
    assert [snapshot.id for snapshot in bundle.snapshots] == [4412, 4411]
    assert bundle.top_processes is not None
    assert bundle.top_processes.top_cpu[0]["name"] == "java"
    assert bundle.top_processes.minute_ts == 1793394000 + 28 * 60


async def test_all_topics_events_and_failed_services(events_repo: EventsRepo) -> None:
    bundle = await Gatherer(events_repo).gather(window(), list(REAL_TOPICS))
    ids = {event.id for event in bundle.events}
    assert ids == {4410, 4411, 4412, 4415, 4416, 4417, 4418}
    assert bundle.events[0].severity == "critical"
    assert [event.id for event in bundle.failed_services] == [4415]
    assert 4401 not in ids and 4402 not in ids and 4400 not in ids


async def test_services_only_has_events_but_no_metrics(events_repo: EventsRepo) -> None:
    bundle = await Gatherer(events_repo).gather(window(), [Topic.SERVICES])
    assert bundle.metrics_summary == []
    assert bundle.top_processes is None
    assert {event.id for event in bundle.events} == {4415, 4418}
    assert bundle.minutes_recorded == 60


async def test_event_limit_flags_truncation(events_repo: EventsRepo) -> None:
    import app.services.gatherer as g

    original = g.MAX_EVENTS
    g.MAX_EVENTS = 3
    try:
        bundle = await Gatherer(events_repo).gather(window(), list(REAL_TOPICS))
    finally:
        g.MAX_EVENTS = original
    assert len(bundle.events) == 3
    assert bundle.events_total == 7
    assert bundle.events_truncated


async def test_event_group_latest_is_by_timestamp_not_highest_id(
    events_db_path: Path, events_repo: EventsRepo
) -> None:
    with sqlite3.connect(events_db_path) as db:
        db.executemany(
            "INSERT INTO events(id,ts,topic,severity,source,type,unit,message,fields_json) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            [
                (
                    6000,
                    1793394001000,
                    "services",
                    "warning",
                    "systemd",
                    "service_state_changed",
                    "new.service",
                    "new",
                    '{"current":{"active":"failed"},"previous":{}}',
                ),
                (
                    6001,
                    1793394000000,
                    "services",
                    "warning",
                    "systemd",
                    "service_state_changed",
                    "old.service",
                    "old",
                    None,
                ),
            ],
        )
    groups = await events_repo.event_groups(
        window().start_ms, window().end_ms, topics=["services"], severities=["warning"]
    )
    group = next(group for group in groups if group.type == "service_state_changed")
    assert (group.last_id, group.last_unit, group.last_message) == (6000, "new.service", "new")
    assert group.last_fields_json and '"failed"' in group.last_fields_json


async def test_window_without_metrics_reports_zero_coverage(events_repo: EventsRepo) -> None:
    bundle = await Gatherer(events_repo).gather(
        window(START - timedelta(days=3)), [Topic.CPU, Topic.NETWORK]
    )
    assert bundle.db_available
    assert bundle.minutes_recorded == 0
    assert bundle.metrics_summary == []
    assert bundle.events == []


async def test_partial_coverage(events_repo: EventsRepo) -> None:
    bundle = await Gatherer(events_repo).gather(
        window(START + timedelta(minutes=30), 60), [Topic.CPU]
    )
    assert bundle.minutes_expected == 60
    assert bundle.minutes_recorded == 30


async def test_missing_events_db_is_reported_not_raised(tmp_path: Path) -> None:
    repo = EventsRepo(EventsDb(str(tmp_path / "nope.db")))
    bundle = await Gatherer(repo).gather(window(), [Topic.CPU])
    assert bundle.db_available is False
    assert not (tmp_path / "nope.db").exists()


async def test_empty_events_db_is_reported(tmp_path: Path) -> None:
    import sqlite3

    path = tmp_path / "empty.db"
    sqlite3.connect(path).close()
    bundle = await Gatherer(EventsRepo(EventsDb(str(path)))).gather(window(), [Topic.CPU])
    assert bundle.db_available is False


def test_percentile_nearest_rank() -> None:
    values = [float(i) for i in range(1, 101)]
    assert percentile(values, 95) == 95.0
    assert percentile([5.0], 95) == 5.0


def test_compute_metric_stat_handles_nulls() -> None:
    cpu = next(metric for metric in METRIC_DEFS if metric.key == "cpu_pct")
    assert (
        compute_metric_stat(cpu, [{"ts_minute": 60, "cpu_pct_max": None, "cpu_pct_avg": None}])
        is None
    )
    stat = compute_metric_stat(cpu, [{"ts_minute": 60, "cpu_pct_max": 10.0, "cpu_pct_avg": None}])
    assert stat is not None and stat.avg is None and stat.peak == 10.0


def test_compute_buckets_groups_by_local_day() -> None:
    from zoneinfo import ZoneInfo

    from app.services.gatherer import bucket_definitions, compute_buckets

    ist = ZoneInfo("Asia/Kolkata")
    midnight = int(datetime(2026, 11, 5, 0, 0, tzinfo=ist).timestamp())
    rows = [
        {"ts_minute": midnight + 60, "cpu_pct_max": 10.0, "cpu_pct_avg": 2.0},
        {"ts_minute": midnight + 120, "cpu_pct_max": 40.0, "cpu_pct_avg": 4.0},
        {"ts_minute": midnight + 86400 + 60, "cpu_pct_max": 7.0, "cpu_pct_avg": 6.0},
    ]
    defs = bucket_definitions([metric for metric in METRIC_DEFS if metric.key == "cpu_pct"])
    days = compute_buckets(defs, rows, ist, "day")
    assert [(bucket.start_ts, bucket.minutes) for bucket in days] == [
        (midnight, 2),
        (midnight + 86400, 1),
    ]
    first = days[0].cells["cpu_pct"]
    assert (first.peak, first.peak_ts, first.avg) == (40.0, midnight + 120, 3.0)
    assert len(compute_buckets(defs, rows, ist, "hour")) == 2


def test_bucket_definitions_use_one_metric_per_topic_for_many_topics() -> None:
    from app.services.gatherer import bucket_definitions

    chosen = bucket_definitions(
        [metric for metric in METRIC_DEFS if metric.topic in set(REAL_TOPICS)]
    )
    assert [metric.key for metric in chosen] == ["cpu_pct", "mem_used_pct", "disk_read", "net_rx"]


async def test_history_comes_from_the_database(events_repo: EventsRepo) -> None:
    bundle = await Gatherer(events_repo).gather(window(), [Topic.CPU])
    assert bundle.history is not None
    assert bundle.history.first_minute_ts <= bundle.history.last_minute_ts
    assert bundle.history.minutes_recorded >= 60


async def test_buckets_only_when_granularity_requested(events_repo: EventsRepo) -> None:
    plain = await Gatherer(events_repo).gather(window(), [Topic.CPU])
    assert plain.buckets == []
    hourly = await Gatherer(events_repo).gather(window(), [Topic.CPU], "hour")
    assert hourly.bucket_unit == "hour" and hourly.buckets
