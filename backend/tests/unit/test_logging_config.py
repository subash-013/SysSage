from __future__ import annotations

import json
import logging
from datetime import datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path

import pytest

from app.config import Settings
from app.errors import StartupError
from app.logging_setup import JsonFormatter, log_stage, request_id_var, setup_logging
from app.main import create_app
from tests.unit.test_config_file import valid_config_text


def test_json_formatter_includes_context_and_extras() -> None:
    logger = logging.getLogger("t")
    record = logger.makeRecord("t", logging.INFO, "f.py", 1, "hello %s", ("x",), None)
    record.stage = "gather"
    token = request_id_var.set("rid-1")
    try:
        payload = json.loads(JsonFormatter().format(record))
    finally:
        request_id_var.reset(token)
    assert payload["msg"] == "hello x" and payload["stage"] == "gather"
    assert payload["request_id"] == "rid-1" and payload["level"] == "INFO"


def test_json_formatter_includes_exception() -> None:
    try:
        raise ValueError("bad")
    except ValueError:
        import sys

        record = logging.getLogger("t").makeRecord(
            "t", logging.ERROR, "f.py", 1, "failed", (), sys.exc_info()
        )
    assert "ValueError" in json.loads(JsonFormatter().format(record))["exc"]


def test_log_stage_records_elapsed(caplog: pytest.LogCaptureFixture) -> None:
    logger = logging.getLogger("stage-test")
    with caplog.at_level(logging.INFO, logger="stage-test"), log_stage(logger, "gather"):
        pass
    record = caplog.records[-1]
    assert record.stage == "gather" and record.elapsed_ms >= 0  # type: ignore[attr-defined]


def test_setup_logging_writes_to_console_and_rotated_file(tmp_path: Path) -> None:
    root = logging.getLogger()
    saved, level = root.handlers[:], root.level
    log_file = tmp_path / "logs" / "backend.log"
    try:
        setup_logging("warn", log_file, max_bytes=2048, max_backup_files=2)
        kinds = {type(handler) for handler in root.handlers}
        assert kinds == {logging.StreamHandler, RotatingFileHandler}
        assert root.level == logging.WARNING
        component = logging.getLogger("rotation-test")
        component.info("below the configured level")
        for index in range(60):
            component.error("filler line number %d %s", index, "x" * 100)
        component.critical("fatal event")
        for handler in root.handlers:
            handler.flush()
        lines = log_file.read_text().splitlines()
        assert all(json.loads(line)["level"] in {"ERROR", "FATAL"} for line in lines)
        assert json.loads(lines[-1])["level"] == "FATAL"
        rotated = sorted(path.name for path in log_file.parent.iterdir())
        assert rotated == ["backend.1.log", "backend.2.log", "backend.log"]  # backups are capped
    finally:
        for handler in root.handlers:
            handler.close()
        root.handlers[:] = saved
        root.setLevel(level)


def test_log_records_carry_iso_timestamp_level_and_component() -> None:
    record = logging.getLogger("module.part").makeRecord(
        "module.part", logging.WARNING, "f.py", 1, "careful", (), None
    )
    payload = json.loads(JsonFormatter().format(record))
    assert payload["level"] == "WARN" and payload["component"] == "module.part"
    assert datetime.fromisoformat(payload["ts"]).tzinfo is not None


def test_unknown_log_level_and_unwritable_log_directory_fail_with_a_clear_message(
    tmp_path: Path,
) -> None:
    with pytest.raises(StartupError, match="Unknown log level 'LOUD'"):
        setup_logging("LOUD")
    blocker = tmp_path / "blocker"
    blocker.write_text("a file, not a directory")
    with pytest.raises(StartupError, match="Cannot write the log file"):
        setup_logging("INFO", blocker / "backend.log")


def test_settings_defaults() -> None:
    settings = Settings()
    assert (settings.max_tool_steps, settings.ollama_concurrency, settings.llm_timeout_s) == (
        3,
        1,
        120,
    )
    assert (
        settings.history_turns_messages,
        settings.retention_events_days,
        settings.max_message_chars,
    ) == (6, 14, 2000)


def test_create_app_loads_the_unified_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = tmp_path / "config.toml"
    config.write_text(valid_config_text(tmp_path).replace("llama3.3:70b", "mistral:7b"))
    monkeypatch.setenv("SYSSAGE_CONFIG", str(config))
    saved = logging.getLogger().handlers[:]
    try:
        app = create_app()
    finally:
        for handler in logging.getLogger().handlers:
            handler.close()
        logging.getLogger().handlers[:] = saved
    assert app.state.container.settings.ollama_model == "mistral:7b"
    assert (tmp_path / "run" / "chat.db").exists()
    assert (tmp_path / "logs" / "backend.log").exists()
    app.state.container.chat_db.close()
