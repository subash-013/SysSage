"""Decide whether a question explicitly asks for a per-day or per-hour breakdown (plain rules)."""

from __future__ import annotations

import re
from datetime import timedelta
from typing import Literal

from app.domain.models import TimeWindow

Granularity = Literal["day", "hour"]

_PER_HOUR_RE = re.compile(
    r"\b(?:per|each|every|by)\s+hour\b|\bhourly\b|\bhour[- ]?(?:by|wise)[- ]?(?:hour)?\b", re.I
)
_PER_DAY_RE = re.compile(
    r"\b(?:per|each|every|by)\s+day\b|\bdaily\b|\bday[- ]?(?:by|wise)[- ]?(?:day)?\b", re.I
)
_TABLE_RE = re.compile(r"\b(?:tabular|table|tabulate\w*)\b", re.I)
_FORMAT_FOLLOWUP_RE = re.compile(
    r"^\s*(?:(?:please\s+)?(?:give|show|present|display|put|format|convert|make)\s+)?"
    r"(?:me\s+)?(?:this|that|it|the\s+(?:data|results?|answer|information)|data|results?)"
    r"\s+(?:in|as|into)\s+(?:a\s+)?(?:tabular(?:\s+format)?|table(?:\s+format)?)"
    r"\s*[?.!]*\s*$",
    re.I,
)
_PEAK_RE = re.compile(r"\b(?:highest|peak|maximum|max)\b", re.I)
_DISK_RE = re.compile(r"\b(?:disk|storage)\b", re.I)
_NETWORK_RE = re.compile(r"\b(?:network|bandwidth)\b", re.I)
_SPECIFIC_RE = re.compile(
    r"\b(?:device|devices|interface|interfaces|filesystem|partition|latency|iops|"
    r"space|capacity|percent|percentage|average|avg)\b|%",
    re.I,
)
MAX_HOURLY_SPAN = timedelta(hours=48)
TABLE_DAILY_SPAN = timedelta(days=2)


def is_format_followup(question: str) -> bool:
    return bool(_FORMAT_FOLLOWUP_RE.fullmatch(question))


def wants_table(question: str) -> bool:
    return bool(_TABLE_RE.search(question))


def is_disk_network_peak_question(question: str) -> bool:
    return bool(
        _PEAK_RE.search(question)
        and _DISK_RE.search(question)
        and _NETWORK_RE.search(question)
        and not _SPECIFIC_RE.search(question)
        and not _PER_DAY_RE.search(question)
        and not _PER_HOUR_RE.search(question)
    )


def choose_granularity(question: str, window: TimeWindow) -> Granularity | None:
    """Per-day/per-hour tables are produced only when the user asks for them."""
    span = window.end - window.start
    if _PER_HOUR_RE.search(question):
        return "hour" if span <= MAX_HOURLY_SPAN else "day"
    if _PER_DAY_RE.search(question):
        return "day"
    if _TABLE_RE.search(question):
        return "day" if span >= TABLE_DAILY_SPAN else "hour"
    return None
