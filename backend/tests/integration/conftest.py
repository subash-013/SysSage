from __future__ import annotations

import json
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

import httpx
import pytest

from app.config import Settings
from app.dependencies import Container
from app.main import create_app
from tests.conftest import FakeLlm, fixed_clock

SseEvent = tuple[str, dict[str, Any]]


def parse_sse(body: str) -> list[SseEvent]:
    events: list[SseEvent] = []
    for block in body.split("\n\n"):
        lines = [line for line in block.split("\n") if line and not line.startswith(":")]
        if not lines:
            continue
        name = next(line[7:] for line in lines if line.startswith("event: "))
        payload_text = next(line[6:] for line in lines if line.startswith("data: "))
        events.append((name, json.loads(payload_text)))
    return events


class Api:
    def __init__(self, client: httpx.AsyncClient, container: Container, llm: FakeLlm) -> None:
        self.client = client
        self.container = container
        self.llm = llm

    async def new_session(self) -> str:
        resp = await self.client.post("/api/v1/sessions")
        assert resp.status_code == 201
        return str(resp.json()["id"])

    async def chat(self, session_id: str, message: str) -> tuple[httpx.Response, list[SseEvent]]:
        resp = await self.client.post(
            f"/api/v1/sessions/{session_id}/chat", json={"message": message}
        )
        return resp, (parse_sse(resp.text) if resp.status_code == 200 else [])


ApiFactory = Callable[..., Any]


@pytest.fixture
async def make_api(settings: Settings) -> AsyncIterator[Callable[..., Api]]:
    created: list[tuple[httpx.AsyncClient, Container]] = []

    def factory(llm: FakeLlm | None = None, app_settings: Settings | None = None) -> Api:
        fake = llm or FakeLlm()
        app = create_app(app_settings or settings, fake, fixed_clock)
        client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
        container: Container = app.state.container
        created.append((client, container))
        return Api(client, container, fake)

    yield factory
    for client, container in created:
        await client.aclose()
        await container.aclose()


@pytest.fixture
def spa_dir(tmp_path: Path) -> Path:
    root = tmp_path / "dist"
    (root / "assets").mkdir(parents=True)
    (root / "index.html").write_text("<html><body>SYSSAGE SPA</body></html>")
    (root / "assets" / "app.js").write_text("console.log('x')")
    (tmp_path / "secret.txt").write_text("secret")
    return root
