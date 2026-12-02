from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from app.domain.models import HistoryInfo
from app.services.coverage import coverage_answer, is_coverage_question

IST = ZoneInfo("Asia/Kolkata")
FIRST = int(datetime(2026, 11, 1, 1, 29, tzinfo=IST).timestamp())


@pytest.mark.parametrize(
    ("question", "expected"),
    [
        ("for how many days you are running", True),
        ("how long have you been recording?", True),
        ("since when is the daemon collecting data", True),
        ("what is the oldest data you have", True),
        ("how much history do you have", True),
        ("how long was the cpu high yesterday", False),
        ("why was the cpu high in the last hour", False),
        ("how many days did the disk stay full", False),
    ],
)
def test_is_coverage_question(question: str, expected: bool) -> None:
    assert is_coverage_question(question) is expected


def test_coverage_answer_reports_span_gaps_and_retention() -> None:
    history = HistoryInfo(
        first_minute_ts=FIRST,
        last_minute_ts=FIRST + 9 * 86400 + 3600,
        minutes_recorded=13000,
        daemon_started_ts=(FIRST + 9 * 86400) * 1000,
    )
    text = coverage_answer(history, IST, 14)
    assert "2026-11-01 01:29 IST" in text
    assert "9 days 1 hours" in text
    assert "Minutes with no data" in text
    assert "Current daemon process started" in text
    assert "History kept: 14 days" in text
