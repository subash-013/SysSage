"""Types and JSON schemas exchanged with the LLM layer."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol

# Messages use the Ollama chat format: {"role": ..., "content": ..., "tool_calls": [...]}.
LlmMessage = dict[str, Any]
ToolSpec = dict[str, Any]


@dataclass(frozen=True)
class ToolCall:
    name: str
    arguments: dict[str, Any]


@dataclass
class LlmResponse:
    content: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)


@dataclass(frozen=True)
class LlmChunk:
    text: str = ""
    tool_calls: tuple[ToolCall, ...] = ()


@dataclass(frozen=True)
class WindowGuess:
    """A model's reading of a question: ISO8601 start/end strings plus topic names."""

    start: str
    end: str
    topics: list[str] = field(default_factory=list)
    relative_to_previous: bool = False


class WindowModel(Protocol):
    """Turns a question into a time window and topics (implemented with DSPy)."""

    async def guess(
        self,
        question: str,
        now: datetime,
        timezone: str,
        previous_window: tuple[datetime, datetime] | None,
    ) -> WindowGuess | None: ...


TIME_EXTRACTION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "start": {"type": "string", "description": "ISO8601 with UTC offset"},
        "end": {"type": "string", "description": "ISO8601 with UTC offset"},
        "topics": {
            "type": "array",
            "items": {
                "type": "string",
                "enum": [
                    "cpu",
                    "memory",
                    "disk",
                    "network",
                    "services",
                    "kernel",
                    "process",
                    "security",
                    "all",
                ],
            },
        },
        "relative_to_previous": {"type": "boolean"},
    },
    "required": ["start", "end", "topics", "relative_to_previous"],
}
