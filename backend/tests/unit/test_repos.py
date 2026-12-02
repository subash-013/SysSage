from __future__ import annotations

import asyncio
import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest

import app.db.sqlite as sqlite_module
from app.db.chat_repo import ChatRepo
from app.db.events_repo import EventsRepo, parse_process_list
from app.db.sqlite import ChatDb, EventsDb
from app.domain.models import SessionState
from app.errors import DbUnavailableError, StartupError


@pytest.fixture
def chat_db(tmp_path: Path) -> Iterator[ChatDb]:
    db = ChatDb(str(tmp_path / "sub" / "chat.db"))
    yield db
    db.close()


@pytest.fixture
def chat_repo(chat_db: ChatDb) -> ChatRepo:
    return ChatRepo(chat_db)


# ---------------------------------------------------------------- chat repo


async def test_chat_db_created_with_migration_and_wal(chat_db: ChatDb, tmp_path: Path) -> None:
    def op(conn: sqlite3.Connection) -> tuple[str, int, list[str]]:
        mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        tables = [
            table_row[0]
            for table_row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        ]
        return mode, version, tables

    mode, version, tables = await chat_db.run(op)
    assert mode == "wal" and version == 1
    assert {"chat_sessions", "chat_messages"} <= set(tables)
    ChatDb(str(tmp_path / "sub" / "chat.db")).close()  # reopening is idempotent


def test_chat_migration_failure_rolls_back_schema(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    migrations = tmp_path / "migrations"
    migrations.mkdir()
    (migrations / "001_broken.sql").write_text(
        "CREATE TABLE partial(value TEXT);\nINSERT INTO missing VALUES (1);"
    )
    monkeypatch.setattr(sqlite_module, "_MIGRATIONS_DIR", migrations)
    path = tmp_path / "chat.db"
    with pytest.raises(StartupError, match=r"001_broken\.sql"):
        ChatDb(str(path))
    with sqlite3.connect(path) as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 0
        tables = connection.execute(
            "SELECT name FROM sqlite_master WHERE name='partial'"
        ).fetchall()
        assert tables == []


def test_chat_newer_schema_is_not_downgraded(tmp_path: Path) -> None:
    path = tmp_path / "chat.db"
    with sqlite3.connect(path) as connection:
        connection.execute("PRAGMA user_version=999")
    with pytest.raises(StartupError, match="schema version 999"):
        ChatDb(str(path))


async def test_session_lifecycle(chat_repo: ChatRepo) -> None:
    s1 = await chat_repo.create_session()
    s2 = await chat_repo.create_session()
    assert s1.title == "New chat" and s1.state.timezone == "Asia/Kolkata"
    assert len(s1.id) == 36

    await asyncio.sleep(0.01)
    await chat_repo.touch(s1.id, title="Renamed")
    listed = await chat_repo.list_sessions()
    assert [session.id for session in listed] == [s1.id, s2.id]  # most recently active first
    assert listed[0].title == "Renamed"
    assert len(await chat_repo.list_sessions(limit=1)) == 1

    assert (await chat_repo.get_session(s2.id)) is not None
    assert (await chat_repo.get_session("missing")) is None


async def test_messages_and_recent_window(chat_repo: ChatRepo) -> None:
    session = await chat_repo.create_session()
    for i in range(5):
        await chat_repo.add_message(session.id, "user" if i % 2 == 0 else "assistant", f"m{i}")
    msgs = await chat_repo.list_messages(session.id)
    assert [message.content for message in msgs] == ["m0", "m1", "m2", "m3", "m4"]
    assert [message.content for message in await chat_repo.recent_messages(session.id, 3)] == [
        "m2",
        "m3",
        "m4",
    ]
    assert await chat_repo.recent_messages(session.id, 0) == []
    assert await chat_repo.count_messages(session.id) == 5


async def test_finish_turn_updates_state_atomically(chat_repo: ChatRepo) -> None:
    session = await chat_repo.create_session()
    await chat_repo.add_message(session.id, "user", "hi")
    state = SessionState(
        last_window=(1000, 2000), last_topics=["cpu"], last_event_ids=[1, 2], timezone="UTC"
    )
    meta = {
        "window": {"start": "a", "end": "b", "assumed": True},
        "topics": ["cpu"],
        "event_ids": [1],
    }
    msg = await chat_repo.finish_turn(session.id, "answer", meta, state, title="Hello title")
    assert msg.role == "assistant" and msg.meta == meta

    loaded = await chat_repo.get_session(session.id)
    assert loaded is not None
    assert loaded.title == "Hello title"
    assert loaded.state == state
    assert loaded.last_active >= session.last_active
    stored = (await chat_repo.list_messages(session.id))[-1]
    assert stored.meta == meta and stored.content == "answer"


async def test_unknown_session_message_violates_fk_and_rolls_back(chat_repo: ChatRepo) -> None:
    with pytest.raises(DbUnavailableError):
        await chat_repo.add_message("nope", "user", "x")


async def test_corrupt_state_and_meta_are_tolerated(chat_repo: ChatRepo, chat_db: ChatDb) -> None:
    session = await chat_repo.create_session()
    message = await chat_repo.add_message(session.id, "user", "x")

    def op(conn: sqlite3.Connection) -> None:
        conn.execute("UPDATE chat_sessions SET state_json='{bad'")
        conn.execute("UPDATE chat_messages SET meta_json='[1]' WHERE id=?", (message.id,))

    await chat_db.run(op)
    loaded = await chat_repo.get_session(session.id)
    assert loaded is not None and loaded.state.last_window is None
    assert (await chat_repo.list_messages(session.id))[0].meta is None

    def op2(conn: sqlite3.Connection) -> None:
        conn.execute("UPDATE chat_messages SET meta_json='{bad'")

    await chat_db.run(op2)
    assert (await chat_repo.list_messages(session.id))[0].meta is None


def test_session_state_roundtrip_and_defaults() -> None:
    state = SessionState(last_window=(1, 2), last_topics=["disk"], last_event_ids=[3])
    assert SessionState.from_json_obj(state.to_json_obj()) == state
    empty = SessionState.from_json_obj({})
    assert empty.last_window is None and empty.last_topics == []
    assert SessionState.from_json_obj({"last_window": {"start": "x"}}).last_window is None


# --------------------------------------------------------------- events repo


async def test_events_db_is_query_only(events_db_path: Path) -> None:
    db = EventsDb(str(events_db_path))
    db.select_sync("SELECT 1")  # opens the connection
    conn = db._conn
    assert conn is not None
    assert conn.execute("PRAGMA query_only").fetchone()[0] == 1
    with pytest.raises(sqlite3.OperationalError, match="readonly"):
        conn.execute("DELETE FROM events")
    with pytest.raises(sqlite3.OperationalError, match="readonly"):
        conn.execute("INSERT INTO inventory(key, value) VALUES ('a', 'b')")
    db.close()
    check = sqlite3.connect(events_db_path)
    assert check.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 10
    check.close()


@pytest.mark.parametrize(
    "sql",
    [
        "DELETE FROM events",
        "UPDATE events SET message='x'",
        "INSERT INTO inventory VALUES ('a','b')",
        "DROP TABLE events",
        "PRAGMA query_only=OFF",
        "  ATTACH DATABASE 'x.db' AS x",
        "",
    ],
)
async def test_events_db_rejects_non_select(events_db: EventsDb, sql: str) -> None:
    with pytest.raises(ValueError, match="only SELECT"):
        await events_db.select(sql)


async def test_events_db_blocks_multi_statement_injection(events_db: EventsDb) -> None:
    with pytest.raises(DbUnavailableError):
        events_db.select_sync("SELECT 1; DELETE FROM events")
    rows = await events_db.select("SELECT COUNT(*) AS n FROM events")
    assert rows[0]["n"] == 10


async def test_events_db_missing_file_is_not_created(tmp_path: Path) -> None:
    path = tmp_path / "later.db"
    db = EventsDb(str(path))
    with pytest.raises(DbUnavailableError):
        await db.select("SELECT 1")
    assert not path.exists()
    repo = EventsRepo(db)
    assert await repo.is_available() is False
    assert await repo.status() == "missing"
    assert await repo.last_metric_ts() is None


async def test_events_db_picks_up_file_created_later(tmp_path: Path, events_db_path: Path) -> None:
    path = tmp_path / "later.db"
    repo = EventsRepo(EventsDb(str(path)))
    assert await repo.status() == "missing"
    path.write_bytes(events_db_path.read_bytes())
    assert await repo.status() == "ok"
    assert await repo.last_metric_ts() == 1793394000 + 59 * 60


async def test_events_db_garbage_file_reports_error(tmp_path: Path) -> None:
    path = tmp_path / "garbage.db"
    path.write_bytes(b"this is not sqlite" * 100)
    repo = EventsRepo(EventsDb(str(path)))
    assert await repo.status() == "error"
    assert await repo.is_available() is False


async def test_empty_events_db_is_missing_tables(tmp_path: Path) -> None:
    path = tmp_path / "empty.db"
    sqlite3.connect(path).close()
    repo = EventsRepo(EventsDb(str(path)))
    assert await repo.status() == "missing"


async def test_repo_rejects_non_whitelisted_columns(events_repo: EventsRepo) -> None:
    with pytest.raises(ValueError, match="unknown metric columns"):
        await events_repo.metric_rows(0, 10, ["cpu_pct_max; DROP TABLE events"])


async def test_repo_queries(events_repo: EventsRepo) -> None:
    start, end = 1793394000000, 1793397600000
    evs = await events_repo.query_events(start, end, topics=["security"], by_severity=False)
    assert [event.id for event in evs] == [4402, 4410]
    assert await events_repo.count_events(start, end, severities=["critical"]) == 1
    assert (await events_repo.get_event(4412)) is not None
    assert (await events_repo.get_event(1)) is None
    assert await events_repo.top_processes_at(1) is None
    assert await events_repo.metric_rows(1793394000, 1793394120, []) == [
        {"ts_minute": 1793394000},
        {"ts_minute": 1793394060},
    ]


def test_parse_process_list() -> None:
    assert parse_process_list(None) == []
    assert parse_process_list("{bad") == []
    assert parse_process_list('{"a": 1}') == []
    assert parse_process_list('[{"pid": 1}, 3]') == [{"pid": 1}]


def test_chat_db_startup_failures_name_the_path_and_the_setting(tmp_path: Path) -> None:
    blocker = tmp_path / "blocker"
    blocker.write_text("a file, not a directory")
    with pytest.raises(StartupError, match=r"Cannot open the chat database at .*chat_db_path"):
        ChatDb(str(blocker / "chat.db"))


def test_chat_db_migration_failure_is_reported_and_rolled_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    migrations = tmp_path / "migrations"
    migrations.mkdir()
    (migrations / "001_broken.sql").write_text("CREATE TABLE ok (id INTEGER); NOT VALID SQL;")
    monkeypatch.setattr("app.db.sqlite._MIGRATIONS_DIR", migrations)
    with pytest.raises(StartupError, match=r"migration '001_broken.sql' failed"):
        ChatDb(str(tmp_path / "chat.db"))
