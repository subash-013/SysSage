"""Chat and health API schemas."""

from __future__ import annotations

from pydantic import BaseModel, Field


class ChatRequest(BaseModel):
    message: str = Field(min_length=1)


class HealthOut(BaseModel):
    status: str
    events_db: str
    last_metric_ts: int | None
    ollama: str
    server_time: (
        int  # epoch seconds; lets clients measure data age without trusting their own clock
    )
