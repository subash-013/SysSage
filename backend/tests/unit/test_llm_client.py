from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest

from app.errors import LlmRequestError, LlmTimeoutError, LlmUnavailableError
from app.llm.client import GuardedLlmClient, OllamaClient
from app.llm.schemas import LlmChunk, LlmMessage, LlmResponse, ToolCall, ToolSpec
from tests.conftest import FakeLlm

MESSAGES: list[LlmMessage] = [{"role": "user", "content": "hi"}]


def client_for(handler: Any) -> OllamaClient:
    http = httpx.AsyncClient(base_url="http://ollama.test", transport=httpx.MockTransport(handler))
    return OllamaClient("http://ollama.test", "llama3.1:latest", 5.0, 4096, http)


async def test_chat_builds_request_and_parses_tool_calls() -> None:
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.update(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "message": {
                    "content": "",
                    "tool_calls": [
                        {"function": {"name": "get_events", "arguments": {"limit": 3}}},
                        {"function": {"name": "search_logs", "arguments": '{"query": "oom"}'}},
                        {"function": {"name": "bad", "arguments": "{not json"}},
                        {"function": {"arguments": {}}},
                    ],
                }
            },
        )

    client = client_for(handler)
    schema = {"type": "object"}
    tools: list[ToolSpec] = [{"type": "function", "function": {"name": "get_events"}}]
    reply = await client.chat(MESSAGES, tools=tools, json_schema=schema, temperature=0)
    assert seen["stream"] is False and seen["format"] == schema and seen["tools"] == tools
    assert seen["model"] == "llama3.1:latest"
    assert seen["options"] == {"num_ctx": 4096, "temperature": 0}
    assert [call.name for call in reply.tool_calls] == ["get_events", "search_logs", "bad"]
    assert reply.tool_calls[1].arguments == {"query": "oom"}
    assert reply.tool_calls[2].arguments == {}


async def test_chat_returns_content() -> None:
    client = client_for(lambda r: httpx.Response(200, json={"message": {"content": "hello"}}))
    assert (await client.chat(MESSAGES)).content == "hello"


@pytest.mark.parametrize("payload", [[], {"message": []}, {"message": {"tool_calls": [1]}}])
async def test_malformed_model_payload_is_an_explicit_failure(payload: Any) -> None:
    client = client_for(lambda request: httpx.Response(200, json=payload))
    with pytest.raises(LlmUnavailableError):
        await client.chat(MESSAGES)
    streamed = client_for(
        lambda request: httpx.Response(200, content=(json.dumps(payload) + "\n").encode())
    )
    with pytest.raises(LlmUnavailableError):
        _ = [chunk async for chunk in streamed.chat_stream(MESSAGES)]


@pytest.mark.parametrize("payload", [[], {"models": None}, {"models": [1]}])
async def test_malformed_model_health_is_unreachable(payload: Any) -> None:
    client = client_for(lambda request: httpx.Response(200, json=payload))
    assert await client.health() == "unreachable"


async def test_truncated_model_stream_is_not_a_success() -> None:
    client = client_for(
        lambda request: httpx.Response(200, content=ndjson({"message": {"content": "partial"}}))
    )
    with pytest.raises(LlmUnavailableError, match="before the answer finished"):
        _ = [chunk async for chunk in client.chat_stream(MESSAGES)]


@pytest.mark.parametrize(
    ("status", "expected"),
    [(404, LlmUnavailableError), (400, LlmRequestError), (500, LlmUnavailableError)],
)
async def test_chat_http_errors(status: int, expected: type[Exception]) -> None:
    client = client_for(lambda r: httpx.Response(status, text="boom"))
    with pytest.raises(expected):
        await client.chat(MESSAGES)


async def test_chat_connection_and_timeout_errors() -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    def slow(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow")

    with pytest.raises(LlmUnavailableError):
        await client_for(refuse).chat(MESSAGES)
    with pytest.raises(LlmTimeoutError):
        await client_for(slow).chat(MESSAGES)
    with pytest.raises(LlmUnavailableError):
        await client_for(lambda r: httpx.Response(200, text="not json")).chat(MESSAGES)


def ndjson(*objs: dict[str, Any]) -> bytes:
    return ("\n".join(json.dumps(o) for o in objs) + "\n").encode()


async def test_stream_yields_text_and_tool_calls() -> None:
    body = ndjson(
        {"message": {"content": "Hel"}, "done": False},
        {"message": {"content": "lo"}, "done": False},
        {"message": {"content": "", "tool_calls": [{"function": {"name": "t", "arguments": {}}}]}},
        {"message": {"content": ""}, "done": True},
        {"message": {"content": "ignored after done"}},
    )
    client = client_for(lambda r: httpx.Response(200, content=body + b"\n  \nnot-json\n"))
    chunks = [chunk async for chunk in client.chat_stream(MESSAGES, tools=None)]
    assert "".join(chunk.text for chunk in chunks) == "Hello"
    assert chunks[2].tool_calls == (ToolCall("t", {}),)


async def test_stream_skips_garbage_lines() -> None:
    body = b"not-json\n" + ndjson({"message": {"content": "ok"}, "done": True})
    client = client_for(lambda r: httpx.Response(200, content=body))
    assert [chunk.text async for chunk in client.chat_stream(MESSAGES)] == ["ok"]


async def test_stream_error_payload_and_status() -> None:
    client = client_for(lambda r: httpx.Response(200, content=ndjson({"error": "model crashed"})))
    with pytest.raises(LlmUnavailableError, match="model crashed"):
        _ = [chunk async for chunk in client.chat_stream(MESSAGES)]
    client = client_for(lambda r: httpx.Response(400, text="does not support tools"))
    with pytest.raises(LlmRequestError):
        _ = [chunk async for chunk in client.chat_stream(MESSAGES)]


async def test_stream_connection_errors() -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    def slow(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow")

    with pytest.raises(LlmUnavailableError):
        _ = [chunk async for chunk in client_for(refuse).chat_stream(MESSAGES)]
    with pytest.raises(LlmTimeoutError):
        _ = [chunk async for chunk in client_for(slow).chat_stream(MESSAGES)]


@pytest.mark.parametrize(
    ("models", "expected"),
    [
        (["llama3.1:latest"], "ok"),
        (["mistral:7b"], "model_missing"),
    ],
)
async def test_health(models: list[str], expected: str) -> None:
    client = client_for(
        lambda r: httpx.Response(200, json={"models": [{"name": model} for model in models]})
    )
    assert await client.health() == expected


async def test_health_matches_untagged_model_name_and_unreachable() -> None:
    http = httpx.AsyncClient(
        base_url="http://x",
        transport=httpx.MockTransport(
            lambda r: httpx.Response(200, json={"models": [{"name": "llama3.1:latest"}]})
        ),
    )
    assert await OllamaClient("http://x", "llama3.1", 5, http=http).health() == "ok"

    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    assert await client_for(refuse).health() == "unreachable"
    assert await client_for(lambda r: httpx.Response(500)).health() == "unreachable"


async def test_aclose_only_closes_owned_client() -> None:
    owned = OllamaClient("http://127.0.0.1:1", "m", 1.0)
    await owned.aclose()
    shared = client_for(lambda r: httpx.Response(200, json={}))
    await shared.aclose()  # does not close the injected client
    assert (await shared.chat(MESSAGES)).content == ""


# ------------------------------------------------------------ guarded client


class SlowLlm(FakeLlm):
    def __init__(self, delay: float) -> None:
        super().__init__()
        self.delay = delay
        self.active = 0
        self.max_active = 0
        self.closed = False

    async def chat(self, messages: list[LlmMessage], **_: Any) -> LlmResponse:
        self.active += 1
        self.max_active = max(self.max_active, self.active)
        try:
            await asyncio.sleep(self.delay)
        finally:
            self.active -= 1
        return LlmResponse(content="ok")

    async def chat_stream(
        self, messages: list[LlmMessage], *, tools: list[ToolSpec] | None = None
    ) -> AsyncIterator[LlmChunk]:
        try:
            yield LlmChunk(text="a")
            await asyncio.sleep(self.delay)
            yield LlmChunk(text="b")
        finally:
            self.closed = True


async def test_guarded_chat_timeout_and_semaphore() -> None:
    slow = GuardedLlmClient(SlowLlm(1.0), 1, 0.05)
    with pytest.raises(LlmTimeoutError):
        await slow.chat(MESSAGES)

    inner = SlowLlm(0.05)
    guarded = GuardedLlmClient(inner, 1, 2.0)
    await asyncio.gather(*(guarded.chat(MESSAGES) for _ in range(4)))
    assert inner.max_active == 1
    inner2 = SlowLlm(0.05)
    guarded2 = GuardedLlmClient(inner2, 3, 2.0)
    await asyncio.gather(*(guarded2.chat(MESSAGES) for _ in range(6)))
    assert inner2.max_active == 3


async def test_guarded_stream_timeout_is_per_chunk_and_closes_inner() -> None:
    inner = SlowLlm(1.0)
    guarded = GuardedLlmClient(inner, 1, 0.05)
    got: list[str] = []
    with pytest.raises(LlmTimeoutError):
        async for chunk in guarded.chat_stream(MESSAGES):
            got.append(chunk.text)
    assert got == ["a"]
    assert inner.closed

    ok = GuardedLlmClient(SlowLlm(0.02), 1, 0.5)
    assert [chunk.text async for chunk in ok.chat_stream(MESSAGES)] == ["a", "b"]


async def test_guarded_health_delegates() -> None:
    llm = FakeLlm()
    llm.health_value = "model_missing"
    assert await GuardedLlmClient(llm, 1, 1.0).health() == "model_missing"
