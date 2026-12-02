"""LLM tool loop (SPEC 10.6): the loop lives here, Ollama is called statelessly."""

from __future__ import annotations

import json
import logging
import re
from collections.abc import AsyncIterator
from dataclasses import dataclass, field

from app.errors import LlmRequestError, LlmTimeoutError, LlmUnavailableError
from app.llm.client import LlmClient
from app.llm.schemas import LlmMessage, ToolCall
from app.schemas.stream import StreamEvent, reset_event, status_event, token_event
from app.services.diagnostic_feedback import (
    FAILURE_EXPLANATION_PROMPT,
    diagnostic_failure_message,
)
from app.services.live_diagnostics import NO_LIVE_EVIDENCE
from app.services.tools import ToolRunner

logger = logging.getLogger(__name__)

_CITATION_GROUP_RE = re.compile(r"\[([^\]]*\bE\d+[^\]]*)\]")
_EVENT_ID_RE = re.compile(r"\bE(\d+)\b")
NO_ANSWER_TEXT = "I could not produce an answer from the available evidence. Please try again."
UNVERIFIED_CITATION_TEXT = (
    "The answer referenced event evidence that was not retrieved, so it could not be verified. "
    "Please try again."
)
DUPLICATE_TOOL_MESSAGE = (
    "This exact tool call was already made. Use the earlier result or answer with the "
    "evidence you have."
)
MAX_LIVE_CALLS = 6


def extract_citations(text: str) -> list[int]:
    """Event IDs cited as ``[E123]`` (or ``[E1, E2]``), in order of first appearance."""
    ids: dict[int, None] = {}
    for group in _CITATION_GROUP_RE.findall(text):
        for raw in _EVENT_ID_RE.findall(group):
            ids[int(raw)] = None
    return list(ids)


def parse_text_tool_calls(text: str, known: set[str]) -> list[ToolCall]:
    """Some models print a tool call as JSON text instead of using the tool-call channel."""
    try:
        parsed = json.loads(text.strip())
    except json.JSONDecodeError:
        return []
    candidates = parsed if isinstance(parsed, list) else [parsed]
    calls: list[ToolCall] = []
    for candidate in candidates:
        if not isinstance(candidate, dict):
            return []
        name = candidate.get("name") or candidate.get("function")
        args = candidate.get("parameters", candidate.get("arguments", {}))
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except json.JSONDecodeError:
                return []
        if not isinstance(name, str) or name not in known or not isinstance(args, dict):
            return []
        calls.append(ToolCall(name=name, arguments=args))
    return calls


def _hold_trailing_json(text: str, before: str, tail: list[str]) -> list[str]:
    """Pass prose through, but withhold anything from a line-initial ``{`` (a printed tool call).

    ``before`` is the text already seen, so a newline and ``{`` may arrive in separate chunks.
    """
    if tail:
        tail.append(text)
        return []
    prefix = before[-1:] or "\n"
    match = re.search(r"\n[ \t]*\{", prefix + text)
    if match is None:
        return [text]
    start = match.end() - 1 - len(prefix)
    if start < 0:
        return [text]
    tail.append(text[start:])
    return [text[:start]] if text[:start] else []


@dataclass
class OrchestratorResult:
    answer: str
    cited_ids: list[int] = field(default_factory=list)
    tool_steps: int = 0


class Orchestrator:
    def __init__(self, llm: LlmClient, tools: ToolRunner, max_steps: int) -> None:
        self._llm = llm
        self._tools = tools
        self._max_steps = max_steps

    async def run(
        self, messages: list[LlmMessage], known_ids: set[int], *, live: bool = False
    ) -> AsyncIterator[StreamEvent | OrchestratorResult]:
        """Yield status/token events, then one :class:`OrchestratorResult`."""
        known = set(known_ids)
        seen_calls: set[str] = set()
        answer_parts: list[str] = []
        tools_enabled = True
        steps_used = 0
        live_calls = 0
        retrieved = False
        failures: list[str] = []
        notices: set[str] = set()

        step = 0
        while step <= self._max_steps:
            use_tools = (
                tools_enabled
                and step < self._max_steps
                and (not live or live_calls < MAX_LIVE_CALLS)
            )
            text = ""
            calls: list[ToolCall] = []
            try:
                async for step_output in self._stream_step(
                    messages,
                    use_tools,
                    bool(answer_parts),
                    live=live,
                    emit_text=not live or retrieved,
                ):
                    if isinstance(step_output, StreamEvent):
                        if step_output.event == "reset":
                            answer_parts.clear()
                        yield step_output
                    else:
                        text, calls = step_output
            except LlmRequestError:
                if not use_tools:
                    raise
                logger.warning("model rejected tools; continuing without them")
                tools_enabled = False
                continue

            if text and (not live or retrieved):
                answer_parts.append(("\n\n" if answer_parts else "") + text)
            if not calls or not use_tools:
                if live and not retrieved:
                    text = NO_LIVE_EVIDENCE
                    if failures:
                        text = await self._explain_failure(messages, failures)
                    answer_parts.append(text)
                    yield token_event(text)
                break

            steps_used += 1
            messages.append(
                {
                    "role": "assistant",
                    "content": text,
                    "tool_calls": [
                        {
                            "function": {
                                "name": requested.name,
                                "arguments": requested.arguments,
                            }
                        }
                        for requested in calls
                    ],
                }
            )
            for call in calls:
                if live and live_calls >= MAX_LIVE_CALLS:
                    notices.add(
                        "Live diagnostic call limit reached; additional requested calls "
                        "were not executed."
                    )
                    messages.append(
                        {
                            "role": "tool",
                            "tool_name": call.name,
                            "content": json.dumps({"error": "Live diagnostic call limit reached."}),
                        }
                    )
                    continue
                key = f"{call.name}:{json.dumps(call.arguments, sort_keys=True, default=str)}"
                if key in seen_calls:
                    content = json.dumps({"error": DUPLICATE_TOOL_MESSAGE})
                else:
                    seen_calls.add(key)
                    label = call.name
                    if live and call.name == "get_live_system":
                        label += f": {call.arguments.get('probe', '')}"
                    yield status_event("tool", f"Looking up more data ({label})…")
                    result = await self._tools.run(call, live=live)
                    content = result.content
                    if result.is_error:
                        error = str(json.loads(content).get("error", "Retrieval failed"))
                        logger.warning(
                            "diagnostic retrieval failed", extra={"tool": call.name, "error": error}
                        )
                        explanation = diagnostic_failure_message(error)
                        if explanation not in failures:
                            failures.append(explanation)
                        content = json.dumps({"error": explanation})
                        yield status_event(
                            "tool", "This check could not complete; checking alternatives…"
                        )
                    if live:
                        live_calls += 1
                        notices.update(result.notices)
                        retrieved = retrieved or not result.is_error
                    known.update(result.event_ids)
                messages.append({"role": "tool", "tool_name": call.name, "content": content})
            step += 1

        if failures and (not live or retrieved):
            notice = "\n\nCheck limitations:\n" + "\n".join(
                f"- {failure}" for failure in failures[:3]
            )
            answer_parts.append(notice)
            yield token_event(notice)
        if live and notices:
            notice = "\n\nRetrieval limits:\n" + "\n".join(
                f"- {notice_text}" for notice_text in sorted(notices)
            )
            answer_parts.append(notice)
            yield token_event(notice)
        answer = "".join(answer_parts).strip() or NO_ANSWER_TEXT
        cited = extract_citations(answer)
        unknown = set(cited) - known
        if unknown:
            logger.warning(
                "answer cited events outside retrieved evidence",
                extra={"event_ids": sorted(unknown)},
            )
            answer = UNVERIFIED_CITATION_TEXT
            cited = []
            yield reset_event()
            yield token_event(answer)
        yield OrchestratorResult(answer=answer, cited_ids=cited, tool_steps=steps_used)

    async def _explain_failure(self, messages: list[LlmMessage], failures: list[str]) -> str:
        question = next(
            (
                message.get("content", "")
                for message in reversed(messages)
                if message["role"] == "user"
            ),
            "",
        )
        prompt: list[LlmMessage] = [
            {"role": "system", "content": FAILURE_EXPLANATION_PROMPT},
            {
                "role": "user",
                "content": f"ORIGINAL QUESTION:\n{question}\n\nCHECK LIMITATIONS:\n"
                + "\n".join(failures[:3]),
            },
        ]
        explanation = ""
        try:
            async for step_output in self._stream_step(
                prompt, False, False, live=True, emit_text=False
            ):
                if not isinstance(step_output, StreamEvent):
                    explanation = step_output[0].strip()
        except (LlmRequestError, LlmTimeoutError, LlmUnavailableError):
            logger.warning("model could not explain diagnostic failure", exc_info=True)
        return explanation or " ".join(failures[:3])

    async def stream_plain(self, messages: list[LlmMessage]) -> AsyncIterator[StreamEvent | str]:
        """Stream a plain model reply (no tools); the last item is the full text."""
        parts: list[str] = []
        async for chunk in self._llm.chat_stream(messages, tools=None):
            if chunk.text:
                parts.append(chunk.text)
                yield token_event(chunk.text)
        yield "".join(parts).strip()

    async def _stream_step(
        self,
        messages: list[LlmMessage],
        use_tools: bool,
        has_prior_text: bool,
        *,
        live: bool = False,
        emit_text: bool = True,
    ) -> AsyncIterator[StreamEvent | tuple[str, list[ToolCall]]]:
        """One LLM call. Streams text as tokens; returns (text, tool_calls) as the last item."""
        all_specs = self._tools.specs(live=live)
        specs = all_specs if use_tools else None
        tool_names = {spec["function"]["name"] for spec in all_specs}
        text_parts: list[str] = []
        calls: list[ToolCall] = []
        held: list[str] = []  # text held back while it might be a JSON-encoded tool call
        mode = "undecided"  # undecided | stream | hold
        emitted_any = False

        tail: list[str] = []  # streamed text from a line-initial "{" on, until we know what it is

        async for chunk in self._llm.chat_stream(messages, tools=specs):
            calls.extend(chunk.tool_calls)
            if not chunk.text:
                continue
            text_parts.append(chunk.text)
            if mode == "undecided":
                stripped = chunk.text.lstrip()
                if not stripped:
                    held.append(chunk.text)
                    continue
                mode = "hold" if use_tools and stripped[0] in "{[" else "stream"
                if mode == "stream":
                    pending = "".join(held) + chunk.text
                    held.clear()
                    if has_prior_text and not emitted_any:
                        yield token_event("\n\n")
                    emitted_any = True
                    if emit_text:
                        for out in _hold_trailing_json(pending, "", tail):
                            yield token_event(out)
                else:
                    held.append(chunk.text)
            elif mode == "stream":
                if emit_text:
                    for out in _hold_trailing_json(chunk.text, "".join(text_parts[:-1]), tail):
                        yield token_event(out)
            else:
                held.append(chunk.text)

        text = "".join(text_parts)
        if mode == "hold":
            parsed = parse_text_tool_calls(text, tool_names)
            if parsed:
                calls.extend(parsed)
                text = ""
            elif text and emit_text:
                if has_prior_text:
                    yield token_event("\n\n")
                yield token_event(text)
        elif tail:
            held_text = "".join(tail)
            try:
                _, end = json.JSONDecoder().raw_decode(held_text)
            except json.JSONDecodeError:
                end = len(held_text)
            parsed = parse_text_tool_calls(held_text[:end], tool_names)
            if parsed:
                calls.extend(parsed)
                before = text[: text.rfind(held_text)]
                if use_tools:
                    # The prose so far was a provisional answer; a better one follows the retrieval.
                    if emit_text and before.strip():
                        yield reset_event()
                    text = ""
                else:
                    rest = held_text[end:].strip()
                    text = before.rstrip()
                    if rest:
                        text = f"{text}\n\n{rest}" if text else rest
                        yield token_event(f"\n\n{rest}")
            else:
                yield token_event(held_text)
        if not use_tools:
            calls = []
        yield text, calls
