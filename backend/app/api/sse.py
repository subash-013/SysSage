"""SSE framing: heartbeats and exactly one terminal event, cancellation on disconnect."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import AsyncGenerator, AsyncIterator

from app.schemas.stream import PING_FRAME, StreamEvent, error_event

logger = logging.getLogger(__name__)


async def sse_frames(
    source: AsyncIterator[StreamEvent], heartbeat_s: float
) -> AsyncGenerator[str, None]:
    """Encode ``source`` as SSE frames, sending ``: ping`` comments while it is idle.

    The source runs in its own task so a heartbeat timeout never cancels it. If the consumer
    goes away (client disconnect) the task is cancelled. Guarantees one terminal event.
    """
    queue: asyncio.Queue[StreamEvent | None] = asyncio.Queue()

    async def produce() -> None:
        try:
            async for event in source:
                await queue.put(event)
        except Exception:
            logger.exception("stream source crashed")
            await queue.put(error_event("internal_error", "Something went wrong on the server."))
        finally:
            await queue.put(None)

    task = asyncio.create_task(produce())
    terminal_sent = False
    try:
        while True:
            try:
                queued_event = await asyncio.wait_for(queue.get(), timeout=heartbeat_s)
            except TimeoutError:
                yield PING_FRAME
                continue
            if queued_event is None:
                break
            if terminal_sent:
                continue
            terminal_sent = terminal_sent or queued_event.terminal
            yield queued_event.encode()
        if not terminal_sent:
            yield error_event("internal_error", "The response ended unexpectedly.").encode()
    finally:
        if not task.done():
            task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
