from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from app.errors import LlmRequestError, LlmTimeoutError
from app.llm.dspy_routing import DspyRouter


class Prediction:
    def __init__(self, value: str, delay: float = 0) -> None:
        self.value = value
        self.delay = delay
        self.received: tuple[str, str] | None = None

    async def acall(self, *, question: str, conversation: str) -> SimpleNamespace:
        self.received = (question, conversation)
        await asyncio.sleep(self.delay)
        return SimpleNamespace(route=self.value)


@pytest.mark.parametrize("route", ["current", "historical", "change", "unsupported"])
async def test_dspy_router_uses_question_context_and_typed_route(route: str) -> None:
    router = DspyRouter("http://127.0.0.1:11434", "test", 1, 1)
    prediction = Prediction(route)
    router._predict = prediction
    assert await router.classify("and GPU 1?", "user: current temperature") == route
    assert prediction.received == ("and GPU 1?", "user: current temperature")


async def test_router_rejects_invalid_prediction_and_timeout() -> None:
    router = DspyRouter("http://127.0.0.1:11434", "test", 0.001, 1)
    router._predict = Prediction("safe-to-execute")
    with pytest.raises(LlmRequestError, match="no command was run"):
        await router.classify("question", "")
    router._predict = Prediction("current", 0.1)
    with pytest.raises(LlmTimeoutError, match="no command was run"):
        await router.classify("question", "")
