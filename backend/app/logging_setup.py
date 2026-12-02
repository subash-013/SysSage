"""Structured JSON logging: console plus size-rotated file, with request context and timings."""

from __future__ import annotations

import json
import logging
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path

from app.config_file import LOG_LEVELS
from app.errors import StartupError

request_id_var: ContextVar[str] = ContextVar("request_id", default="-")
session_id_var: ContextVar[str] = ContextVar("session_id", default="-")

_STANDARD_ATTRS = set(logging.LogRecord("", 0, "", 0, "", None, None).__dict__) | {
    "message",
    "asctime",
}
# The unified severity names are WARN and FATAL; Python calls them WARNING and CRITICAL.
_LEVEL_NAMES = {"WARNING": "WARN", "CRITICAL": "FATAL"}
_PYTHON_LEVELS = {"WARN": "WARNING", "FATAL": "CRITICAL"}


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, object] = {
            "ts": datetime.fromtimestamp(record.created, tz=UTC).isoformat(timespec="milliseconds"),
            "level": _LEVEL_NAMES.get(record.levelname, record.levelname),
            "component": record.name,
            "msg": record.getMessage(),
            "request_id": request_id_var.get(),
            "session_id": session_id_var.get(),
        }
        for key, value in record.__dict__.items():
            if key not in _STANDARD_ATTRS and not key.startswith("_"):
                payload[key] = value
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        return json.dumps(payload, default=str)


def _numbered_before_extension(rotated_name: str) -> str:
    """``backend.log.1`` -> ``backend.1.log``, the pattern the daemon and start.sh also use."""
    base, _, number = rotated_name.rpartition(".")
    stem, _, extension = base.rpartition(".")
    return f"{stem}.{number}.{extension}"


def _python_level(level: str) -> int:
    name = level.upper()
    if name not in LOG_LEVELS:
        raise StartupError(f"Unknown log level '{level}'; use one of {', '.join(LOG_LEVELS)}.")
    return logging.getLevelNamesMapping()[_PYTHON_LEVELS.get(name, name)]


def setup_logging(
    level: str = "INFO",
    log_file: Path | None = None,
    max_bytes: int = 10 * 1024 * 1024,
    max_backup_files: int = 5,
) -> None:
    """Send every log record to stdout and, when ``log_file`` is given, to a rotated file."""
    handlers: list[logging.Handler] = [logging.StreamHandler(sys.stdout)]
    if log_file is not None:
        try:
            log_file.parent.mkdir(parents=True, exist_ok=True)
            file_handler = RotatingFileHandler(
                log_file, maxBytes=max_bytes, backupCount=max_backup_files, encoding="utf-8"
            )
            file_handler.namer = _numbered_before_extension
            handlers.append(file_handler)
        except OSError as exc:
            raise StartupError(
                f"Cannot write the log file '{log_file}': {exc}. "
                "Check [logging] directory in config.toml and its permissions."
            ) from exc
    formatter = JsonFormatter()
    for handler in handlers:
        handler.setFormatter(formatter)
    root = logging.getLogger()
    for previous in root.handlers:
        previous.close()
    root.handlers[:] = handlers
    root.setLevel(_python_level(level))


@contextmanager
def log_stage(logger: logging.Logger, stage: str) -> Iterator[None]:
    """Log the wall-clock duration of a pipeline stage."""
    start = time.perf_counter()
    try:
        yield
    finally:
        elapsed_ms = round((time.perf_counter() - start) * 1000, 1)
        logger.info("stage finished", extra={"stage": stage, "elapsed_ms": elapsed_ms})
