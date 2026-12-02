from __future__ import annotations

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from app.db.events_repo import EventsRepo
from app.domain.constants import REAL_TOPICS, Topic
from app.domain.models import Bundle, EventRow, TimeWindow
from app.services.bundle_renderer import (
    DEFAULT_BUDGET,
    TRUNCATION_MARK,
    breakdown_table,
    fmt_num,
    render_bundle,
    summarize_context,
    window_label,
)
from app.services.gatherer import Gatherer

IST = ZoneInfo("Asia/Kolkata")
START = datetime(2026, 10, 30, 21, 0, tzinfo=UTC)


def assumed_window() -> TimeWindow:
    return TimeWindow(START, START + timedelta(hours=1), True, 'assumed from "around 3am"')


async def test_renders_spec_format(events_repo: EventsRepo) -> None:
    bundle = await Gatherer(events_repo).gather(
        assumed_window(), [Topic.CPU, Topic.MEMORY, Topic.DISK, Topic.SERVICES]
    )
    text = render_bundle(bundle, IST)
    assert text.startswith(
        'TIME WINDOW: 2026-10-31 02:30 – 03:30 IST (assumed from "around 3am")\n'
        "TOPICS: cpu, memory, disk, services\n"
        "DATA COVERAGE: 60/60 minutes recorded"
    )
    assert "METRICS" in text
    assert "- cpu: cpu avg " in text and "max 97% at 02:58" in text
    assert "mem available min 390 MB at 02:58" in text
    assert "disk write avg" in text and "max 90500 KB/s at 02:58" in text
    assert "EVENTS (showing 5 of 5)" in text
    assert (
        "[E4412] 02:58:11 memory/critical oom_kill: Process java (pid 4211) was OOM-killed" in text
    )
    assert "[E4415] 02:58:12 services/error service_failed: app.service failed (exit-code)" in text
    assert "CONTEXT SNAPSHOTS" in text
    assert "[E4412] top_cpu: java 87.2%" in text
    assert "TOP PROCESSES (at peak minute 02:58)" in text
    assert "- by cpu: java 87.2%, backup.sh 40%" in text
    assert "FAILED SERVICES" not in text  # already listed under EVENTS
    assert len(text) <= DEFAULT_BUDGET


async def test_event_order_is_chronological_and_counts_shown(events_repo: EventsRepo) -> None:
    bundle = await Gatherer(events_repo).gather(assumed_window(), list(REAL_TOPICS))
    lines = [line for line in render_bundle(bundle, IST).splitlines() if line.startswith("[E")]
    ids = [
        int(line[2 : line.index("]")]) for line in lines if "oom_kill" in line or "cpu_high" in line
    ]
    assert ids == [4411, 4412]
    assert "(x5)" in render_bundle(bundle, IST)


async def test_unassumed_window_has_no_note(events_repo: EventsRepo) -> None:
    bundle = await Gatherer(events_repo).gather(
        TimeWindow(START, START + timedelta(hours=1)), [Topic.CPU]
    )
    assert render_bundle(bundle, IST).splitlines()[0] == "TIME WINDOW: 2026-10-31 02:30 – 03:30 IST"


async def test_no_data_is_stated_explicitly(events_repo: EventsRepo) -> None:
    old = START - timedelta(days=5)
    bundle = await Gatherer(events_repo).gather(
        TimeWindow(old, old + timedelta(hours=1)), [Topic.CPU]
    )
    text = render_bundle(bundle, IST)
    assert "DATA COVERAGE: 0/60 minutes recorded" in text
    assert "No data recorded for" in text and "daemon may have been stopped" in text
    assert "EVENTS: none" in text


def test_db_unavailable_is_stated() -> None:
    bundle = Bundle(window=assumed_window(), topics=[Topic.CPU], db_available=False)
    text = render_bundle(bundle, IST)
    assert "events database is not available" in text
    assert "EVENTS" not in text


def make_event(i: int, message: str) -> EventRow:
    return EventRow(
        id=i,
        ts=1793394000000 + i * 1000,
        topic="services",
        severity="error",
        source="journald",
        type="log",
        message=message,
    )


def test_budget_truncates_lowest_priority_first() -> None:
    events = [make_event(i, "x" * 200) for i in range(1, 41)]
    snap_ctx = '{"top_cpu":[{"name":"java","cpu_pct":50}],"recent_logs":["' + "l" * 300 + '"]}'
    snaps = [
        EventRow(
            id=100 + i,
            ts=1793394000000,
            topic="cpu",
            severity="warning",
            source="trigger",
            type="cpu_high",
            message="cpu high",
            context_json=snap_ctx,
        )
        for i in range(5)
    ]
    bundle = Bundle(
        window=assumed_window(),
        topics=list(REAL_TOPICS),
        minutes_recorded=60,
        minutes_expected=60,
        events=events,
        events_total=40,
        snapshots=snaps,
    )
    for budget in (12_000, 4_000, 1_500, 600):
        text = render_bundle(bundle, IST, budget)
        assert len(text) <= budget
        assert text.startswith("TIME WINDOW:")
    small = render_bundle(bundle, IST, 4_000)
    assert TRUNCATION_MARK in small
    assert "EVENTS (showing 40 of 40)" in small
    assert "CONTEXT SNAPSHOTS" not in small  # lower priority: dropped first


def test_budget_keeps_events_before_snapshots() -> None:
    events = [make_event(i, "short message") for i in range(1, 6)]
    snaps = [
        EventRow(
            id=100,
            ts=1793394000000,
            topic="cpu",
            severity="warning",
            source="trigger",
            type="cpu_high",
            message="m",
            context_json='{"psi":{"cpu_some":1.5}}',
        )
    ]
    bundle = Bundle(
        window=assumed_window(),
        topics=[Topic.CPU],
        minutes_recorded=60,
        minutes_expected=60,
        events=events,
        events_total=5,
        snapshots=snaps,
    )
    full = render_bundle(bundle, IST)
    assert "[E5]" in full and "[E100] psi cpu_some 1.5" in full


def test_multiday_window_label_and_event_dates() -> None:
    label = window_label(START, START + timedelta(days=2), IST)
    assert label == "2026-10-31 02:30 – 2026-11-02 02:30 IST"
    bundle = Bundle(
        window=TimeWindow(START, START + timedelta(days=2)),
        topics=[Topic.SERVICES],
        minutes_recorded=1,
        minutes_expected=2880,
        events=[make_event(1, "boom")],
        events_total=1,
    )
    assert "[E1] 10-31 02:30:01 services/error log: boom" in render_bundle(bundle, IST)


def test_long_event_message_is_shortened() -> None:
    bundle = Bundle(
        window=assumed_window(),
        topics=[Topic.SERVICES],
        minutes_recorded=1,
        minutes_expected=60,
        events=[make_event(1, "y" * 1000)],
        events_total=1,
    )
    assert "y" * 241 not in render_bundle(bundle, IST)


def test_summarize_context_variants() -> None:
    assert summarize_context(None) == ""
    assert summarize_context("not json") == "not json"
    assert summarize_context("[1,2]") == "[1,2]"
    full = summarize_context(
        '{"top_cpu":[{"name":"a","cpu_pct":12.34}],"top_mem":[{"name":"b","rss_mb":512}],'
        '"psi":{"mem_full":8.2,"io_some":0},"memory":{"avail_mb":390,"swap_used_mb":5},'
        '"load":{"l1":1.5},"disk":{"util_pct":97,"fullest_mount":"/"},'
        '"failed_units":["x.service"],"recent_logs":["a","b"]}'
    )
    assert "top_cpu: a 12.3%" in full and "top_mem: b 512 MB" in full
    assert "psi mem_full 8.2" in full and "psi io_some" not in full
    assert "avail 390 MB" in full and "load1 1.5" in full and "disk util_pct 97" in full
    assert "failed units: x.service" in full and "recent logs: a | b" in full
    long = summarize_context('{"recent_logs":["' + "z" * 100 + '"]}', limit=40)
    assert len(long) == 40 and long.endswith("…")


def test_fmt_num() -> None:
    assert fmt_num(41.0) == "41"
    assert fmt_num(6.25) == "6.2" or fmt_num(6.25) == "6.3"
    assert fmt_num(90500.4) == "90500"


async def test_history_is_rendered_and_breakdown_table_is_separate(
    events_repo: EventsRepo,
) -> None:
    bundle = await Gatherer(events_repo, IST).gather(assumed_window(), [Topic.CPU], "hour")
    text = render_bundle(bundle, IST)
    assert "DATABASE HISTORY: the daemon has been recording since" in text
    assert "BREAKDOWN" not in text  # the table is shown to the user directly, not to the model
    table = breakdown_table(bundle, IST)
    assert table.splitlines()[0].startswith("| Hour | Minutes recorded | cpu max | cpu avg |")
    assert table.splitlines()[1] == "|---|---|---|---|---|---|---|"
