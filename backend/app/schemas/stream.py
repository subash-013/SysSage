"""SSE stream events (SPEC 10.9)."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from pydantic import BaseModel


class StatusPayload(BaseModel):
    stage: str
    message: str


class WindowPayload(BaseModel):
    start: str
    end: str
    assumed: bool


class MetaPayload(BaseModel):
    window: WindowPayload
    topics: list[str]


class TokenPayload(BaseModel):
    text: str


class DonePayload(BaseModel):
    message_id: int
    event_ids: list[int]


class ErrorPayload(BaseModel):
    code: str
    message: str


@dataclass(frozen=True)
class StreamEvent:
    event: str
    payload: dict[str, Any]

    @property
    def terminal(self) -> bool:
        return self.event in {"done", "error"}

    def encode(self) -> str:
        return f"event: {self.event}\ndata: {json.dumps(self.payload, ensure_ascii=False)}\n\n"


def status_event(stage: str, message: str) -> StreamEvent:
    return StreamEvent("status", StatusPayload(stage=stage, message=message).model_dump())


def meta_event(start: datetime, end: datetime, assumed: bool, topics: list[str]) -> StreamEvent:
    window = WindowPayload(start=start.isoformat(), end=end.isoformat(), assumed=assumed)
    return StreamEvent("meta", MetaPayload(window=window, topics=topics).model_dump())


def token_event(text: str) -> StreamEvent:
    return StreamEvent("token", TokenPayload(text=text).model_dump())


def reset_event() -> StreamEvent:
    """Tell the client to discard the text streamed so far in this answer."""
    return StreamEvent("reset", {})


def done_event(message_id: int, event_ids: list[int]) -> StreamEvent:
    return StreamEvent("done", DonePayload(message_id=message_id, event_ids=event_ids).model_dump())


def error_event(code: str, message: str) -> StreamEvent:
    return StreamEvent("error", ErrorPayload(code=code, message=message).model_dump())


PING_FRAME = ": ping\n\n"
