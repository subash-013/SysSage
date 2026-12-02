"""Session and message API schemas."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

from app.domain.models import ChatMessage, ChatSession

MAX_TITLE_CHARS = 100


class RenameRequest(BaseModel):
    title: str = Field(min_length=1, max_length=MAX_TITLE_CHARS)


class SessionOut(BaseModel):
    id: str
    title: str
    created_at: int
    last_active: int

    @classmethod
    def from_domain(cls, session: ChatSession) -> SessionOut:
        return cls(
            id=session.id,
            title=session.title,
            created_at=session.created_at,
            last_active=session.last_active,
        )


class MessageOut(BaseModel):
    id: int
    role: str
    content: str
    ts: int
    meta: dict[str, Any] | None = None

    @classmethod
    def from_domain(cls, message: ChatMessage) -> MessageOut:
        return cls(
            id=message.id,
            role=message.role,
            content=message.content,
            ts=message.ts,
            meta=message.meta,
        )
