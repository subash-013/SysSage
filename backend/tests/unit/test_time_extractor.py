from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from app.config import Settings
from app.domain.constants import REAL_TOPICS, Topic
from app.domain.models import SessionState
from app.errors import LlmUnavailableError
from app.llm.schemas import LlmResponse, WindowGuess
from app.services.time_extractor import TimeExtractor
from tests.conftest import FakeLlm, fixed_clock

IST = ZoneInfo("Asia/Kolkata")
# Fixed clock: 2026-10-31 04:00 IST (Saturday)


def make(llm: FakeLlm | None = None, **overrides: object) -> TimeExtractor:
    settings = Settings(timezone="Asia/Kolkata", **overrides)
    return TimeExtractor(settings, llm, fixed_clock)


def local(moment: datetime) -> str:
    return moment.astimezone(IST).strftime("%m-%d %H:%M")


async def window_of(question: str, state: SessionState | None = None) -> tuple[str, str, bool]:
    result = await make().extract(question, state)
    assert result.window is not None
    return local(result.window.start), local(result.window.end), result.window.assumed


@pytest.mark.parametrize(
    ("question", "start", "end", "assumed"),
    [
        ("Why was the system slow in the last hour?", "10-31 03:00", "10-31 04:00", False),
        ("what happened in the last 2 hours", "10-31 02:00", "10-31 04:00", False),
        ("past 30 minutes please", "10-31 03:30", "10-31 04:00", False),
        ("Did any service fail yesterday?", "10-30 00:00", "10-31 00:00", True),
        ("Was it slow around 3am?", "10-31 02:30", "10-31 03:30", True),
        ("what happened at 5pm", "10-30 16:30", "10-30 17:30", True),
        ("3am yesterday", "10-30 02:30", "10-30 03:30", True),
        ("Was there an OOM kill last night?", "10-30 18:00", "10-31 04:00", True),
        ("Give me an overall health summary for today.", "10-31 00:00", "10-31 04:00", True),
        ("how was this morning", "10-30 06:00", "10-30 12:00", True),
        ("Any suspicious logins this week?", "10-24 04:00", "10-31 04:00", True),
        ("what happened 2 days ago", "10-29 00:00", "10-30 00:00", True),
        ("October 29 at 2pm", "10-29 13:30", "10-29 14:30", True),
        ("why is it slow", "10-31 03:00", "10-31 04:00", True),
        ("how is everything", "10-30 04:00", "10-31 04:00", True),
        ("between 9 and 10 PM last night", "10-30 21:00", "10-30 22:00", False),
        ("between 10:40 PM and 10:50 PM last night", "10-30 22:40", "10-30 22:50", False),
        ("from 9pm to midnight yesterday", "10-30 21:00", "10-31 00:00", False),
        ("what happened from 12am to 3am today", "10-31 00:00", "10-31 03:00", False),
        ("between 21:00 and 22:00", "10-30 21:00", "10-30 22:00", True),
        ("from 10pm to 2am", "10-30 22:00", "10-31 02:00", True),
        ("since 2am", "10-31 02:00", "10-31 04:00", True),
        ("since 9pm yesterday", "10-30 21:00", "10-31 04:00", False),
        ("since yesterday", "10-30 00:00", "10-31 04:00", True),
        ("half an hour ago", "10-31 03:00", "10-31 04:00", True),
        ("yesterday evening", "10-30 18:00", "10-31 00:00", True),
        ("yesterday morning", "10-30 06:00", "10-30 12:00", True),
        ("overnight", "10-30 18:00", "10-31 04:00", True),
        ("last weekend", "10-24 00:00", "10-26 00:00", True),
        ("on Oct 29 between 1pm and 2pm", "10-29 13:00", "10-29 14:00", False),
    ],
)
async def test_phrases_and_defaults(question: str, start: str, end: str, assumed: bool) -> None:
    assert await window_of(question) == (start, end, assumed)


async def test_window_is_utc_aware_and_note_describes_assumption() -> None:
    result = await make().extract("yesterday")
    assert result.window is not None
    assert result.window.start.utcoffset() == timedelta(0)
    assert "yesterday" in result.window.note


@pytest.mark.parametrize(
    "question", ["what will happen tomorrow", "next week", "in 2 hours", "what about next monday"]
)
async def test_future_phrases_are_declared_not_silently_replaced(question: str) -> None:
    result = await make().extract(question)
    assert result.window is not None
    assert "future" in result.window.note and local(result.window.end) == "10-31 04:00"


@pytest.mark.parametrize(
    "question", ["between 25:00 and 26:00", "from 13pm to 14pm", "last 3 to 5 hours please"]
)
async def test_invalid_or_unit_ranges_are_not_read_as_clock_ranges(question: str) -> None:
    result = await make().extract(question)
    assert result.window is not None and "between" not in result.window.note


async def test_future_time_falls_back_to_default() -> None:
    result = await make().extract("what will happen tomorrow")
    assert result.window is not None
    assert result.window.assumed
    assert local(result.window.end) == "10-31 04:00"


async def test_window_longer_than_retention_is_cut_to_retention() -> None:
    result = await make().extract("last 30 days")
    assert result.window is not None
    assert result.window.end - result.window.start == timedelta(days=14)
    assert "only stores the past 14 days" in result.window.note
    assert result.window.assumed


@pytest.mark.parametrize(
    ("question", "days"), [("past 2 days", 2), ("last 10 days", 10), ("past 14 days", 14)]
)
async def test_window_within_retention_is_not_cut(question: str, days: int) -> None:
    result = await make().extract(question)
    assert result.window is not None
    assert result.window.end - result.window.start == timedelta(days=days)
    assert not result.window.assumed


async def test_end_is_clamped_to_now() -> None:
    result = await make().extract("today")
    assert result.window is not None
    assert result.window.end == fixed_clock()


async def test_window_older_than_retention_is_rejected_with_notice() -> None:
    result = await make().extract("what happened 30 days ago")
    assert result.window is None
    assert result.notice is not None
    assert "14 days" in result.notice


async def test_may_is_not_treated_as_a_month() -> None:
    assert (await window_of("may the system have crashed"))[2] is True
    result = await make().extract("may the system have crashed")
    assert result.window is not None
    assert result.window.note.startswith("assumed: no time given")


def previous_state(topics: list[str] | None = None) -> SessionState:
    start = datetime(2026, 10, 30, 21, 0, tzinfo=UTC)
    return SessionState(
        last_window=(
            int(start.timestamp() * 1000),
            int((start + timedelta(hours=1)).timestamp() * 1000),
        ),
        last_topics=topics or ["cpu", "memory", "disk"],
    )


async def test_followup_reuses_window_and_swaps_topics() -> None:
    result = await make().extract("and what about the network?", previous_state())
    assert result.window is not None
    assert (local(result.window.start), local(result.window.end)) == ("10-31 02:30", "10-31 03:30")
    assert result.window.assumed is False
    assert result.topics == [Topic.NETWORK]


async def test_entity_explanation_followup_reuses_historical_window() -> None:
    result = await make().extract(
        "what is smbd and what does it do on this server", previous_state(["services"])
    )
    assert result.window is not None
    assert (local(result.window.start), local(result.window.end)) == ("10-31 02:30", "10-31 03:30")
    assert Topic.SERVICES in result.topics


async def test_followup_without_keywords_keeps_previous_topics() -> None:
    result = await make().extract("and what else?", previous_state(["disk", "network"]))
    assert result.topics == [Topic.DISK, Topic.NETWORK]


async def test_tabular_followup_preserves_previous_window_topics_and_assumption() -> None:
    state = previous_state(["disk", "network"])
    state.last_window_assumed = True
    result = await make().extract("give me the data in tabular format", state)
    assert result.window is not None
    assert (result.window.start_ms, result.window.end_ms) == state.last_window
    assert result.window.assumed
    assert result.topics == [Topic.DISK, Topic.NETWORK]


async def test_followup_phrase_without_previous_window_uses_default() -> None:
    result = await make().extract("and what about the network?", None)
    assert result.window is not None
    assert result.window.assumed
    assert result.topics == [Topic.NETWORK]


@pytest.mark.parametrize(
    ("question", "start", "end"),
    [
        ("an hour earlier?", "10-31 01:30", "10-31 02:30"),
        ("what about 2 hours earlier", "10-31 00:30", "10-31 01:30"),
        ("and 30 minutes before", "10-31 02:00", "10-31 03:00"),
        ("what about before that", "10-31 01:30", "10-31 02:30"),
        ("an hour later", "10-31 03:30", "10-31 04:00"),
    ],
)
async def test_followup_shifts_previous_window(question: str, start: str, end: str) -> None:
    result = await make().extract(question, previous_state())
    assert result.window is not None
    assert (local(result.window.start), local(result.window.end)) == (start, end)
    assert result.topics == [Topic.CPU, Topic.MEMORY, Topic.DISK]


async def test_explicit_time_beats_followup_reuse() -> None:
    result = await make().extract("and the network in the last hour", previous_state())
    assert result.window is not None
    assert local(result.window.end) == "10-31 04:00"
    assert local(result.window.start) == "10-31 03:00"


def llm_json(**fields: object) -> LlmResponse:
    return LlmResponse(content=json.dumps(fields))


async def test_llm_fallback_resolves_unparsed_window_and_topics() -> None:
    llm = FakeLlm(
        chat=[
            llm_json(
                start="2026-10-30T20:00:00+05:30",
                end="2026-10-30T22:00:00+05:30",
                topics=["network"],
                relative_to_previous=False,
            )
        ]
    )
    result = await make(llm).extract("what happened between the two reboots?")
    assert result.window is not None
    assert (local(result.window.start), local(result.window.end)) == ("10-30 20:00", "10-30 22:00")
    assert result.topics == [Topic.NETWORK]
    assert llm.chat_calls[0]["schema"] is not None


async def test_llm_fallback_retries_once_on_invalid_json() -> None:
    llm = FakeLlm(
        chat=[
            LlmResponse(content="not json"),
            llm_json(
                start="2026-10-30T20:00:00+05:30",
                end="2026-10-30T22:00:00+05:30",
                topics=["all"],
                relative_to_previous=False,
            ),
        ]
    )
    result = await make(llm).extract("what happened between the two reboots?")
    assert result.window is not None
    assert len(llm.chat_calls) == 2
    assert result.topics == list(REAL_TOPICS)


async def test_llm_invalid_twice_uses_defaults() -> None:
    llm = FakeLlm(chat=[LlmResponse(content="{"), LlmResponse(content='{"start": "x"}')])
    result = await make(llm).extract("what happened between the two reboots?")
    assert result.window is not None
    assert result.window.note.startswith("assumed: no time given")
    assert len(llm.chat_calls) == 2


async def test_llm_down_uses_defaults() -> None:
    llm = FakeLlm(chat=[LlmUnavailableError()])
    result = await make(llm).extract("what happened between the two reboots?")
    assert result.window is not None
    assert result.window.assumed


async def test_llm_naive_timestamps_use_local_timezone() -> None:
    llm = FakeLlm(
        chat=[
            llm_json(
                start="2026-10-30T20:00:00",
                end="2026-10-30T21:00:00",
                topics=[],
                relative_to_previous=False,
            )
        ]
    )
    result = await make(llm).extract("what happened between the two reboots?")
    assert result.window is not None
    assert local(result.window.start) == "10-30 20:00"


async def test_llm_relative_to_previous_with_bad_window_reuses_previous() -> None:
    llm = FakeLlm(
        chat=[
            llm_json(
                start="2026-10-30T22:00:00+05:30",
                end="2026-10-30T22:00:00+05:30",
                topics=["disk"],
                relative_to_previous=True,
            )
        ]
    )
    result = await make(llm).extract("what about around then, between those?", previous_state())
    assert result.window is not None
    assert local(result.window.start) == "10-31 02:30"


async def test_llm_not_called_without_temporal_hint() -> None:
    llm = FakeLlm()
    result = await make(llm).extract("Why is it slow?")
    assert result.window is not None
    assert llm.chat_calls == []


class FakeWindowModel:
    def __init__(self, guess: WindowGuess | None) -> None:
        self.result = guess
        self.calls: list[str] = []

    async def guess(
        self,
        question: str,
        now: datetime,
        timezone: str,
        previous_window: tuple[datetime, datetime] | None,
    ) -> WindowGuess | None:
        self.calls.append(question)
        return self.result


async def test_window_model_resolves_phrase_the_rules_cannot() -> None:
    guess = WindowGuess(
        "2026-10-30T13:00:00+05:30", "2026-10-30T14:00:00+05:30", ["network"], False
    )
    model = FakeWindowModel(guess)
    extractor = TimeExtractor(Settings(timezone="Asia/Kolkata"), None, fixed_clock, model)
    result = await extractor.extract("how was the network since the deploy")
    assert model.calls
    assert result.window is not None
    assert local(result.window.start) == "10-30 13:00"
    assert result.topics == [Topic.NETWORK]


async def test_window_model_failure_falls_back_to_default() -> None:
    model = FakeWindowModel(None)
    extractor = TimeExtractor(Settings(timezone="Asia/Kolkata"), None, fixed_clock, model)
    result = await extractor.extract("what happened earlier tonight maybe")
    assert result.window is not None
    assert result.window.assumed


async def test_window_model_unusable_window_is_retried_then_defaulted() -> None:
    model = FakeWindowModel(WindowGuess("garbage", "worse"))
    extractor = TimeExtractor(Settings(timezone="Asia/Kolkata"), None, fixed_clock, model)
    result = await extractor.extract("what happened since the incident")
    assert len(model.calls) == 2
    assert result.window is not None
    assert result.window.assumed


@pytest.mark.parametrize("question", ["cpu status from the last one month", "past 2 months usage"])
async def test_months_are_cut_to_the_stored_history_not_rejected(question: str) -> None:
    result = await make().extract(question)
    assert result.window is not None
    assert result.window.end - result.window.start == timedelta(days=14)
    assert "only stores the past 14 days" in result.window.note
