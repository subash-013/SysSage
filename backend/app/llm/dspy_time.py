"""DSPy-based time-window and topic extraction (replaces the hand-written JSON prompt)."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime
from typing import Literal

import dspy

from app.llm.schemas import WindowGuess

logger = logging.getLogger(__name__)

TopicName = Literal[
    "cpu", "memory", "disk", "network", "services", "kernel", "process", "security", "all"
]


class ExtractTimeWindow(dspy.Signature):  # type: ignore[misc]
    """Convert a user's question about a Linux machine into a time window and topics.

    Resolve relative phrases ("past 2 days", "yesterday", "between 1pm and 2pm") against `now`,
    in the given timezone. Never return a window that ends after `now`. Use `previous_window`
    only when the question refers to it (for example "an hour earlier" or "and the network?"),
    and then set `relative_to_previous` to true. Use the topic "all" for general health questions.
    """

    now: str = dspy.InputField(desc="current local time, ISO8601 with UTC offset")
    weekday: str = dspy.InputField(desc="current weekday name")
    timezone: str = dspy.InputField(desc="IANA timezone of the user")
    previous_window: str = dspy.InputField(desc="previous window as 'start to end', or 'none'")
    question: str = dspy.InputField()
    start: str = dspy.OutputField(desc="window start, ISO8601 with UTC offset")
    end: str = dspy.OutputField(desc="window end, ISO8601 with UTC offset")
    topics: list[TopicName] = dspy.OutputField(desc="topics the question is about")
    relative_to_previous: bool = dspy.OutputField(
        desc="true if the question refers to the previous window"
    )


def _ollama_openai_base(host: str) -> str:
    return host.rstrip("/") + "/v1"


class DspyWindowModel:
    """Runs the ``ExtractTimeWindow`` signature against the local Ollama server."""

    def __init__(self, host: str, model: str, timeout_s: float, concurrency: int = 1) -> None:
        self._lm = dspy.LM(
            f"ollama_chat/{model}",
            api_base=_ollama_openai_base(host),
            temperature=0,
            cache=False,
            num_retries=0,
            timeout=timeout_s,
        )
        self._predict = dspy.Predict(ExtractTimeWindow)
        self._timeout_s = timeout_s
        self._slots = asyncio.Semaphore(concurrency)

    async def guess(
        self,
        question: str,
        now: datetime,
        timezone: str,
        previous_window: tuple[datetime, datetime] | None,
    ) -> WindowGuess | None:
        previous = (
            f"{previous_window[0].isoformat()} to {previous_window[1].isoformat()}"
            if previous_window
            else "none"
        )
        try:
            async with self._slots:
                with dspy.context(lm=self._lm):
                    result = await asyncio.wait_for(
                        self._predict.acall(
                            now=now.isoformat(),
                            weekday=now.strftime("%A"),
                            timezone=timezone,
                            previous_window=previous,
                            question=question,
                        ),
                        timeout=self._timeout_s,
                    )
            return WindowGuess(
                start=str(result.start),
                end=str(result.end),
                topics=[str(topic) for topic in result.topics],
                relative_to_previous=bool(result.relative_to_previous),
            )
        except Exception as exc:  # DSPy surfaces LM, parse and timeout failures separately
            logger.warning("dspy time extraction failed", extra={"error": str(exc)[:200]})
            return None
