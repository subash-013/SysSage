import { afterEach, describe, expect, it, vi } from 'vitest';
import { createSseParser, streamChat, toStreamEvent } from './stream';
import type { StreamEvent } from './types';

function parseAll(chunks: string[]) {
  const parser = createSseParser();
  const events = chunks.flatMap((chunk) => parser.feed(chunk));
  return [...events, ...parser.flush()];
}

describe('createSseParser', () => {
  it('parses a complete event', () => {
    expect(parseAll(['event: token\ndata: {"text":"hi"}\n\n'])).toEqual([
      { event: 'token', data: '{"text":"hi"}' },
    ]);
  });

  it('buffers events split across arbitrary chunk boundaries', () => {
    const wire = 'event: token\ndata: {"text":"Hel"}\n\nevent: token\ndata: {"text":"lo"}\n\n';
    for (let cut = 1; cut < wire.length; cut++) {
      const events = parseAll([wire.slice(0, cut), wire.slice(cut)]);
      expect(events.map((e) => e.data)).toEqual(['{"text":"Hel"}', '{"text":"lo"}']);
    }
  });

  it('handles one-character chunks and CRLF split between chunks', () => {
    const wire = 'event: status\r\ndata: {"a":1}\r\n\r\n';
    expect(parseAll(wire.split(''))).toEqual([{ event: 'status', data: '{"a":1}' }]);
  });

  it('joins multi-line data with newlines', () => {
    expect(parseAll(['event: token\ndata: line one\ndata: line two\n\n'])).toEqual([
      { event: 'token', data: 'line one\nline two' },
    ]);
  });

  it('ignores comments and heartbeats', () => {
    expect(parseAll([': ping\n\n', ': another\nevent: token\ndata: {}\n\n'])).toEqual([
      { event: 'token', data: '{}' },
    ]);
  });

  it('defaults the event name to "message" and strips one leading space only', () => {
    expect(parseAll(['data:  two spaces\n\n'])).toEqual([
      { event: 'message', data: ' two spaces' },
    ]);
  });

  it('dispatches a trailing event on flush', () => {
    expect(parseAll(['event: done\ndata: {}'])).toEqual([{ event: 'done', data: '{}' }]);
  });
});

describe('toStreamEvent', () => {
  it('maps a reset event', () => {
    expect(toStreamEvent({ event: 'reset', data: '{}' })).toEqual({ type: 'reset' });
  });

  it('maps each typed event', () => {
    expect(
      toStreamEvent({ event: 'status', data: '{"stage":"gathering","message":"Working"}' }),
    ).toEqual({
      type: 'status',
      stage: 'gathering',
      message: 'Working',
    });
    expect(
      toStreamEvent({
        event: 'meta',
        data: '{"window":{"start":"a","end":"b","assumed":true},"topics":["memory"]}',
      }),
    ).toEqual({
      type: 'meta',
      window: { start: 'a', end: 'b', assumed: true },
      topics: ['memory'],
    });
    expect(toStreamEvent({ event: 'token', data: '{"text":"x"}' })).toEqual({
      type: 'token',
      text: 'x',
    });
    expect(toStreamEvent({ event: 'done', data: '{"message_id":7,"event_ids":[1,2]}' })).toEqual({
      type: 'done',
      messageId: 7,
      eventIds: [1, 2],
    });
    expect(
      toStreamEvent({ event: 'error', data: '{"code":"llm_unavailable","message":"down"}' }),
    ).toEqual({ type: 'error', code: 'llm_unavailable', message: 'down' });
  });

  it('ignores unknown event names and turns bad JSON into an error event', () => {
    expect(toStreamEvent({ event: 'custom', data: '{}' })).toBeNull();
    expect(toStreamEvent({ event: 'token', data: 'not json' })).toMatchObject({
      type: 'error',
      code: 'invalid_event',
    });
  });
});

function sseResponse(chunks: string[], init?: ResponseInit): Response {
  const encoder = new TextEncoder();
  const body = new ReadableStream<Uint8Array>({
    start(controller) {
      for (const chunk of chunks) controller.enqueue(encoder.encode(chunk));
      controller.close();
    },
  });
  return new Response(body, {
    status: 200,
    headers: { 'Content-Type': 'text/event-stream' },
    ...init,
  });
}

async function collect(iterable: AsyncIterable<StreamEvent>): Promise<StreamEvent[]> {
  const out: StreamEvent[] = [];
  for await (const event of iterable) out.push(event);
  return out;
}

describe('streamChat', () => {
  afterEach(() => vi.unstubAllGlobals());

  it('yields typed events from a chunked stream and stops at the terminal event', async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValue(
        sseResponse([
          ': ping\n\nevent: status\ndata: {"stage":"gathering","mess',
          'age":"Go"}\n\nevent: token\ndata: {"text":"Hi"}\n\n',
          'event: done\ndata: {"message_id":3,"event_ids":[9]}\n\n',
          'event: token\ndata: {"text":"ignored"}\n\n',
        ]),
      );
    vi.stubGlobal('fetch', fetchMock);

    const events = await collect(streamChat('abc', 'hello'));

    expect(events).toEqual([
      { type: 'status', stage: 'gathering', message: 'Go' },
      { type: 'token', text: 'Hi' },
      { type: 'done', messageId: 3, eventIds: [9] },
    ]);
    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(url).toBe('/api/v1/sessions/abc/chat');
    expect(init.method).toBe('POST');
    expect(init.body).toBe('{"message":"hello"}');
  });

  it('surfaces a server error event', async () => {
    vi.stubGlobal(
      'fetch',
      vi
        .fn()
        .mockResolvedValue(
          sseResponse(['event: error\ndata: {"code":"llm_timeout","message":"Too slow"}\n\n']),
        ),
    );
    expect(await collect(streamChat('abc', 'hi'))).toEqual([
      { type: 'error', code: 'llm_timeout', message: 'Too slow' },
    ]);
  });

  it('turns a non-200 response into an error event using the API error schema', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(
        new Response('{"error":{"code":"session_not_found","message":"No such session"}}', {
          status: 404,
        }),
      ),
    );
    expect(await collect(streamChat('nope', 'hi'))).toEqual([
      { type: 'error', code: 'session_not_found', message: 'No such session' },
    ]);
  });

  it('falls back to a generic error when the error body is not JSON', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response('boom', { status: 502 })));
    const [event] = await collect(streamChat('abc', 'hi'));
    expect(event).toMatchObject({ type: 'error', code: 'http_error' });
  });

  it('reports a stream that closes without a terminal event', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(sseResponse(['event: token\ndata: {"text":"x"}\n\n'])),
    );
    const events = await collect(streamChat('abc', 'hi'));
    expect(events.at(-1)).toMatchObject({ type: 'error', code: 'stream_interrupted' });
  });

  it('reports network failures as an error event', async () => {
    vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new TypeError('failed')));
    expect(await collect(streamChat('abc', 'hi'))).toEqual([
      { type: 'error', code: 'network_error', message: 'Could not reach the SysSage server.' },
    ]);
  });

  it('ends silently when aborted', async () => {
    const controller = new AbortController();
    vi.stubGlobal(
      'fetch',
      vi.fn().mockImplementation(() => {
        controller.abort();
        return Promise.reject(new DOMException('Aborted', 'AbortError'));
      }),
    );
    expect(await collect(streamChat('abc', 'hi', controller.signal))).toEqual([]);
  });
});
