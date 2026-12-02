"""LLM client interface and the Ollama (HTTP) implementation."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator
from typing import Any, Protocol

import httpx

from app.errors import LlmRequestError, LlmTimeoutError, LlmUnavailableError
from app.llm.schemas import LlmChunk, LlmMessage, LlmResponse, ToolCall, ToolSpec

logger = logging.getLogger(__name__)


class LlmClient(Protocol):
    """Everything the services need from a language model."""

    async def chat(
        self,
        messages: list[LlmMessage],
        *,
        tools: list[ToolSpec] | None = None,
        json_schema: dict[str, Any] | None = None,
        temperature: float | None = None,
    ) -> LlmResponse: ...

    def chat_stream(
        self, messages: list[LlmMessage], *, tools: list[ToolSpec] | None = None
    ) -> AsyncIterator[LlmChunk]: ...

    async def health(self) -> str: ...


def _parse_tool_calls(message: dict[str, Any]) -> list[ToolCall]:
    calls: list[ToolCall] = []
    raw_calls = message.get("tool_calls") or []
    if not isinstance(raw_calls, list):
        raise LlmUnavailableError("The model server sent invalid tool calls.")
    for raw in raw_calls:
        if not isinstance(raw, dict):
            raise LlmUnavailableError("The model server sent an invalid tool call.")
        function = raw.get("function") or {}
        if not isinstance(function, dict):
            raise LlmUnavailableError("The model server sent an invalid tool function.")
        args = function.get("arguments") or {}
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except json.JSONDecodeError as exc:
                logger.warning("invalid model tool arguments", extra={"error": str(exc)})
                args = {}
        if function.get("name") and isinstance(args, dict):
            calls.append(ToolCall(name=str(function["name"]), arguments=args))
    return calls


def _read_message(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise LlmUnavailableError("The model server sent a reply that is not an object.")
    if payload.get("error"):
        raise LlmUnavailableError(f"The model reported an error: {payload['error']}")
    message = payload.get("message", {})
    if not isinstance(message, dict):
        raise LlmUnavailableError("The model server sent an invalid message.")
    return message


class OllamaClient:
    """Ollama ``/api/chat`` client. Non-streaming for ``chat``, NDJSON streaming otherwise."""

    def __init__(
        self,
        host: str,
        model: str,
        timeout_s: float,
        num_ctx: int = 8192,
        http: httpx.AsyncClient | None = None,
    ) -> None:
        self._model = model
        self._timeout_s = timeout_s
        self._num_ctx = num_ctx
        self._owns_http = http is None
        self._http = http or httpx.AsyncClient(base_url=host.rstrip("/"))

    async def aclose(self) -> None:
        if self._owns_http:
            await self._http.aclose()

    def _body(
        self,
        messages: list[LlmMessage],
        *,
        stream: bool,
        tools: list[ToolSpec] | None,
        json_schema: dict[str, Any] | None = None,
        temperature: float | None = None,
    ) -> dict[str, Any]:
        options: dict[str, Any] = {"num_ctx": self._num_ctx}
        if temperature is not None:
            options["temperature"] = temperature
        body: dict[str, Any] = {
            "model": self._model,
            "messages": messages,
            "stream": stream,
            "options": options,
        }
        if tools:
            body["tools"] = tools
        if json_schema is not None:
            body["format"] = json_schema
        return body

    def _timeout(self) -> httpx.Timeout:
        return httpx.Timeout(self._timeout_s, connect=min(self._timeout_s, 10.0))

    @staticmethod
    def _raise_for_status(status: int, text: str) -> None:
        if status < 400:
            return
        logger.warning("ollama error", extra={"status": status, "body": text[:300]})
        if status == 404:
            raise LlmUnavailableError(
                f"The model server does not have the requested model: {text[:120]}"
            )
        if status == 400:
            raise LlmRequestError(f"The model server rejected the request: {text[:200]}")
        raise LlmUnavailableError(f"The model server returned an error ({status}).")

    async def chat(
        self,
        messages: list[LlmMessage],
        *,
        tools: list[ToolSpec] | None = None,
        json_schema: dict[str, Any] | None = None,
        temperature: float | None = None,
    ) -> LlmResponse:
        body = self._body(
            messages, stream=False, tools=tools, json_schema=json_schema, temperature=temperature
        )
        try:
            resp = await self._http.post("/api/chat", json=body, timeout=self._timeout())
        except httpx.TimeoutException as exc:
            raise LlmTimeoutError() from exc
        except httpx.HTTPError as exc:
            raise LlmUnavailableError() from exc
        self._raise_for_status(resp.status_code, resp.text)
        try:
            message = _read_message(resp.json())
        except ValueError as exc:
            raise LlmUnavailableError("The model server sent an unreadable reply.") from exc
        return LlmResponse(
            content=str(message.get("content") or ""), tool_calls=_parse_tool_calls(message)
        )

    async def chat_stream(
        self, messages: list[LlmMessage], *, tools: list[ToolSpec] | None = None
    ) -> AsyncIterator[LlmChunk]:
        body = self._body(messages, stream=True, tools=tools)
        finished = False
        try:
            async with self._http.stream(
                "POST", "/api/chat", json=body, timeout=self._timeout()
            ) as resp:
                if resp.status_code >= 400:
                    text = (await resp.aread()).decode("utf-8", "replace")
                    self._raise_for_status(resp.status_code, text)
                async for line in resp.aiter_lines():
                    if not line.strip():
                        continue
                    try:
                        chunk = json.loads(line)
                    except json.JSONDecodeError:
                        logger.warning(
                            "skipped an unreadable line from the model stream",
                            extra={"line_excerpt": line[:200]},
                        )
                        continue
                    message = _read_message(chunk)
                    text_part = str(message.get("content") or "")
                    calls = tuple(_parse_tool_calls(message))
                    if text_part or calls:
                        yield LlmChunk(text=text_part, tool_calls=calls)
                    if chunk.get("done"):
                        finished = True
                        break
        except httpx.TimeoutException as exc:
            raise LlmTimeoutError() from exc
        except httpx.HTTPError as exc:
            raise LlmUnavailableError() from exc
        if not finished:
            raise LlmUnavailableError("The model stream ended before the answer finished.")

    async def health(self) -> str:
        """``ok`` | ``model_missing`` | ``unreachable``."""
        try:
            resp = await self._http.get("/api/tags", timeout=3.0)
            resp.raise_for_status()
            payload = resp.json()
            if not isinstance(payload, dict) or not isinstance(payload.get("models"), list):
                raise ValueError("model list is not an array")
            models = payload["models"]
            if any(
                not isinstance(model, dict) or not isinstance(model.get("name"), str)
                for model in models
            ):
                raise ValueError("model list contains an invalid entry")
            names = {model["name"] for model in models}
        except (httpx.HTTPError, ValueError) as exc:
            logger.warning("model health check failed", extra={"error": str(exc)})
            return "unreachable"
        wanted = self._model if ":" in self._model else f"{self._model}:latest"
        return "ok" if wanted in names or self._model in names else "model_missing"


class GuardedLlmClient:
    """Adds the concurrency semaphore and per-call timeout around any :class:`LlmClient`.

    For streaming, the timeout applies to each wait for the next chunk (no progress for
    ``timeout_s`` seconds), so long answers on slow hardware are not cut off.
    """

    def __init__(self, inner: LlmClient, concurrency: int, timeout_s: float) -> None:
        self._inner = inner
        self._sem = asyncio.Semaphore(concurrency)
        self._timeout_s = timeout_s

    async def chat(
        self,
        messages: list[LlmMessage],
        *,
        tools: list[ToolSpec] | None = None,
        json_schema: dict[str, Any] | None = None,
        temperature: float | None = None,
    ) -> LlmResponse:
        async with self._sem:
            try:
                async with asyncio.timeout(self._timeout_s):
                    return await self._inner.chat(
                        messages, tools=tools, json_schema=json_schema, temperature=temperature
                    )
            except TimeoutError as exc:
                raise LlmTimeoutError() from exc

    async def chat_stream(
        self, messages: list[LlmMessage], *, tools: list[ToolSpec] | None = None
    ) -> AsyncIterator[LlmChunk]:
        async with self._sem:
            stream = self._inner.chat_stream(messages, tools=tools)
            try:
                while True:
                    try:
                        async with asyncio.timeout(self._timeout_s):
                            chunk = await anext(stream)
                    except StopAsyncIteration:
                        return
                    except TimeoutError as exc:
                        raise LlmTimeoutError() from exc
                    yield chunk
            finally:
                aclose = getattr(stream, "aclose", None)
                if aclose is not None:
                    await aclose()

    async def health(self) -> str:
        return await self._inner.health()
