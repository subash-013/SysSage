"""Repository for chat.db (sessions and messages)."""

from __future__ import annotations

import json
import logging
import sqlite3
import time
import uuid
from typing import Any

from app.db.sqlite import ChatDb
from app.domain.models import ChatMessage, ChatSession, SessionState

logger = logging.getLogger(__name__)


def _now_ms() -> int:
    return int(time.time() * 1000)


def _session(row: sqlite3.Row, default_tz: str) -> ChatSession:
    try:
        state_obj = json.loads(row["state_json"])
    except json.JSONDecodeError as exc:
        logger.warning(
            "invalid stored session state",
            extra={"session_id": row["id"], "error": str(exc)},
        )
        state_obj = {}
    return ChatSession(
        id=row["id"],
        title=row["title"],
        created_at=row["created_at"],
        last_active=row["last_active"],
        state=SessionState.from_json_obj(
            state_obj if isinstance(state_obj, dict) else {}, default_tz
        ),
    )


def _message(row: sqlite3.Row) -> ChatMessage:
    meta: dict[str, Any] | None = None
    if row["meta_json"]:
        try:
            parsed = json.loads(row["meta_json"])
            meta = parsed if isinstance(parsed, dict) else None
        except json.JSONDecodeError as exc:
            logger.warning(
                "invalid stored message metadata",
                extra={"message_id": row["id"], "error": str(exc)},
            )
            meta = None
    return ChatMessage(
        id=row["id"],
        session_id=row["session_id"],
        role=row["role"],
        content=row["content"],
        ts=row["ts"],
        meta=meta,
    )


class ChatRepo:
    def __init__(self, db: ChatDb, default_tz: str = "Asia/Kolkata") -> None:
        self._db = db
        self._tz = default_tz

    async def create_session(self) -> ChatSession:
        sid = str(uuid.uuid4())
        now = _now_ms()
        state = SessionState(timezone=self._tz)

        def op(conn: sqlite3.Connection) -> None:
            conn.execute(
                "INSERT INTO chat_sessions(id, title, created_at, last_active, state_json) "
                "VALUES (?, 'New chat', ?, ?, ?)",
                (sid, now, now, json.dumps(state.to_json_obj())),
            )

        await self._db.run(op)
        return ChatSession(id=sid, title="New chat", created_at=now, last_active=now, state=state)

    async def list_sessions(self, limit: int = 50) -> list[ChatSession]:
        def op(conn: sqlite3.Connection) -> list[sqlite3.Row]:
            return conn.execute(
                "SELECT * FROM chat_sessions ORDER BY last_active DESC, created_at DESC LIMIT ?",
                (limit,),
            ).fetchall()

        return [_session(row, self._tz) for row in await self._db.run(op)]

    async def get_session(self, session_id: str) -> ChatSession | None:
        def op(conn: sqlite3.Connection) -> sqlite3.Row | None:
            row: sqlite3.Row | None = conn.execute(
                "SELECT * FROM chat_sessions WHERE id = ?", (session_id,)
            ).fetchone()
            return row

        row = await self._db.run(op)
        return _session(row, self._tz) if row else None

    async def add_message(
        self, session_id: str, role: str, content: str, meta: dict[str, Any] | None = None
    ) -> ChatMessage:
        ts = _now_ms()

        def op(conn: sqlite3.Connection) -> int:
            cur = conn.execute(
                "INSERT INTO chat_messages(session_id, role, content, ts, meta_json) "
                "VALUES (?, ?, ?, ?, ?)",
                (session_id, role, content, ts, json.dumps(meta) if meta is not None else None),
            )
            return int(cur.lastrowid or 0)

        mid = await self._db.run(op)
        return ChatMessage(
            id=mid, session_id=session_id, role=role, content=content, ts=ts, meta=meta
        )

    async def list_messages(self, session_id: str) -> list[ChatMessage]:
        def op(conn: sqlite3.Connection) -> list[sqlite3.Row]:
            return conn.execute(
                "SELECT * FROM chat_messages WHERE session_id = ? ORDER BY id", (session_id,)
            ).fetchall()

        return [_message(row) for row in await self._db.run(op)]

    async def recent_messages(self, session_id: str, limit: int) -> list[ChatMessage]:
        if limit <= 0:
            return []

        def op(conn: sqlite3.Connection) -> list[sqlite3.Row]:
            return conn.execute(
                "SELECT * FROM chat_messages WHERE session_id = ? ORDER BY id DESC LIMIT ?",
                (session_id, limit),
            ).fetchall()

        return [_message(row) for row in reversed(await self._db.run(op))]

    async def count_messages(self, session_id: str) -> int:
        def op(conn: sqlite3.Connection) -> int:
            return int(
                conn.execute(
                    "SELECT COUNT(*) FROM chat_messages WHERE session_id = ?", (session_id,)
                ).fetchone()[0]
            )

        return await self._db.run(op)

    async def finish_turn(
        self,
        session_id: str,
        answer: str,
        meta: dict[str, Any],
        state: SessionState,
        title: str | None,
    ) -> ChatMessage:
        """Atomically store the assistant message and update session state/title/activity."""
        ts = _now_ms()

        def op(conn: sqlite3.Connection) -> int:
            cur = conn.execute(
                "INSERT INTO chat_messages(session_id, role, content, ts, meta_json) "
                "VALUES (?, 'assistant', ?, ?, ?)",
                (session_id, answer, ts, json.dumps(meta)),
            )
            if title is not None:
                conn.execute("UPDATE chat_sessions SET title = ? WHERE id = ?", (title, session_id))
            conn.execute(
                "UPDATE chat_sessions SET last_active = ?, state_json = ? WHERE id = ?",
                (ts, json.dumps(state.to_json_obj()), session_id),
            )
            return int(cur.lastrowid or 0)

        mid = await self._db.run(op)
        return ChatMessage(
            id=mid, session_id=session_id, role="assistant", content=answer, ts=ts, meta=meta
        )

    async def touch(self, session_id: str, title: str | None = None) -> None:
        ts = _now_ms()

        def op(conn: sqlite3.Connection) -> None:
            conn.execute("UPDATE chat_sessions SET last_active = ? WHERE id = ?", (ts, session_id))
            if title is not None:
                conn.execute("UPDATE chat_sessions SET title = ? WHERE id = ?", (title, session_id))

        await self._db.run(op)

    async def rename_session(self, session_id: str, title: str) -> bool:
        """Set the title without touching ``last_active`` (renaming must not reorder the list)."""

        def op(conn: sqlite3.Connection) -> bool:
            cur = conn.execute(
                "UPDATE chat_sessions SET title = ? WHERE id = ?", (title, session_id)
            )
            return cur.rowcount > 0

        return bool(await self._db.run(op))

    async def delete_session(self, session_id: str) -> bool:
        """Delete a session; its messages go with it (ON DELETE CASCADE)."""

        def op(conn: sqlite3.Connection) -> bool:
            cur = conn.execute("DELETE FROM chat_sessions WHERE id = ?", (session_id,))
            return cur.rowcount > 0

        return bool(await self._db.run(op))
