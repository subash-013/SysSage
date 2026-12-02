from __future__ import annotations

import sqlite3
from collections.abc import AsyncIterator, Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from app.config import Settings
from app.db.events_repo import EventsRepo
from app.db.sqlite import EventsDb
from app.llm.schemas import LlmChunk, LlmMessage, LlmResponse, ToolCall, ToolSpec

FIXTURE_SQL = Path(__file__).parent / "fixtures" / "events_fixture.sql"
NOW = datetime(2026, 10, 30, 22, 30, tzinfo=UTC)  # 04:00 IST on 2026-10-31
WINDOW_START_MS = 1793394000000  # 2026-10-30T21:00:00Z (02:30 IST)
WINDOW_END_MS = WINDOW_START_MS + 3_600_000


def fixed_clock() -> datetime:
    return NOW


def build_events_db(path: Path) -> Path:
    conn = sqlite3.connect(path)
    conn.executescript(FIXTURE_SQL.read_text(encoding="utf-8"))
    conn.commit()
    conn.close()
    return path


class FakeLlm:
    """Scripted LlmClient. Items may be responses/chunk lists or exceptions to raise."""

    def __init__(
        self,
        chat: list[LlmResponse | Exception] | None = None,
        stream: list[list[LlmChunk] | Exception] | None = None,
    ) -> None:
        self.chat_script = list(chat or [])
        self.stream_script = list(stream or [])
        self.chat_calls: list[dict[str, Any]] = []
        self.stream_calls: list[dict[str, Any]] = []
        self.health_value = "ok"

    async def chat(
        self,
        messages: list[LlmMessage],
        *,
        tools: list[ToolSpec] | None = None,
        json_schema: dict[str, Any] | None = None,
        temperature: float | None = None,
    ) -> LlmResponse:
        self.chat_calls.append({"messages": messages, "tools": tools, "schema": json_schema})
        if not self.chat_script:
            raise AssertionError("unexpected chat() call")
        scripted_reply = self.chat_script.pop(0)
        if isinstance(scripted_reply, Exception):
            raise scripted_reply
        return scripted_reply

    async def chat_stream(
        self, messages: list[LlmMessage], *, tools: list[ToolSpec] | None = None
    ) -> AsyncIterator[LlmChunk]:
        self.stream_calls.append(
            {"messages": [dict(message) for message in messages], "tools": tools}
        )
        if not self.stream_script:
            raise AssertionError("unexpected chat_stream() call")
        scripted = self.stream_script.pop(0)
        if isinstance(scripted, Exception):
            raise scripted
        for chunk in scripted:
            yield chunk

    async def health(self) -> str:
        return self.health_value


def text_chunks(*parts: str) -> list[LlmChunk]:
    return [LlmChunk(text=part) for part in parts]


def tool_chunk(name: str, **arguments: Any) -> list[LlmChunk]:
    return [LlmChunk(tool_calls=(ToolCall(name=name, arguments=arguments),))]


@pytest.fixture
def events_db_path(tmp_path: Path) -> Path:
    return build_events_db(tmp_path / "events.db")


@pytest.fixture
def settings(tmp_path: Path, events_db_path: Path) -> Settings:
    return Settings(
        events_db_path=str(events_db_path),
        chat_db_path=str(tmp_path / "chat.db"),
        timezone="Asia/Kolkata",
        heartbeat_s=0.05,
    )


@pytest.fixture
def events_db(events_db_path: Path) -> Iterator[EventsDb]:
    db = EventsDb(str(events_db_path))
    yield db
    db.close()


@pytest.fixture
def events_repo(events_db: EventsDb) -> EventsRepo:
    return EventsRepo(events_db)


@pytest.fixture
def clock() -> Callable[[], datetime]:
    return fixed_clock
