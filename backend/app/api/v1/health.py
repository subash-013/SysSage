"""Health endpoint: daemon liveness, events DB and Ollama reachability."""

from __future__ import annotations

import time

from fastapi import APIRouter

from app.dependencies import ContainerDep
from app.schemas.chat import HealthOut

router = APIRouter(tags=["health"])


@router.get("/health")
async def health(container: ContainerDep) -> HealthOut:
    events_db = await container.events_repo.status()
    last_ts = await container.events_repo.last_metric_ts() if events_db == "ok" else None
    ollama = await container.llm.health()
    ok = events_db == "ok" and ollama == "ok"
    return HealthOut(
        status="ok" if ok else "degraded",
        events_db=events_db,
        last_metric_ts=last_ts,
        ollama=ollama,
        server_time=int(time.time()),
    )
