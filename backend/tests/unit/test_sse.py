from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator

from app.api.sse import sse_frames
from app.schemas.stream import StreamEvent, done_event, status_event, token_event


async def gen(*scripted: StreamEvent | float | Exception) -> AsyncIterator[StreamEvent]:
    for entry in scripted:
        if isinstance(entry, Exception):
            raise entry
        if isinstance(entry, float):
            await asyncio.sleep(entry)
        else:
            yield entry


async def frames(source: AsyncIterator[StreamEvent], hb: float = 0.05) -> list[str]:
    return [frame async for frame in sse_frames(source, hb)]


def test_event_encoding() -> None:
    assert token_event("héllo\n").encode() == 'event: token\ndata: {"text": "héllo\\n"}\n\n'
    assert not status_event("a", "b").terminal and done_event(1, []).terminal


async def test_ping_heartbeats_during_idle_and_single_terminal() -> None:
    out = await frames(gen(status_event("s", "m"), 0.2, token_event("x"), done_event(1, [2])))
    assert out[0].startswith("event: status")
    assert out.count(": ping\n\n") >= 2
    assert out[-1].startswith("event: done")
    assert sum(frame.startswith(("event: done", "event: error")) for frame in out) == 1


async def test_events_after_terminal_are_dropped() -> None:
    out = await frames(gen(done_event(1, []), token_event("late"), done_event(2, [])))
    assert len(out) == 1 and out[0].startswith("event: done")


async def test_source_crash_becomes_error_event() -> None:
    out = await frames(gen(status_event("s", "m"), RuntimeError("boom")))
    assert out[-1].startswith("event: error") and "internal_error" in out[-1]


async def test_missing_terminal_is_added() -> None:
    out = await frames(gen(token_event("x")))
    assert out[-1].startswith("event: error")


async def test_consumer_disconnect_cancels_source() -> None:
    cancelled = asyncio.Event()

    async def source() -> AsyncIterator[StreamEvent]:
        try:
            yield status_event("s", "m")
            await asyncio.sleep(30)
            yield done_event(1, [])
        except asyncio.CancelledError:
            cancelled.set()
            raise

    stream = sse_frames(source(), 10)
    first = await anext(stream)
    assert first.startswith("event: status")
    await stream.aclose()
    await asyncio.wait_for(cancelled.wait(), 1)
