"""Streaming chat endpoint (SSE over POST)."""

from __future__ import annotations

from fastapi import APIRouter
from fastapi.responses import StreamingResponse

from app.api.sse import sse_frames
from app.dependencies import ContainerDep
from app.schemas.chat import ChatRequest

router = APIRouter(tags=["chat"])


@router.post("/sessions/{session_id}/chat")
async def chat(session_id: str, body: ChatRequest, container: ContainerDep) -> StreamingResponse:
    message = container.chat.validate_message(body.message)
    await container.sessions.require(session_id)
    frames = sse_frames(container.chat.stream(session_id, message), container.settings.heartbeat_s)
    return StreamingResponse(
        frames,
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
