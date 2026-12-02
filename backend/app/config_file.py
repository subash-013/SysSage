"""Reads and validates the unified ``config.toml`` using only the standard library.

It runs before any dependency is installed (``start.sh`` calls it as a script), so it must not
import third-party packages. Usage::

    python3 config_file.py validate [CONFIG]       # exit 0 when valid, 1 with a clear message
    python3 config_file.py get SECTION.KEY [CONFIG]
    python3 config_file.py shell [CONFIG]          # CFG_SECTION_KEY=value lines for bootstrap
"""

from __future__ import annotations

import math
import os
import re
import sys
import tomllib
import zoneinfo
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

CONFIG_ENV_VAR = "SYSSAGE_CONFIG"
DEFAULT_CONFIG_PATH = Path(__file__).resolve().parents[2] / "config.toml"

LOG_LEVELS = ("DEBUG", "INFO", "WARN", "ERROR", "FATAL")
_SIZE_PATTERN = re.compile(r"(\d+)\s*(KB|MB|GB)", re.IGNORECASE)
_SIZE_UNIT_BYTES = {"KB": 1024, "MB": 1024**2, "GB": 1024**3}


class ConfigError(Exception):
    """The configuration file is missing, unreadable or contains invalid values."""


@dataclass(frozen=True)
class Field:
    kind: type | tuple[type, ...]
    minimum: float | None = None
    maximum: float | None = None
    choices: tuple[str, ...] | None = None
    required: bool = True


_PORT = Field(int, minimum=1, maximum=65535)
_NONEMPTY_TEXT = Field(str)

# Sections owned by the application. The daemon validates its own tuning sections.
SCHEMA: dict[str, dict[str, Field]] = {
    "application": {
        "environment": Field(str, choices=("production", "development")),
        "timezone": _NONEMPTY_TEXT,
    },
    "server": {
        "backend_host": _NONEMPTY_TEXT,
        "backend_port": _PORT,
        "public_url": _NONEMPTY_TEXT,
        "frontend_mode": Field(str, choices=("built", "dev")),
        "frontend_dev_port": _PORT,
        "frontend_dist_dir": Field(str, required=False),
        "cors_origins": Field(list),
    },
    "database": {
        "events_db_path": _NONEMPTY_TEXT,
        "chat_db_path": _NONEMPTY_TEXT,
        "auto_setup": Field(bool),
    },
    "logging": {
        "level": Field(str, choices=LOG_LEVELS),
        "directory": _NONEMPTY_TEXT,
        "max_file_size": _NONEMPTY_TEXT,
        "max_backup_files": Field(int, minimum=1, maximum=1000),
    },
    "llm": {
        "ollama_host": _NONEMPTY_TEXT,
        "ollama_model": _NONEMPTY_TEXT,
        "ollama_num_ctx": Field(int, minimum=1024),
        "ollama_concurrency": Field(int, minimum=1),
        "timeout_s": Field((int, float), minimum=1),
        "use_dspy": Field(bool),
    },
    "backend": {
        "history_turns_messages": Field(int, minimum=0),
        "max_tool_steps": Field(int, minimum=0),
        "max_message_chars": Field(int, minimum=1),
        "heartbeat_s": Field((int, float), minimum=1),
    },
    "bootstrap": {
        "install_system_packages": Field(bool),
        "tmux_session_name": Field(str, required=False),
    },
    "retention_days": {
        "events": Field(int, minimum=1),
        "metrics": Field(int, minimum=1),
    },
}

# Tables consumed only by the C++ daemon, which reports its own precise errors.
DAEMON_SECTIONS = frozenset({"daemon", "intervals_s", "triggers", "network", "disk", "journal"})

ConfigData = dict[str, dict[str, Any]]

# Values that name files; ``shell`` prints them as absolute paths.
_PATH_KEYS = {
    ("database", "events_db_path"),
    ("database", "chat_db_path"),
    ("logging", "directory"),
    ("server", "frontend_dist_dir"),
}


def parse_size(text: str) -> int:
    """``"10MB"`` -> bytes. Raises ``ConfigError`` for anything but KB, MB or GB."""
    match = _SIZE_PATTERN.fullmatch(text.strip())
    if match is None:
        raise ConfigError(f"'{text}' is not a size; use a number with KB, MB or GB, e.g. 10MB")
    amount = int(match.group(1))
    if not 1 <= amount <= 999_999_999:
        raise ConfigError("size must be between 1 and 999999999 KB, MB or GB")
    return amount * _SIZE_UNIT_BYTES[match.group(2).upper()]


def resolve_config_path(explicit: str | os.PathLike[str] | None = None) -> Path:
    if explicit:
        return Path(explicit)
    return Path(os.environ.get(CONFIG_ENV_VAR) or DEFAULT_CONFIG_PATH)


def _check_value(section: str, key: str, field: Field, value: Any) -> str | None:
    location = f"[{section}] {key}"
    is_bool = isinstance(value, bool)
    expected = field.kind if isinstance(field.kind, tuple) else (field.kind,)
    if (is_bool and bool not in expected) or not isinstance(value, expected):
        names = " or ".join(kind.__name__ for kind in expected)
        return f"{location} must be of type {names}, found {value!r}"
    if isinstance(value, str) and field.choices is None and field.required and not value.strip():
        return f"{location} must not be empty"
    if field.choices is not None and value not in field.choices:
        return f"{location} must be one of {', '.join(field.choices)}, found {value!r}"
    if isinstance(value, int | float) and not is_bool:
        if isinstance(value, float) and not math.isfinite(value):
            return f"{location} must be finite, found {value!r}"
        if field.minimum is not None and value < field.minimum:
            return f"{location} must be at least {field.minimum:g}, found {value!r}"
        if field.maximum is not None and value > field.maximum:
            return f"{location} must be at most {field.maximum:g}, found {value!r}"
    return None


def validate(raw: dict[str, Any]) -> list[str]:
    """Every problem found in the parsed file, in a stable order."""
    problems: list[str] = []
    for section, fields in SCHEMA.items():
        table = raw.get(section)
        if not isinstance(table, dict):
            problems.append(f"section [{section}] is missing")
            continue
        for key in table.keys() - fields.keys():
            problems.append(f"[{section}] has an unknown key '{key}'")
        for key, field in fields.items():
            if key not in table:
                if field.required:
                    problems.append(f"[{section}] {key} is required")
                continue
            if problem := _check_value(section, key, field, table[key]):
                problems.append(problem)
    for section in raw.keys() - SCHEMA.keys() - DAEMON_SECTIONS:
        problems.append(f"unknown section [{section}]")
    for section in DAEMON_SECTIONS & raw.keys():
        if not isinstance(raw[section], dict):
            problems.append(f"section [{section}] must be a table")
    problems.extend(
        _check_relationships(
            {section: table for section, table in raw.items() if isinstance(table, dict)}
        )
    )
    return problems


def _check_relationships(raw: dict[str, Any]) -> list[str]:
    problems: list[str] = []
    logging_table = raw.get("logging", {})
    size = logging_table.get("max_file_size")
    if isinstance(size, str):
        try:
            parse_size(size)
        except ConfigError as exc:
            problems.append(f"[logging] max_file_size: {exc}")
    zone = raw.get("application", {}).get("timezone")
    if isinstance(zone, str) and zone.strip():
        try:
            zoneinfo.ZoneInfo(zone)
        except (zoneinfo.ZoneInfoNotFoundError, ValueError):
            problems.append(f"[application] timezone '{zone}' is not a known IANA zone")
    server = raw.get("server", {})
    ports = {key: server.get(key) for key in ("backend_port", "frontend_dev_port")}
    numeric_ports = {key: port for key, port in ports.items() if isinstance(port, int)}
    if len(set(numeric_ports.values())) != len(numeric_ports):
        problems.append(f"[server] ports must all differ, found {numeric_ports}")
    origins = server.get("cors_origins")
    if isinstance(origins, list) and not all(isinstance(origin, str) for origin in origins):
        problems.append("[server] cors_origins must be a list of strings")
    session_name = raw.get("bootstrap", {}).get("tmux_session_name")
    if isinstance(session_name, str) and not re.fullmatch(
        r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", session_name
    ):
        problems.append(
            "[bootstrap] tmux_session_name must be 1-64 letters, numbers, "
            "underscores or hyphens, starting with a letter or number"
        )
    for section, key in (("server", "public_url"), ("llm", "ollama_host")):
        value = raw.get(section, {}).get(key)
        if not isinstance(value, str):
            continue
        try:
            url = urlsplit(value)
            valid = (
                url.scheme in {"http", "https"}
                and bool(url.hostname)
                and url.username is None
                and url.password is None
                and not url.query
                and not url.fragment
                and not any(character.isspace() for character in value)
                and (url.port is None or 1 <= url.port <= 65535)
            )
        except ValueError:
            valid = False
        if not valid:
            problems.append(
                f"[{section}] {key} must be an HTTP(S) URL with a valid host/port, "
                "without credentials, query parameters or fragments"
            )
    return problems


def load_config_file(path: str | os.PathLike[str] | None = None) -> ConfigData:
    """Parse and validate the configuration file; raises ``ConfigError`` listing every problem."""
    config_path = resolve_config_path(path)
    try:
        raw = tomllib.loads(config_path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ConfigError(
            f"Configuration file '{config_path}' does not exist. "
            f"Create it or point {CONFIG_ENV_VAR} at your config.toml."
        ) from exc
    except OSError as exc:
        raise ConfigError(f"Cannot read configuration file '{config_path}': {exc}") from exc
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"Configuration file '{config_path}' is not valid TOML: {exc}") from exc
    problems = validate(raw)
    if problems:
        listing = "\n  - ".join(problems)
        raise ConfigError(f"Invalid configuration in '{config_path}':\n  - {listing}")
    database = raw["database"]
    if resolve_path(config_path, database["events_db_path"]) == resolve_path(
        config_path, database["chat_db_path"]
    ):
        raise ConfigError("[database] events_db_path and chat_db_path must name different files")
    raw["bootstrap"].setdefault("tmux_session_name", "syssage")
    return raw


def resolve_path(config_path: Path, configured: str) -> Path:
    """A path from the file, made absolute against the directory that holds the file."""
    path = Path(configured).expanduser()
    return path if path.is_absolute() else (config_path.resolve().parent / path).resolve()


def shell_assignments(config: ConfigData, config_path: Path) -> list[str]:
    """Return scalar settings as single-line assignments, never shell commands."""
    lines = []
    for section, table in config.items():
        for key, value in table.items():
            if isinstance(value, list | dict):
                continue
            if isinstance(value, bool):
                value = str(value).lower()
            elif (section, key) in _PATH_KEYS and value:
                value = str(resolve_path(config_path, value))
            name = f"CFG_{section.upper()}_{key.upper()}"
            text = str(value)
            if not re.fullmatch(r"CFG_[A-Z0-9_]+", name) or any(
                character in text for character in "\r\n\0"
            ):
                raise ConfigError(f"Cannot pass [{section}] {key} to the startup script")
            lines.append(f"{name}={text}")
    return lines


def _main(arguments: list[str]) -> int:
    command = arguments[0] if arguments else ""
    try:
        if command == "validate" and len(arguments) <= 2:
            load_config_file(arguments[1] if len(arguments) == 2 else None)
            return 0
        if command == "shell" and len(arguments) <= 2:
            config_path = resolve_config_path(arguments[1] if len(arguments) == 2 else None)
            print("\n".join(shell_assignments(load_config_file(config_path), config_path)))
            return 0
        if command == "get" and 2 <= len(arguments) <= 3:
            section, _, key = arguments[1].partition(".")
            config = load_config_file(arguments[2] if len(arguments) == 3 else None)
            value = config.get(section, {}).get(key)
            if value is None:
                raise ConfigError(f"'{arguments[1]}' is not set in the configuration")
            print(str(value).lower() if isinstance(value, bool) else value)
            return 0
    except ConfigError as exc:
        print(f"CONFIG ERROR: {exc}", file=sys.stderr)
        return 1
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(_main(sys.argv[1:]))
