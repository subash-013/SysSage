"""Session use cases: create, list, load messages."""

from __future__ import annotations

from app.db.chat_repo import ChatRepo
from app.domain.models import ChatMessage, ChatSession
from app.errors import AppValidationError, SessionNotFoundError


class SessionService:
    def __init__(self, repo: ChatRepo) -> None:
        self._repo = repo

    async def create(self) -> ChatSession:
        return await self._repo.create_session()

    async def list_sessions(self, limit: int = 50) -> list[ChatSession]:
        return await self._repo.list_sessions(limit)

    async def require(self, session_id: str) -> ChatSession:
        session = await self._repo.get_session(session_id)
        if session is None:
            raise SessionNotFoundError()
        return session

    async def messages(self, session_id: str) -> list[ChatMessage]:
        await self.require(session_id)
        return await self._repo.list_messages(session_id)

    async def rename(self, session_id: str, title: str) -> ChatSession:
        clean = " ".join(title.split())
        if not clean:
            raise AppValidationError("The conversation name must not be empty.")
        if not await self._repo.rename_session(session_id, clean):
            raise SessionNotFoundError()
        return await self.require(session_id)

    async def delete(self, session_id: str) -> None:
        if not await self._repo.delete_session(session_id):
            raise SessionNotFoundError()
