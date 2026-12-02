"""Questions about how long SysSage has been recording, answered straight from the database."""

from __future__ import annotations

import re
from zoneinfo import ZoneInfo

from app.domain.models import HistoryInfo, ms_to_dt

_DURATION_RE = re.compile(
    r"\b(?:how\s+long|how\s+many\s+(?:days|hours|weeks)|since\s+when|from\s+when)\b", re.I
)
_SUBJECT_RE = re.compile(
    r"\b(?:you|your|syssage|daemon|collector|monitor\w*|record\w*|running|collecting|logging)\b",
    re.I,
)
_HISTORY_RE = re.compile(
    r"\b(?:(?:oldest|earliest|first)\s+(?:data|record|sample|metric)\w*"
    r"|(?:how\s+much|what)\s+(?:data|history)(?:\s+(?:do\s+you|is|have|are))?"
    r"|data\s+(?:available|since|from\s+when)|history\s+available)\b",
    re.I,
)


def is_coverage_question(question: str) -> bool:
    if _HISTORY_RE.search(question):
        return True
    return bool(_DURATION_RE.search(question) and _SUBJECT_RE.search(question))


def _duration(seconds: int) -> str:
    days, rest = divmod(max(seconds, 0), 86400)
    hours, rest = divmod(rest, 3600)
    minutes = rest // 60
    if days:
        return f"{days} days {hours} hours"
    if hours:
        return f"{hours} hours {minutes} minutes"
    return f"{minutes} minutes"


def _local(ts: int, tz: ZoneInfo) -> str:
    return ms_to_dt(ts * 1000).astimezone(tz).strftime("%Y-%m-%d %H:%M %Z")


def coverage_answer(history: HistoryInfo, tz: ZoneInfo, retention_days: int) -> str:
    span = history.last_minute_ts - history.first_minute_ts
    expected = span // 60 + 1
    missing = max(expected - history.minutes_recorded, 0)
    lines = [
        f"SysSage has been recording since **{_local(history.first_minute_ts, tz)}**, "
        f"which is **{_duration(span)}** of history (latest sample "
        f"{_local(history.last_minute_ts, tz)}).",
        "",
        f"- Minutes of data recorded: {history.minutes_recorded}",
    ]
    if missing:
        lines.append(f"- Minutes with no data (daemon stopped or restarted): {missing}")
    if history.daemon_started_ts is not None:
        started = history.daemon_started_ts // 1000
        lines.append(f"- Current daemon process started: {_local(started, tz)}")
    lines.append(f"- History kept: {retention_days} days; older data is deleted automatically")
    return "\n".join(lines)
