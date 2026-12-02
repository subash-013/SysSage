"""Backend settings, loaded from the unified ``config.toml`` (the only source of configuration)."""

from __future__ import annotations

from pathlib import Path
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.config_file import (
    ConfigData,
    ConfigError,
    load_config_file,
    parse_size,
    resolve_config_path,
    resolve_path,
)
from app.errors import StartupError


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    environment: str = "production"
    events_db_path: str = "/var/lib/syssage/events.db"
    chat_db_path: str = "/var/lib/syssage/chat.db"
    ollama_host: str = "http://127.0.0.1:11434"
    ollama_model: str = "qwen2.5:7b-instruct"
    ollama_num_ctx: int = Field(default=8192, ge=1024)
    ollama_concurrency: int = Field(default=1, ge=1)
    use_dspy: bool = True
    llm_timeout_s: float = Field(default=120.0, gt=0)
    timezone: str = "Asia/Kolkata"
    history_turns_messages: int = Field(default=6, ge=0)
    max_tool_steps: int = Field(default=3, ge=0)
    retention_events_days: int = Field(default=14, ge=1)
    max_message_chars: int = Field(default=2000, ge=1)
    bind_host: str = "127.0.0.1"
    bind_port: int = Field(default=8000, ge=1, le=65535)
    cors_origins: list[str] = Field(default_factory=list)
    serve_frontend_dir: str = ""
    heartbeat_s: float = Field(default=15.0, gt=0)
    log_level: str = "INFO"
    log_directory: str = "logs"
    log_max_bytes: int = Field(default=10 * 1024 * 1024, ge=1024)
    log_max_backup_files: int = Field(default=5, ge=1)

    @property
    def tzinfo(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)


def _settings_from_config(config: ConfigData, config_path: Path) -> Settings:
    def locate(configured: str) -> str:
        return str(resolve_path(config_path, configured))

    server = config["server"]
    database = config["database"]
    logging_table = config["logging"]
    llm = config["llm"]
    backend = config["backend"]
    frontend_dist_dir = server.get("frontend_dist_dir", "")
    return Settings(
        environment=config["application"]["environment"],
        timezone=config["application"]["timezone"],
        events_db_path=locate(database["events_db_path"]),
        chat_db_path=locate(database["chat_db_path"]),
        ollama_host=llm["ollama_host"],
        ollama_model=llm["ollama_model"],
        ollama_num_ctx=llm["ollama_num_ctx"],
        ollama_concurrency=llm["ollama_concurrency"],
        use_dspy=llm["use_dspy"],
        llm_timeout_s=llm["timeout_s"],
        history_turns_messages=backend["history_turns_messages"],
        max_tool_steps=backend["max_tool_steps"],
        max_message_chars=backend["max_message_chars"],
        heartbeat_s=backend["heartbeat_s"],
        retention_events_days=config["retention_days"]["events"],
        bind_host=server["backend_host"],
        bind_port=server["backend_port"],
        cors_origins=server["cors_origins"],
        serve_frontend_dir=locate(frontend_dist_dir) if frontend_dist_dir else "",
        log_level=logging_table["level"],
        log_directory=locate(logging_table["directory"]),
        log_max_bytes=parse_size(logging_table["max_file_size"]),
        log_max_backup_files=logging_table["max_backup_files"],
    )


def load_settings(path: str | None = None) -> Settings:
    """Settings from ``config.toml`` (``path``, ``$SYSSAGE_CONFIG`` or the repository root)."""
    config_path = resolve_config_path(path)
    try:
        return _settings_from_config(load_config_file(config_path), config_path)
    except (ConfigError, ValidationError) as exc:
        raise StartupError(str(exc)) from exc
