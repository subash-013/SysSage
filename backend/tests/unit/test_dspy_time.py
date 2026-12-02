from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

from app.llm.dspy_time import DspyWindowModel

NOW = datetime(2026, 10, 31, 4, 0, tzinfo=UTC)


def make_model(predict: Any) -> DspyWindowModel:
    model = DspyWindowModel("http://127.0.0.1:11434/", "llama3.1:latest", 5.0)
    model._predict = predict
    return model


class OkPredict:
    def __init__(self) -> None:
        self.kwargs: dict[str, Any] = {}

    async def acall(self, **kwargs: Any) -> SimpleNamespace:
        self.kwargs = kwargs
        return SimpleNamespace(
            start="2026-10-29T04:00:00+00:00",
            end="2026-10-31T04:00:00+00:00",
            topics=["cpu"],
            relative_to_previous=False,
        )


class BrokenPredict:
    async def acall(self, **kwargs: Any) -> SimpleNamespace:
        raise RuntimeError("model unreachable")


async def test_guess_maps_signature_outputs() -> None:
    predict = OkPredict()
    guess = await make_model(predict).guess("past 2 days", NOW, "UTC", None)
    assert guess is not None
    assert (guess.start, guess.topics, guess.relative_to_previous) == (
        "2026-10-29T04:00:00+00:00",
        ["cpu"],
        False,
    )
    assert predict.kwargs["previous_window"] == "none"
    assert predict.kwargs["weekday"] == "Saturday"


async def test_guess_returns_none_when_the_model_fails() -> None:
    assert await make_model(BrokenPredict()).guess("past 2 days", NOW, "UTC", None) is None


def test_lm_targets_the_ollama_openai_endpoint() -> None:
    model = make_model(OkPredict())
    assert model._lm.kwargs["api_base"] == "http://127.0.0.1:11434/v1"
