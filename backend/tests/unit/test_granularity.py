from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from app.domain.models import TimeWindow
from app.services.granularity import (
    choose_granularity,
    is_disk_network_peak_question,
    is_format_followup,
)

END = datetime(2026, 11, 10, 12, 0, tzinfo=UTC)


def win(**span: float) -> TimeWindow:
    return TimeWindow(END - timedelta(**span), END)


@pytest.mark.parametrize(
    ("question", "span", "expected"),
    [
        ("highest cpu per day in tabular format for the past 5 days", {"days": 5}, "day"),
        ("cpu usage each day", {"days": 5}, "day"),
        ("daily memory peak", {"days": 1}, "day"),
        ("show cpu per hour", {"hours": 12}, "hour"),
        ("hourly cpu for the last 3 days", {"days": 3}, "day"),
        ("cpu usage in the past 5 days", {"days": 5}, None),
        ("cpu in a table for the past 5 days", {"days": 5}, "day"),
        ("show a table of cpu for the last hour", {"hours": 1}, "hour"),
        ("why was cpu high", {"hours": 1}, None),
        ("overall health", {"hours": 24}, None),
    ],
)
def test_choose_granularity(question: str, span: dict[str, float], expected: str | None) -> None:
    assert choose_granularity(question, win(**span)) == expected


def test_peak_overview_does_not_override_specific_or_breakdown_requests() -> None:
    assert is_disk_network_peak_question(
        "what is the highest disk and network usage by the system in the past week"
    )
    assert not is_disk_network_peak_question("highest disk and network usage per day")
    assert not is_disk_network_peak_question("highest disk space and network usage")
    assert not is_disk_network_peak_question("highest disk and network usage by interface")
    assert is_format_followup("give me the data in tabular format")
    assert not is_format_followup("show disk in a table for the last week")
