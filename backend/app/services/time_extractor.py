"""Time-window and topic extraction (SPEC 10.6).

Pipeline: deterministic phrase rules + ``dateparser`` -> follow-up handling -> LLM JSON-schema
fallback (only when the question contains a temporal hint that the rules could not resolve) ->
Python defaults. Every candidate window is validated before use.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Any

import dateparser.search
from pydantic import BaseModel, ValidationError

from app.config import Settings
from app.domain.constants import REAL_TOPICS, Topic
from app.domain.models import Extraction, SessionState, TimeWindow, ms_to_dt
from app.errors import AppError
from app.llm.client import LlmClient
from app.llm.prompts import TIME_EXTRACTION_SYSTEM, build_time_extraction_prompt
from app.llm.schemas import TIME_EXTRACTION_SCHEMA, WindowModel
from app.services.granularity import is_format_followup
from app.services.topic_extractor import expand_topics, keyword_topics

logger = logging.getLogger(__name__)

Clock = Callable[[], datetime]

_NUMBER_WORDS = {
    "a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
    "seven": 7, "eight": 8, "nine": 9, "ten": 10, "twelve": 12, "couple": 2,
}  # fmt: skip
_UNIT_MINUTES = {
    "minute": 1,
    "min": 1,
    "hour": 60,
    "hr": 60,
    "day": 1440,
    "week": 10080,
    "month": 43200,
}
_NUM = r"\d+(?:\.\d+)?|an?|one|two|three|four|five|six|seven|eight|nine|ten|twelve|couple of"
_UNIT = r"minute|min|hour|hr|day|week|month"

_SHIFT_RE = re.compile(rf"\b(?:({_NUM})\s+)?({_UNIT})s?\s+(earlier|before|later|after)\b", re.I)
_SHIFT_BACK_RE = re.compile(
    r"\b(?:even earlier|earlier than that|before that|previous (?:hour|period|window))\b"
    r"|\bearlier\b(?!\s+(?:today|this))",
    re.I,
)
_SHIFT_FWD_RE = re.compile(r"\b(?:later than that|after that|next (?:hour|period|window))\b", re.I)
_LAST_N_RE = re.compile(rf"\b(?:last|past)\s+(?:({_NUM})\s*)?({_UNIT})s?\b", re.I)
_TOD_RE = re.compile(
    r"\b(?:(?:around|at|about|near|approximately)\s+)?"
    r"(?:(?P<h12>\d{1,2})(?::(?P<m12>\d{2}))?\s*(?P<ap>am|pm)|(?P<h24>[01]?\d|2[0-3]):(?P<m24>\d{2})"
    r"|(?P<word>noon|midnight))\b",
    re.I,
)
_PERIODS = {
    "this morning": (6, 12),
    "this afternoon": (12, 18),
    "this evening": (18, 24),
    "tonight": (18, 24),
}
_WEEK_RE = re.compile(r"\b(?:this|past|last)\s+week\b|\bweek\b", re.I)
_CLOCK = r"(?:noon|midnight|\d{1,2}(?::\d{2})?\s*(?:am|pm)?)"
_RANGE_RE = re.compile(
    rf"\b(?P<pre>between|from)?\s*(?P<t1>{_CLOCK})\s*(?:and|to|until|till|through|-|\u2013)\s*"
    rf"(?P<t2>{_CLOCK})\b(?!\s*(?:hours?|hrs?|minutes?|mins?|days?|weeks?|months?|%|\.\d|:))",
    re.I,
)
_CLOCK_PARTS_RE = re.compile(
    r"(?:(?P<word>noon|midnight)|(?P<h>\d{1,2})(?::(?P<m>\d{2}))?\s*(?P<ap>am|pm)?)", re.I
)
_SINCE_RE = re.compile(rf"\b(?:since|after|starting (?:at|from))\s+(?P<t>{_CLOCK})\b", re.I)
_SINCE_DAY_RE = re.compile(r"\bsince\s+(?P<day>yesterday|the day before yesterday)\b", re.I)
_FRACTION_AGO_RE = re.compile(
    r"\b(?P<n>half an?|(?:a )?couple of)\s+(?P<u>hour|minute)s?\s+ago\b", re.I
)
_FUTURE_RE = re.compile(
    r"\btomorrow\b|\bnext\s+(?:week|weekend|month|year|monday|tuesday|wednesday|thursday|friday"
    r"|saturday|sunday)\b|\bin\s+(?:\d+|an?|a couple of|one|two|three|four|five)\s+"
    r"(?:minute|min|hour|hr|day|week|month)s?\b",
    re.I,
)
_WEEKEND_RE = re.compile(r"\b(?:last|this|past)\s+weekend\b|\bweekend\b", re.I)
_DAYPART_RE = re.compile(r"\b(morning|afternoon|evening|night)\b", re.I)
_DAYPARTS = {"morning": (6, 12), "afternoon": (12, 18), "evening": (18, 24), "night": (18, 30)}
_FOLLOWUP_RE = re.compile(
    r"^\s*(?:and|also|then|what about|how about|same (?:for|thing)|what else)\b"
    r"|^\s*(?:what\s+(?:is|'s)\s+(?:the\s+)?[A-Za-z][\w.@:-]*\s+and\s+what\s+does\s+it\s+do"
    r"|what\s+does\s+(?:the\s+)?[A-Za-z][\w.@:-]*\s+do)\b"
    r"|\b(?:same (?:window|period|time)|that (?:time|window|period)|at that time|during that|"
    r"in that window)\b",
    re.I,
)
_OVERALL_RE = re.compile(r"\b(overall|health\w*|everything|summary)\b", re.I)
_HINT_RE = re.compile(
    r"\b(ago|between|since|until|morning|evening|afternoon|night|weekend|month|noon|midnight|"
    r"monday|tuesday|wednesday|thursday|friday|saturday|sunday|"
    r"jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|jun(?:e)?|jul(?:y)?|aug(?:ust)?|"
    r"sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?|last|past|"
    r"\d{1,2}\s*(?:am|pm)|\d{1,2}:\d{2}|\d{4}-\d{2}-\d{2}|\d{1,2}/\d{1,2})\b",
    re.I,
)
_DATE_WORD_RE = re.compile(
    r"\b(ago|monday|tuesday|wednesday|thursday|friday|saturday|sunday|jan\w*|feb\w*|mar\w*|"
    r"apr\w*|may \d|jun\w*|jul\w*|aug\w*|sep\w*|oct\w*|nov\w*|dec\w*)\b"
    r"|\d{4}-\d{2}-\d{2}|\d{1,2}/\d{1,2}",
    re.I,
)
_CLOCK_RE_ANY = re.compile(
    r"\b(?:between|from)?\s*(?:noon|midnight|\d{1,2}(?::\d{2})?\s*(?:am|pm))\b", re.I
)
_DATEPARSER_IGNORE = {"may", "march", "sat", "sun", "second", "seconds", "now", "mon", "wed"}


@dataclass(frozen=True)
class _Candidate:
    start: datetime
    end: datetime
    assumed: bool
    note: str
    followup: bool = False


class _LlmTime(BaseModel):
    start: str
    end: str
    topics: list[str] = []
    relative_to_previous: bool = False


def _amount(token: str | None) -> float:
    if not token:
        return 1.0
    token = token.lower()
    if token in _NUMBER_WORDS:
        return float(_NUMBER_WORDS[token])
    return float(token)


def _parse_iso(value: str, tz: Any) -> datetime:
    moment = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    return moment.replace(tzinfo=tz) if moment.tzinfo is None else moment


class TimeExtractor:
    def __init__(
        self,
        settings: Settings,
        llm: LlmClient | None = None,
        clock: Clock | None = None,
        window_model: WindowModel | None = None,
    ) -> None:
        self._settings = settings
        self._tz = settings.tzinfo
        self._llm = llm
        self._window_model = window_model
        self._clock: Clock = clock or (lambda: datetime.now(UTC))

    # ----------------------------------------------------------------- public API

    async def extract(self, question: str, state: SessionState | None = None) -> Extraction:
        now = self._clock().astimezone(UTC)
        local_now = now.astimezone(self._tz)
        previous = self._previous_window(state)

        candidate = await self._from_rules(question, local_now, previous)
        llm_topics: list[str] = []
        if (
            candidate is None
            and previous
            and (_FOLLOWUP_RE.search(question) or is_format_followup(question))
        ):
            candidate = _Candidate(
                previous[0],
                previous[1],
                bool(state and state.last_window_assumed),
                "same window as the previous question",
                True,
            )
        if candidate is None and _HINT_RE.search(question):
            if self._window_model is not None:
                candidate, llm_topics = await self._from_window_model(
                    self._window_model, question, local_now, previous
                )
            elif self._llm is not None:
                candidate, llm_topics = await self._from_llm(
                    self._llm, question, local_now, previous
                )
        if candidate is None:
            candidate = self._default(question, local_now)

        topics = keyword_topics(question)
        if topics is None:
            if candidate.followup and state and state.last_topics:
                topics = expand_topics(state.last_topics) or list(REAL_TOPICS)
            else:
                topics = expand_topics(llm_topics) or list(REAL_TOPICS)

        return self._validate(candidate, topics, now)

    # ------------------------------------------------------------------ helpers

    def _previous_window(self, state: SessionState | None) -> tuple[datetime, datetime] | None:
        if state is None or state.last_window is None:
            return None
        return ms_to_dt(state.last_window[0]), ms_to_dt(state.last_window[1])

    def _day_start(self, local_now: datetime, days_ago: int = 0) -> datetime:
        day = local_now.date() - timedelta(days=days_ago)
        return datetime.combine(day, time.min, tzinfo=self._tz)

    async def _from_rules(
        self,
        question: str,
        local_now: datetime,
        previous: tuple[datetime, datetime] | None,
    ) -> _Candidate | None:
        lowered = question.lower()
        if previous is not None:
            shifted = self._shift(lowered, previous)
            if shifted is not None:
                return shifted

        match = _LAST_N_RE.search(lowered)
        if match:
            minutes = _amount(match.group(1)) * _UNIT_MINUTES[match.group(2).lower()]
            end = local_now
            return _Candidate(
                end - timedelta(minutes=minutes), end, False, f'from "{match.group(0).strip()}"'
            )

        if _FUTURE_RE.search(lowered):
            default = self._default(question, local_now)
            return _Candidate(
                default.start,
                default.end,
                True,
                "assumed: the requested time is in the future and has no data, using the "
                + ("last 24 hours" if _OVERALL_RE.search(question) else "last hour"),
            )

        for rule in (self._range_phrase, self._since_phrase, self._fraction_ago):
            found = await rule(question, lowered, local_now)
            if found is not None:
                return found

        around = self._around_phrase(lowered, local_now)
        if around is not None:
            return around

        if _WEEK_RE.search(lowered):
            return _Candidate(
                local_now - timedelta(days=7), local_now, True, 'assumed from "week": last 7 days'
            )

        return await self._from_dateparser(question, local_now)

    def _shift(self, lowered: str, previous: tuple[datetime, datetime]) -> _Candidate | None:
        start, end = previous
        span = end - start
        match = _SHIFT_RE.search(lowered)
        if match:
            delta = timedelta(
                minutes=_amount(match.group(1)) * _UNIT_MINUTES[match.group(2).lower()]
            )
            sign = -1 if match.group(3).lower() in {"earlier", "before"} else 1
            return _Candidate(
                start + sign * delta,
                end + sign * delta,
                False,
                "shifted from previous window",
                True,
            )
        if _SHIFT_BACK_RE.search(lowered):
            return _Candidate(
                start - span, end - span, False, "window before the previous one", True
            )
        if _SHIFT_FWD_RE.search(lowered):
            return _Candidate(
                start + span, end + span, False, "window after the previous one", True
            )
        return None

    def _around_phrase(self, lowered: str, local_now: datetime) -> _Candidate | None:
        tod = _TOD_RE.search(lowered)
        tod_time = self._tod_time(tod) if tod else None
        phrase = tod.group(0).strip() if tod else ""

        if tod_time is None and (_WEEKEND_RE.search(lowered) or "overnight" in lowered):
            if "overnight" in lowered:
                start = self._day_start(local_now, 1) + timedelta(hours=18)
                return _Candidate(
                    start, start + timedelta(hours=12), True, 'assumed from "overnight"'
                )
            monday = self._day_start(local_now, local_now.weekday())
            sat = monday - timedelta(days=2)
            if local_now.weekday() >= 5 and "last" not in lowered:
                sat = monday + timedelta(days=5)
            return _Candidate(sat, sat + timedelta(days=2), True, 'assumed from "weekend"')

        if "last night" in lowered and tod_time is None:
            start = self._day_start(local_now, 1) + timedelta(hours=18)
            return _Candidate(start, start + timedelta(hours=12), True, 'assumed from "last night"')

        for label, (h0, h1) in _PERIODS.items():
            if label in lowered and tod_time is None:
                start = self._day_start(local_now) + timedelta(hours=h0)
                if start > local_now:
                    start -= timedelta(days=1)
                return _Candidate(
                    start, start + timedelta(hours=h1 - h0), True, f'assumed from "{label}"'
                )

        day_offset: int | None = None
        label = ""
        if "day before yesterday" in lowered:
            day_offset, label = 2, "day before yesterday"
        elif "yesterday" in lowered:
            day_offset, label = 1, "yesterday"
        elif re.search(r"\btoday\b", lowered):
            day_offset, label = 0, "today"

        part = _DAYPART_RE.search(lowered)
        if day_offset is not None and part and tod_time is None:
            h0, h1 = _DAYPARTS[part.group(1).lower()]
            start = self._day_start(local_now, day_offset) + timedelta(hours=h0)
            return _Candidate(
                start,
                start + timedelta(hours=h1 - h0),
                True,
                f'assumed from "{label} {part.group(1).lower()}"',
            )

        if tod_time is not None and day_offset is None and _DATE_WORD_RE.search(lowered):
            return None  # an explicit date is present: let dateparser resolve date + time
        if tod_time is not None:
            base = self._day_start(local_now, day_offset or 0)
            center = datetime.combine(base.date(), tod_time, tzinfo=self._tz)
            if day_offset is None and center > local_now:
                center -= timedelta(days=1)
            what = f"{phrase} {label}".strip()
            return _Candidate(
                center - timedelta(minutes=30),
                center + timedelta(minutes=30),
                True,
                f'assumed from "{what}"',
            )
        if day_offset == 0:
            return _Candidate(self._day_start(local_now), local_now, True, 'assumed from "today"')
        if day_offset is not None:
            start = self._day_start(local_now, day_offset)
            return _Candidate(start, start + timedelta(days=1), True, f'assumed from "{label}"')
        return None

    @staticmethod
    def _clock_time(token: str, meridiem: str | None, evening_hint: bool) -> time | None:
        parts = _CLOCK_PARTS_RE.fullmatch(token.strip())
        if parts is None:
            return None
        if parts.group("word"):
            return time(12, 0) if parts.group("word").lower() == "noon" else time(0, 0)
        hour, minute = int(parts.group("h")), int(parts.group("m") or 0)
        marker = (parts.group("ap") or meridiem or "").lower()
        if minute > 59:
            return None
        if marker:
            if not 1 <= hour <= 12:
                return None
            return time(hour % 12 + (12 if marker == "pm" else 0), minute)
        if hour > 23:
            return None
        if evening_hint and 6 <= hour <= 11 and ":" not in token:
            hour += 12
        return time(hour, minute)

    async def _resolve_day(
        self, question: str, lowered: str, local_now: datetime, hour: int
    ) -> date | None:
        """The calendar day a clock time refers to, or ``None`` when the question names none."""
        today = local_now.date()
        if "day before yesterday" in lowered:
            return today - timedelta(days=2)
        if "yesterday" in lowered:
            return today - timedelta(days=1)
        if re.search(r"\btoday\b", lowered):
            return today
        if "last night" in lowered:
            return today - timedelta(days=1) if hour >= 12 else today
        if _DATE_WORD_RE.search(lowered):
            stripped = _CLOCK_RE_ANY.sub(" ", question)
            cand = await self._from_dateparser(stripped, local_now)
            if cand is not None and cand.end - cand.start >= timedelta(hours=23):
                return cand.start.date()
        return None

    async def _range_phrase(
        self, question: str, lowered: str, local_now: datetime
    ) -> _Candidate | None:
        for match in _RANGE_RE.finditer(lowered):
            t1, t2 = match.group("t1"), match.group("t2")
            explicit = [
                bool(re.search(r"am|pm|:|noon|midnight", bound, re.I)) for bound in (t1, t2)
            ]
            if not (match.group("pre") or all(explicit)):
                continue
            evening = "last night" in lowered or "tonight" in lowered or "evening" in lowered
            marker = next(
                (
                    clock_match.group("ap")
                    for clock_match in map(_CLOCK_PARTS_RE.fullmatch, (t2.strip(), t1.strip()))
                    if clock_match and clock_match.group("ap")
                ),
                None,
            )
            first = self._clock_time(t1, marker, evening)
            second = self._clock_time(t2, marker, evening)
            if first is None or second is None:
                return None
            day = await self._resolve_day(question, lowered, local_now, first.hour)
            explicit_day = day is not None
            if day is None:
                day = local_now.date()
                if datetime.combine(day, first, tzinfo=self._tz) > local_now:
                    day -= timedelta(days=1)
            start = datetime.combine(day, first, tzinfo=self._tz)
            end = datetime.combine(day, second, tzinfo=self._tz)
            if end <= start:
                end += timedelta(days=1)
            return _Candidate(start, end, not explicit_day, f'from "{match.group(0).strip()}"')
        return None

    async def _since_phrase(
        self, question: str, lowered: str, local_now: datetime
    ) -> _Candidate | None:
        day_match = _SINCE_DAY_RE.search(lowered)
        if day_match:
            offset = 2 if "before" in day_match.group("day").lower() else 1
            return _Candidate(
                self._day_start(local_now, offset),
                local_now,
                True,
                f'from "{day_match.group(0).strip()}" until now',
            )
        match = _SINCE_RE.search(lowered)
        if match is None or not re.search(r"am|pm|:|noon|midnight", match.group("t"), re.I):
            return None
        clock = self._clock_time(match.group("t"), None, "last night" in lowered)
        if clock is None:
            return None
        day = await self._resolve_day(question, lowered, local_now, clock.hour)
        explicit_day = day is not None
        if day is None:
            day = local_now.date()
            if datetime.combine(day, clock, tzinfo=self._tz) > local_now:
                day -= timedelta(days=1)
        start = datetime.combine(day, clock, tzinfo=self._tz)
        return _Candidate(
            start, local_now, not explicit_day, f'from "{match.group(0).strip()}" until now'
        )

    async def _fraction_ago(
        self, question: str, lowered: str, local_now: datetime
    ) -> _Candidate | None:
        match = _FRACTION_AGO_RE.search(lowered)
        if match is None:
            return None
        amount = 0.5 if match.group("n").lower().startswith("half") else 2.0
        center = local_now - timedelta(minutes=amount * _UNIT_MINUTES[match.group("u").lower()])
        return _Candidate(
            center - timedelta(minutes=30),
            min(center + timedelta(minutes=30), local_now),
            True,
            f'assumed from "{match.group(0).strip()}"',
        )

    def _tod_time(self, match: re.Match[str]) -> time | None:
        if match.group("word"):
            return time(12, 0) if match.group("word").lower() == "noon" else time(0, 0)
        if match.group("h12"):
            hour, minute = int(match.group("h12")), int(match.group("m12") or 0)
            if not 1 <= hour <= 12 or minute > 59:
                return None
            hour = hour % 12 + (12 if match.group("ap").lower() == "pm" else 0)
            return time(hour, minute)
        return time(int(match.group("h24")), int(match.group("m24")))

    async def _from_dateparser(self, question: str, local_now: datetime) -> _Candidate | None:
        settings = {
            "TIMEZONE": self._settings.timezone,
            "RETURN_AS_TIMEZONE_AWARE": True,
            "PREFER_DATES_FROM": "past",
            "RELATIVE_BASE": local_now.replace(tzinfo=None),
        }

        def parse() -> list[tuple[str, datetime]] | None:
            result: list[tuple[str, datetime]] | None = dateparser.search.search_dates(
                question, languages=["en"], settings=settings
            )
            return result

        try:
            found = await asyncio.to_thread(parse)
        except Exception:
            logger.exception("dateparser failed")
            return None
        for snippet, found_at in found or []:
            text = snippet.strip().lower()
            first_word = text.split()[0] if text else ""
            if len(text) < 3 or (
                first_word in _DATEPARSER_IGNORE and not any(char.isdigit() for char in text)
            ):
                continue
            moment = found_at.astimezone(self._tz)
            if moment > local_now:
                continue
            note = f'assumed from "{snippet.strip()}"'
            if _TOD_RE.search(text) or re.search(r"\b(?:minute|hour|min|hr)s?\b", text):
                return _Candidate(
                    moment - timedelta(minutes=30), moment + timedelta(minutes=30), True, note
                )
            day = datetime.combine(moment.date(), time.min, tzinfo=self._tz)
            return _Candidate(day, day + timedelta(days=1), True, note)
        return None

    async def _from_llm(
        self,
        llm: LlmClient,
        question: str,
        local_now: datetime,
        previous: tuple[datetime, datetime] | None,
    ) -> tuple[_Candidate | None, list[str]]:
        prompt = build_time_extraction_prompt(
            local_now, self._settings.timezone, previous, question
        )
        messages = [
            {"role": "system", "content": TIME_EXTRACTION_SYSTEM},
            {"role": "user", "content": prompt},
        ]
        for attempt in (1, 2):
            try:
                reply = await llm.chat(messages, json_schema=TIME_EXTRACTION_SCHEMA, temperature=0)
            except AppError as exc:
                logger.warning("time extraction llm unavailable", extra={"error": exc.message})
                return None, []
            try:
                llm_time = _LlmTime.model_validate(json.loads(reply.content))
            except (ValueError, ValidationError):
                logger.warning("invalid time extraction json", extra={"attempt": attempt})
                continue
            candidate = self._candidate_from_guess(llm_time, previous)
            if candidate is not None:
                return candidate, llm_time.topics
        return None, []

    async def _from_window_model(
        self,
        model: WindowModel,
        question: str,
        local_now: datetime,
        previous: tuple[datetime, datetime] | None,
    ) -> tuple[_Candidate | None, list[str]]:
        for attempt in (1, 2):
            guess = await model.guess(question, local_now, self._settings.timezone, previous)
            if guess is None:
                return None, []
            llm_time = _LlmTime(
                start=guess.start,
                end=guess.end,
                topics=guess.topics,
                relative_to_previous=guess.relative_to_previous,
            )
            candidate = self._candidate_from_guess(llm_time, previous)
            if candidate is not None:
                return candidate, llm_time.topics
            logger.warning("unusable dspy time window", extra={"attempt": attempt})
        return None, []

    def _candidate_from_guess(
        self, llm_time: _LlmTime, previous: tuple[datetime, datetime] | None
    ) -> _Candidate | None:
        try:
            start = _parse_iso(llm_time.start, self._tz)
            end = _parse_iso(llm_time.end, self._tz)
        except ValueError:
            logger.warning(
                "model returned an unparseable time window",
                extra={"start": llm_time.start[:60], "end": llm_time.end[:60]},
            )
            return None
        if llm_time.relative_to_previous and previous and not start < end:
            return _Candidate(previous[0], previous[1], False, "same window as previous", True)
        if start >= end:
            return None
        return _Candidate(
            start, end, True, "window interpreted by the model", llm_time.relative_to_previous
        )

    def _default(self, question: str, local_now: datetime) -> _Candidate:
        if _OVERALL_RE.search(question):
            return _Candidate(
                local_now - timedelta(hours=24),
                local_now,
                True,
                "assumed: no time given for an overall question, last 24 hours",
            )
        return _Candidate(
            local_now - timedelta(hours=1), local_now, True, "assumed: no time given, last hour"
        )

    def _validate(self, cand: _Candidate, topics: list[Topic], now: datetime) -> Extraction:
        start = cand.start.astimezone(UTC)
        end = min(cand.end.astimezone(UTC), now)
        note = cand.note
        assumed = cand.assumed
        if start >= end:
            # e.g. a window entirely in the future: fall back to the default window
            default = self._default("", now.astimezone(self._tz))
            start, end, note, assumed = (
                default.start.astimezone(UTC),
                now,
                f"{default.note} (requested time was in the future)",
                True,
            )
        days = self._settings.retention_events_days
        cutoff = now - timedelta(days=days)
        if end < cutoff:
            notice = f"No data that old: SysSage keeps {days} days of history."
            return Extraction(window=None, topics=topics, notice=notice)
        if start < cutoff:
            start = cutoff
            note = (
                f"{note}; SysSage only stores the past {days} days, so this answer uses "
                f"the past {days} days"
            ).strip("; ")
            assumed = True
        return Extraction(window=TimeWindow(start, end, assumed, note), topics=topics)
