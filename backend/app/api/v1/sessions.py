"""Session endpoints."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Query, Response

from app.dependencies import ContainerDep
from app.schemas.session import MessageOut, RenameRequest, SessionOut

router = APIRouter(prefix="/sessions", tags=["sessions"])


@router.post("", status_code=201)
async def create_session(container: ContainerDep) -> SessionOut:
    return SessionOut.from_domain(await container.sessions.create())


@router.get("")
async def list_sessions(
    container: ContainerDep, limit: Annotated[int, Query(ge=1, le=200)] = 50
) -> list[SessionOut]:
    return [
        SessionOut.from_domain(session) for session in await container.sessions.list_sessions(limit)
    ]


@router.get("/{session_id}/messages")
async def list_messages(session_id: str, container: ContainerDep) -> list[MessageOut]:
    return [
        MessageOut.from_domain(message) for message in await container.sessions.messages(session_id)
    ]


@router.patch("/{session_id}")
async def rename_session(
    session_id: str, body: RenameRequest, container: ContainerDep
) -> SessionOut:
    return SessionOut.from_domain(await container.sessions.rename(session_id, body.title))


@router.delete("/{session_id}", status_code=204)
async def delete_session(session_id: str, container: ContainerDep) -> Response:
    await container.sessions.delete(session_id)
    return Response(status_code=204)
