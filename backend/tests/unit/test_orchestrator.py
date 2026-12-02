from __future__ import annotations

import json
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from app.db.events_repo import EventsRepo
from app.errors import LlmRequestError, LlmUnavailableError
from app.llm.schemas import LlmChunk, LlmMessage
from app.schemas.stream import StreamEvent
from app.services.orchestrator import (
    DUPLICATE_TOOL_MESSAGE,
    NO_ANSWER_TEXT,
    UNVERIFIED_CITATION_TEXT,
    Orchestrator,
    OrchestratorResult,
    extract_citations,
    parse_text_tool_calls,
)
from app.services.tools import ToolRunner
from tests.conftest import FakeLlm, fixed_clock, text_chunks, tool_chunk

START = "2026-10-30T21:00:00Z"
END = "2026-10-30T22:00:00Z"


def build(llm: FakeLlm, events_repo: EventsRepo, max_steps: int = 3) -> Orchestrator:
    tools = ToolRunner(events_repo, ZoneInfo("Asia/Kolkata"), 14, fixed_clock)
    return Orchestrator(llm, tools, max_steps)


async def collect(
    orch: Orchestrator, messages: list[LlmMessage] | None = None, known: set[int] | None = None
) -> tuple[list[StreamEvent], OrchestratorResult]:
    events: list[StreamEvent] = []
    result: OrchestratorResult | None = None
    async for output in orch.run(messages or [{"role": "user", "content": "q"}], known or set()):
        if isinstance(output, OrchestratorResult):
            result = output
        else:
            events.append(output)
    assert result is not None
    return events, result


def tokens(events: list[StreamEvent]) -> str:
    return "".join(event.payload["text"] for event in events if event.event == "token")


async def test_direct_answer_streams_tokens_and_collects_citations(events_repo: EventsRepo) -> None:
    llm = FakeLlm(stream=[text_chunks("The java ", "process was killed [E4412].")])
    events, result = await collect(build(llm, events_repo), known={4412})
    assert tokens(events) == result.answer == "The java process was killed [E4412]."
    assert result.cited_ids == [4412]
    assert result.tool_steps == 0
    assert len(llm.stream_calls) == 1
    assert llm.stream_calls[0]["tools"] is not None


async def test_unknown_citation_retracts_unverified_answer(events_repo: EventsRepo) -> None:
    llm = FakeLlm(stream=[text_chunks("Disk peaked [E4412].")])
    events, result = await collect(build(llm, events_repo), known=set())
    assert result.answer == UNVERIFIED_CITATION_TEXT
    assert result.cited_ids == []
    assert [event.event for event in events][-2:] == ["reset", "token"]
    assert events[-1].payload["text"] == UNVERIFIED_CITATION_TEXT


async def test_tool_loop_runs_tool_and_feeds_result_back(events_repo: EventsRepo) -> None:
    llm = FakeLlm(
        stream=[
            tool_chunk("get_events", start=START, end=END, topic="network"),
            text_chunks("Link went down [E4417]."),
        ]
    )
    events, result = await collect(build(llm, events_repo))
    assert result.cited_ids == [4417]  # known via the tool result, not the bundle
    assert result.tool_steps == 1
    assert any(event.event == "status" and event.payload["stage"] == "tool" for event in events)
    second = llm.stream_calls[1]["messages"]
    assert (
        second[-2]["role"] == "assistant"
        and second[-2]["tool_calls"][0]["function"]["name"] == "get_events"
    )
    assert second[-1]["role"] == "tool" and "4417" in second[-1]["content"]


async def test_step_cap_forces_final_answer_without_tools(events_repo: EventsRepo) -> None:
    calls = [tool_chunk("get_events", start=START, end=END, limit=i + 1) for i in range(3)]
    llm = FakeLlm(stream=[*calls, text_chunks("Final answer.")])
    _, result = await collect(build(llm, events_repo, max_steps=3))
    assert result.answer == "Final answer."
    assert len(llm.stream_calls) == 4
    assert [call["tools"] is not None for call in llm.stream_calls] == [True, True, True, False]


async def test_tool_calls_ignored_on_forced_final_step(events_repo: EventsRepo) -> None:
    llm = FakeLlm(
        stream=[
            tool_chunk("get_events", start=START, end=END),
            tool_chunk("get_events", start=START, end=END, limit=3),
        ]
    )
    _, result = await collect(build(llm, events_repo, max_steps=1))
    assert result.answer == NO_ANSWER_TEXT
    assert len(llm.stream_calls) == 2


async def test_zero_max_steps_never_offers_tools(events_repo: EventsRepo) -> None:
    llm = FakeLlm(stream=[text_chunks("ok")])
    await collect(build(llm, events_repo, max_steps=0))
    assert llm.stream_calls[0]["tools"] is None


async def test_duplicate_tool_call_is_not_executed_twice(events_repo: EventsRepo) -> None:
    same = {"start": START, "end": END, "topic": "memory"}
    llm = FakeLlm(
        stream=[
            tool_chunk("get_events", **same),
            tool_chunk("get_events", **same),
            text_chunks("done"),
        ]
    )
    orch = build(llm, events_repo)
    events, result = await collect(orch)
    assert result.answer == "done"
    tool_statuses = [event for event in events if event.event == "status"]
    assert len(tool_statuses) == 1  # the duplicate did not run
    last = llm.stream_calls[2]["messages"][-1]
    assert last["role"] == "tool" and json.loads(last["content"])["error"] == DUPLICATE_TOOL_MESSAGE


async def test_argument_order_does_not_defeat_duplicate_detection(events_repo: EventsRepo) -> None:
    llm = FakeLlm(
        stream=[
            tool_chunk("get_events", start=START, end=END),
            tool_chunk("get_events", end=END, start=START),
            text_chunks("done"),
        ]
    )
    events, _ = await collect(build(llm, events_repo))
    assert len([event for event in events if event.event == "status"]) == 1


async def test_invalid_tool_arguments_are_reported_to_model(events_repo: EventsRepo) -> None:
    llm = FakeLlm(stream=[tool_chunk("get_events", start="nope", end=END), text_chunks("ok")])
    await collect(build(llm, events_repo))
    tool_msg = llm.stream_calls[1]["messages"][-1]
    assert "error" in json.loads(tool_msg["content"])


async def test_multiple_calls_in_one_step(events_repo: EventsRepo) -> None:
    llm = FakeLlm(
        stream=[
            [
                *tool_chunk("get_context_snapshot", event_id=4412),
                *tool_chunk("search_logs", query="oom"),
            ],
            text_chunks("done [E4412]"),
        ]
    )
    _, result = await collect(build(llm, events_repo))
    assert result.cited_ids == [4412]
    msgs = llm.stream_calls[1]["messages"]
    assert (
        [message["role"] for message in msgs[-3:]]
        == ["assistant", "tool", "tool"]
        == ["assistant", "tool", "tool"]
    )


async def test_json_text_tool_call_is_recognised(events_repo: EventsRepo) -> None:
    payload = json.dumps(
        {"name": "get_events", "parameters": {"start": START, "end": END, "topic": "network"}}
    )
    llm = FakeLlm(
        stream=[text_chunks(payload[:20], payload[20:]), text_chunks("Link down [E4417]")]
    )
    events, result = await collect(build(llm, events_repo))
    assert "get_events" not in tokens(events)  # the JSON was not leaked to the user
    assert result.answer == "Link down [E4417]" and result.cited_ids == [4417]


async def test_tool_call_json_printed_after_prose_is_hidden_and_executed(
    events_repo: EventsRepo,
) -> None:
    call = json.dumps({"name": "get_events", "parameters": {"start": START, "end": END}})
    llm = FakeLlm(
        stream=[
            text_chunks(
                "Memory ran out [E4412].\n\nI would like to call the function.\n\n",
                call[:10],
                call[10:],
            ),
            text_chunks("Final [E4412]"),
        ]
    )
    events, result = await collect(build(llm, events_repo))
    assert "get_events" not in result.answer and "{" not in tokens(events)
    # the provisional answer is retracted on the client and never stored
    names = [event.event for event in events]
    assert names.count("reset") == 1
    after_reset = "".join(
        event.payload["text"] for event in events[names.index("reset") :] if event.event == "token"
    )
    assert result.answer == "Final [E4412]" and after_reset.strip() == result.answer
    assert len(llm.stream_calls) == 2


async def test_printed_tool_call_is_dropped_when_tools_are_exhausted(
    events_repo: EventsRepo,
) -> None:
    call = json.dumps({"name": "get_events", "parameters": {"start": START, "end": END}})
    llm = FakeLlm(
        stream=[text_chunks(f"Answer [E4412].\n\nI would like to call the function.\n\n{call}")]
    )
    events, result = await collect(build(llm, events_repo, max_steps=0), known={4412})
    assert result.answer == "Answer [E4412].\n\nI would like to call the function."
    assert tokens(events).strip() == result.answer and "{" not in result.answer


async def test_prose_after_printed_tool_call_is_kept_when_tools_are_exhausted(
    events_repo: EventsRepo,
) -> None:
    call = json.dumps({"name": "get_events", "parameters": {"start": START, "end": END}})
    llm = FakeLlm(stream=[text_chunks(f"Answer.\n\nNeeded:\n{call}\n\nConclusion [E4412].")])
    events, result = await collect(build(llm, events_repo, max_steps=0), known={4412})
    assert result.answer == "Answer.\n\nNeeded:\n\nConclusion [E4412]." and "{" not in tokens(
        events
    )


async def test_json_looking_text_that_is_not_a_tool_call_is_shown(events_repo: EventsRepo) -> None:
    llm = FakeLlm(stream=[text_chunks("  ", '{"hello": 1}')])
    events, result = await collect(build(llm, events_repo))
    assert tokens(events) == '  {"hello": 1}'
    assert result.answer == '{"hello": 1}'


async def test_non_tool_json_after_prose_is_still_shown(events_repo: EventsRepo) -> None:
    llm = FakeLlm(stream=[text_chunks('Fields:\n{"a": 1}')])
    events, result = await collect(build(llm, events_repo))
    assert tokens(events) == 'Fields:\n{"a": 1}' and result.answer == 'Fields:\n{"a": 1}'


async def test_preamble_text_before_tool_call_is_kept_with_separator(
    events_repo: EventsRepo,
) -> None:
    first = [LlmChunk(text="Let me check."), *tool_chunk("get_events", start=START, end=END)]
    llm = FakeLlm(stream=[first, text_chunks("Result.")])
    events, result = await collect(build(llm, events_repo))
    assert result.answer == "Let me check.\n\nResult."
    assert tokens(events) == "Let me check.\n\nResult."


async def test_model_without_tool_support_falls_back_to_plain_answer(
    events_repo: EventsRepo,
) -> None:
    llm = FakeLlm(stream=[LlmRequestError("does not support tools"), text_chunks("plain [E1]")])
    _, result = await collect(build(llm, events_repo), known={1})
    assert result.answer == "plain [E1]"
    assert [call["tools"] is not None for call in llm.stream_calls] == [True, False]


async def test_request_error_without_tools_propagates(events_repo: EventsRepo) -> None:
    llm = FakeLlm(stream=[LlmRequestError("bad")])
    with pytest.raises(LlmRequestError):
        await collect(build(llm, events_repo, max_steps=0))


async def test_llm_errors_propagate(events_repo: EventsRepo) -> None:
    llm = FakeLlm(stream=[LlmUnavailableError()])
    with pytest.raises(LlmUnavailableError):
        await collect(build(llm, events_repo))


async def test_empty_answer_gets_fallback_text(events_repo: EventsRepo) -> None:
    llm = FakeLlm(stream=[[]])
    _, result = await collect(build(llm, events_repo))
    assert result.answer == NO_ANSWER_TEXT


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("see [E1] and [E2][E1]", [1, 2]),
        ("[E10, E11]", [10, 11]),
        ("no cites, E5 without brackets, [x]", []),
        ("[evidence E7 here]", [7]),
    ],
)
def test_extract_citations(text: str, expected: list[int]) -> None:
    assert extract_citations(text) == expected


def test_parse_text_tool_calls() -> None:
    known = {"get_events"}
    ok = parse_text_tool_calls('{"name":"get_events","arguments":"{\\"limit\\": 3}"}', known)
    assert ok[0].arguments == {"limit": 3}
    assert (
        parse_text_tool_calls('[{"name":"get_events","parameters":{}}]', known)[0].name
        == "get_events"
    )
    for bad in [
        '{"name":"rm","parameters":{}}',
        "nope",
        "[1]",
        '{"name":"get_events","arguments":"{"}',
        '{"name":"get_events","parameters":[1]}',
    ]:
        assert parse_text_tool_calls(bad, known) == []
    _: Any = None
