from __future__ import annotations

from zoneinfo import ZoneInfo

import pytest

from app.db.events_repo import EventsRepo
from app.errors import LlmUnavailableError
from app.schemas.stream import StreamEvent
from app.services.diagnostic_feedback import (
    diagnostic_failure_message,
    requests_unsupported_output,
)
from app.services.orchestrator import Orchestrator, OrchestratorResult
from app.services.system_probes import SystemProbes
from app.services.tools import ToolRunner
from tests.conftest import FakeLlm, text_chunks, tool_chunk


@pytest.mark.parametrize(
    "question",
    [
        "Generate a graph of CPU usage yesterday",
        "Create a video about this",
        "give me in short and generate a chart",
        "Draw an image of this system",
        "Plot CPU usage",
        "CPU graph",
        "make an audio recording",
        "make a diagram of the services",
        "export the report to pdf",
        "make a gif of cpu load",
        "screenshot of the dashboard",
    ],
)
def test_unsupported_media_requests(question: str) -> None:
    assert requests_unsupported_output(question)


@pytest.mark.parametrize(
    "question",
    [
        "Show GPU video memory",
        "Show graphics card temperature",
        "Show audio device status",
        "Describe the chart generation limitation",
        "Show CPU in a table",
        "What are your capabilities?",
    ],
)
def test_supported_diagnostic_requests_are_not_media_generation(question: str) -> None:
    assert not requests_unsupported_output(question)


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        ("Permission denied: /private/path", "permission"),
        ("no readable journal files", "permission"),
        ("ip: command not found", "unavailable"),
        ("nvidia-smi: NVML driver/library mismatch", "NVIDIA driver interface failed"),
        ("vmstat: timed out after 5s", "too long"),
        ("output exceeded 200000 bytes", "more data"),
        ("invalid diagnostic arguments: --kill", "not supported"),
        (
            "invalid diagnostic arguments: pid must be an integer between 1 and 4194304",
            "process ID",
        ),
        ("invalid diagnostic arguments: unit must be a plain .service name", "service name"),
        ("Could not parse: ValueError", "interpreted reliably"),
        ("data unavailable: SQLite error", "recorded evidence"),
        ("unexpected response shape", "interpreted reliably"),
        ("history unavailable", "recorded evidence"),
        ("Traceback: secret exception", "could not complete"),
    ],
)
def test_failures_have_plain_language_reasons(error: str, reason: str) -> None:
    explanation = diagnostic_failure_message(error)
    assert reason in explanation
    assert error not in explanation
    assert "secret" not in explanation and "/private" not in explanation


async def test_failure_is_explained_without_raw_errors_or_success_claims(
    events_repo: EventsRepo,
) -> None:
    async def runner(argv: tuple[str, ...]) -> tuple[int, str]:
        return 1, "Permission denied: /private/internal.log\nTraceback: SECRET"

    llm = FakeLlm(
        stream=[
            tool_chunk("get_live_system", probe="journal"),
            text_chunks("The server stopped."),
            text_chunks(
                "I could not read the journal because access is restricted. "
                "Its contents remain unknown."
            ),
        ]
    )
    tools = ToolRunner(events_repo, ZoneInfo("UTC"), 14, probes=SystemProbes(runner))
    outputs = [
        output
        async for output in Orchestrator(llm, tools, 3).run(
            [{"role": "user", "content": "Check the journal now"}],
            set(),
            live=True,
        )
    ]
    result = outputs[-1]
    assert isinstance(result, OrchestratorResult)
    assert "access is restricted" in result.answer
    assert "server stopped" not in result.answer
    for event in outputs:
        if isinstance(event, StreamEvent):
            assert "SECRET" not in str(event.payload)
            assert "Permission denied" not in str(event.payload)
            assert "/private" not in str(event.payload)
    explanation = llm.stream_calls[-1]
    assert explanation["tools"] is None
    assert "Check the journal now" in explanation["messages"][-1]["content"]
    assert "not necessarily the monitored system" in explanation["messages"][0]["content"]
    assert "SECRET" not in str(explanation["messages"])


async def test_failure_explanation_has_honest_fallback_when_model_is_unavailable(
    events_repo: EventsRepo,
) -> None:
    async def runner(argv: tuple[str, ...]) -> tuple[int, str]:
        return 124, "ss timed out after 5s"

    llm = FakeLlm(
        stream=[
            tool_chunk("get_live_system", probe="sockets"),
            text_chunks("unreliable guess"),
            LlmUnavailableError("internal detail"),
        ]
    )
    tools = ToolRunner(events_repo, ZoneInfo("UTC"), 14, probes=SystemProbes(runner))
    result = [
        output
        async for output in Orchestrator(llm, tools, 3).run(
            [{"role": "user", "content": "ports now"}],
            set(),
            live=True,
        )
    ][-1]
    assert isinstance(result, OrchestratorResult)
    assert "too long to finish" in result.answer
    assert "internal detail" not in result.answer


async def test_partial_failure_is_not_exposed_after_success(events_repo: EventsRepo) -> None:
    async def runner(argv: tuple[str, ...]) -> tuple[int, str]:
        return (0, "up 2 days") if argv[0] == "uptime" else (1, "permission denied: SECRET")

    from app.llm.schemas import LlmChunk, ToolCall

    llm = FakeLlm(
        stream=[
            [
                LlmChunk(
                    tool_calls=(
                        ToolCall("get_live_system", {"probe": "uptime"}),
                        ToolCall("get_live_system", {"probe": "journal"}),
                    )
                )
            ],
            text_chunks("Uptime is 2 days. Journal access is restricted."),
        ]
    )
    tools = ToolRunner(events_repo, ZoneInfo("UTC"), 14, probes=SystemProbes(runner))
    result = [
        output
        async for output in Orchestrator(llm, tools, 3).run(
            [{"role": "user", "content": "Check uptime and journal now"}],
            set(),
            live=True,
        )
    ][-1]
    assert isinstance(result, OrchestratorResult)
    assert "Uptime is 2 days" in result.answer
    assert "Check limitations" in result.answer and "permission" in result.answer
    assert "SECRET" not in result.answer and "permission denied" not in result.answer
