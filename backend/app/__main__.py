"""Command line entry point: ``python -m app serve | init-db | check-config``."""

from __future__ import annotations

import argparse
import logging
import sys

import uvicorn

from app.config import Settings, load_settings
from app.db.sqlite import ChatDb, EventsDb
from app.errors import DbUnavailableError, StartupError
from app.main import configure_logging, create_app

logger = logging.getLogger("app.startup")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m app", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    serve_parser = commands.add_parser("serve", help="run the API and the built web UI")
    serve_parser.add_argument(
        "--component", default="backend", help="log file name without .log (default: backend)"
    )
    serve_parser.add_argument("--port", type=int, help="override [server] backend_port")
    serve_parser.add_argument("--events-db", help="override [database] events_db_path")
    serve_parser.add_argument("--chat-db", help="override [database] chat_db_path")
    commands.add_parser("init-db", help="create the chat database and apply its migrations")
    commands.add_parser("check-config", help="validate config.toml and exit")
    return parser


def with_overrides(settings: Settings, arguments: argparse.Namespace) -> Settings:
    """Apply explicit command-line overrides to the configured settings."""
    overrides: dict[str, object] = {}
    if arguments.port is not None:
        overrides["bind_port"] = arguments.port
    if arguments.events_db:
        overrides["events_db_path"] = arguments.events_db
    if arguments.chat_db:
        overrides["chat_db_path"] = arguments.chat_db
    return Settings.model_validate({**settings.model_dump(), **overrides})


def serve(settings: Settings) -> None:
    """Run the API (and the built web UI) until the process is stopped."""
    app = create_app(settings)
    uvicorn.run(
        app, host=settings.bind_host, port=settings.bind_port, log_config=None, access_log=True
    )


def events_schema_version(settings: Settings) -> str | None:
    """Schema version of the daemon-owned events database, ``None`` while it does not exist."""
    events_db = EventsDb(settings.events_db_path)
    try:
        rows = events_db.select_sync("SELECT value FROM schema_meta WHERE key = 'schema_version'")
    except DbUnavailableError:
        return None
    finally:
        events_db.close()
    return str(rows[0]["value"]) if rows else None


def init_database(settings: Settings) -> None:
    """Create the chat database and apply its migrations; safe to repeat, never drops data."""
    ChatDb(settings.chat_db_path).close()
    logger.info("chat database is ready", extra={"path": settings.chat_db_path})
    schema_version = events_schema_version(settings)
    if schema_version is None:
        logger.warning(
            "events database is not available yet; the daemon creates it",
            extra={"path": settings.events_db_path},
        )
    else:
        logger.info(
            "events database is ready",
            extra={"path": settings.events_db_path, "schema_version": schema_version},
        )


def main(argv: list[str]) -> int:
    arguments = build_parser().parse_args(argv)
    logging_ready = False
    try:
        settings = load_settings()
        if arguments.command == "check-config":
            return 0
        if arguments.command == "serve":
            settings = with_overrides(settings, arguments)
        configure_logging(settings, getattr(arguments, "component", "backend"))
        logging_ready = True
        if arguments.command == "init-db":
            init_database(settings)
        else:
            serve(settings)
    except StartupError as exc:
        if logging_ready:
            logger.critical("startup failed: %s", exc)
        else:
            print(f"FATAL: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
