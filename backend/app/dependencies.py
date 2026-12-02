"""Composition root and FastAPI dependency providers."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Annotated

from fastapi import Depends, Request

from app.config import Settings
from app.db.chat_repo import ChatRepo
from app.db.events_repo import EventsRepo
from app.db.sqlite import ChatDb, EventsDb
from app.llm.client import GuardedLlmClient, LlmClient, OllamaClient
from app.llm.dspy_routing import DspyRouter, RoutingModel
from app.llm.schemas import WindowModel
from app.services.chat_service import ChatService
from app.services.gatherer import Gatherer
from app.services.orchestrator import Orchestrator
from app.services.session_service import SessionService
from app.services.system_probes import SystemProbes
from app.services.time_extractor import TimeExtractor
from app.services.tools import ToolRunner


@dataclass
class Container:
    settings: Settings
    events_db: EventsDb
    chat_db: ChatDb
    events_repo: EventsRepo
    llm: LlmClient
    sessions: SessionService
    chat: ChatService
    ollama: OllamaClient | None = None

    async def aclose(self) -> None:
        try:
            if self.ollama is not None:
                await self.ollama.aclose()
        finally:
            self.events_db.close()
            self.chat_db.close()


def build_container(
    settings: Settings,
    llm: LlmClient | None = None,
    clock: Callable[[], datetime] | None = None,
) -> Container:
    events_db = EventsDb(settings.events_db_path)
    chat_db = ChatDb(settings.chat_db_path)
    events_repo = EventsRepo(events_db)
    chat_repo = ChatRepo(chat_db, settings.timezone)

    ollama: OllamaClient | None = None
    if llm is None:
        ollama = OllamaClient(
            settings.ollama_host,
            settings.ollama_model,
            settings.llm_timeout_s,
            settings.ollama_num_ctx,
        )
        llm = ollama
    guarded: LlmClient = GuardedLlmClient(llm, settings.ollama_concurrency, settings.llm_timeout_s)

    window_model: WindowModel | None = None
    router: RoutingModel | None = None
    if ollama is not None and settings.use_dspy:
        from app.llm.dspy_time import DspyWindowModel

        window_model = DspyWindowModel(
            settings.ollama_host,
            settings.ollama_model,
            settings.llm_timeout_s,
            settings.ollama_concurrency,
        )
        router = DspyRouter(
            settings.ollama_host,
            settings.ollama_model,
            settings.llm_timeout_s,
            settings.ollama_concurrency,
        )

    probes = SystemProbes()
    tools = ToolRunner(
        events_repo, settings.tzinfo, settings.retention_events_days, clock, probes=probes
    )
    sessions = SessionService(chat_repo)
    chat = ChatService(
        settings,
        sessions,
        chat_repo,
        TimeExtractor(settings, guarded, clock, window_model),
        Gatherer(events_repo, settings.tzinfo),
        Orchestrator(guarded, tools, settings.max_tool_steps),
        probes=probes,
        clock=clock,
        router=router,
    )
    return Container(
        settings=settings,
        events_db=events_db,
        chat_db=chat_db,
        events_repo=events_repo,
        llm=guarded,
        sessions=sessions,
        chat=chat,
        ollama=ollama,
    )


def get_container(request: Request) -> Container:
    container: Container = request.app.state.container
    return container


ContainerDep = Annotated[Container, Depends(get_container)]
