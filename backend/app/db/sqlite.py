"""Thin SQLite wrappers. All blocking calls are dispatched with ``asyncio.to_thread``."""

from __future__ import annotations

import asyncio
import logging
import re
import sqlite3
import threading
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, TypeVar
from urllib.parse import quote

from app.errors import DbUnavailableError, StartupError

logger = logging.getLogger(__name__)

T = TypeVar("T")
Params = Sequence[Any]

_MIGRATIONS_DIR = Path(__file__).parent / "migrations"
_SELECT_ONLY = re.compile(r"^\s*(select|with)\b", re.IGNORECASE)


class EventsDb:
    """Read-only (``query_only``) access to the daemon's events.db.

    The file is never created: if it does not exist yet (daemon not started) calls raise
    :class:`DbUnavailableError` and a later call retries opening it.
    """

    def __init__(self, path: str) -> None:
        self._path = path
        self._conn: sqlite3.Connection | None = None
        self._lock = threading.Lock()

    @property
    def path(self) -> str:
        return self._path

    def _ensure(self) -> sqlite3.Connection:
        if self._conn is not None:
            return self._conn
        if not Path(self._path).is_file():
            raise DbUnavailableError("The events database does not exist yet.")
        try:
            conn = sqlite3.connect(
                f"file:{quote(self._path)}?mode=ro", uri=True, check_same_thread=False, timeout=5.0
            )
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA query_only=ON")
            conn.execute("PRAGMA busy_timeout=5000")
        except sqlite3.Error as exc:
            logger.warning("cannot open events db", extra={"error": str(exc)})
            raise DbUnavailableError("The events database could not be opened.") from exc
        self._conn = conn
        return conn

    def select_sync(self, sql: str, params: Params = ()) -> list[sqlite3.Row]:
        if not _SELECT_ONLY.match(sql):
            raise ValueError("only SELECT statements are allowed on events.db")
        with self._lock:
            conn = self._ensure()
            try:
                return conn.execute(sql, tuple(params)).fetchall()
            except sqlite3.DatabaseError as exc:
                if "no such table" in str(exc):
                    raise DbUnavailableError("The events database has no data yet.") from exc
                logger.error("events db query failed", extra={"error": str(exc), "sql": sql[:120]})
                raise DbUnavailableError("The events database could not be read.") from exc

    async def select(self, sql: str, params: Params = ()) -> list[sqlite3.Row]:
        return await asyncio.to_thread(self.select_sync, sql, params)

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None


class ChatDb:
    """Read/write chat.db (WAL) with the bundled migrations applied on open."""

    def __init__(self, path: str) -> None:
        self._path = path
        self._lock = threading.Lock()
        try:
            Path(path).parent.mkdir(parents=True, exist_ok=True)
            self._conn = sqlite3.connect(path, check_same_thread=False, timeout=5.0)
            self._conn.row_factory = sqlite3.Row
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA busy_timeout=5000")
            self._conn.execute("PRAGMA foreign_keys=ON")
        except (OSError, sqlite3.Error) as exc:
            raise StartupError(
                f"Cannot open the chat database at '{path}': {exc}. "
                "Check [database] chat_db_path in config.toml and the directory permissions."
            ) from exc
        self._migrate()

    def _migrate(self) -> None:
        migration = "schema version check"
        try:
            current = int(self._conn.execute("PRAGMA user_version").fetchone()[0])
            scripts = sorted(_MIGRATIONS_DIR.glob("*.sql"))
            if not scripts:
                raise StartupError("No bundled chat database migrations were found.")
            latest = int(scripts[-1].name.split("_", 1)[0])
            if current > latest:
                raise StartupError(
                    f"Chat database '{self._path}' has schema version {current}, "
                    f"but this application only supports version {latest}."
                )
            for script in scripts:
                version = int(script.name.split("_", 1)[0])
                if version <= current:
                    continue
                migration = script.name
                self._conn.executescript(
                    "BEGIN IMMEDIATE;\n"
                    + script.read_text(encoding="utf-8")
                    + f"\nPRAGMA user_version={version};\nCOMMIT;"
                )
                logger.info("applied chat migration", extra={"migration": script.name})
        except (OSError, sqlite3.Error) as exc:
            self._conn.rollback()
            self._conn.close()
            raise StartupError(
                f"Chat database migration '{migration}' failed on '{self._path}': {exc}"
            ) from exc
        except StartupError:
            self._conn.close()
            raise

    def run_sync(self, operation: Callable[[sqlite3.Connection], T]) -> T:
        """Run ``operation`` in a transaction under the connection lock."""
        with self._lock:
            try:
                result = operation(self._conn)
                self._conn.commit()
            except sqlite3.DatabaseError as exc:
                self._conn.rollback()
                logger.error("chat db error", extra={"error": str(exc), "path": self._path})
                raise DbUnavailableError("The chat database could not be used.") from exc
            except Exception:
                self._conn.rollback()
                raise
            return result

    async def run(self, operation: Callable[[sqlite3.Connection], T]) -> T:
        return await asyncio.to_thread(self.run_sync, operation)

    def close(self) -> None:
        with self._lock:
            self._conn.close()
