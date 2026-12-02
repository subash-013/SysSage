import { API_BASE, readErrorInfo } from './client';
import type { StreamEvent, TerminalStreamEvent, TimeWindow } from './types';

export interface RawSseEvent {
  event: string;
  data: string;
}

export interface SseParser {
  /** Feed a decoded text chunk; returns every event completed by it. */
  feed(chunk: string): RawSseEvent[];
  /** Call at end of stream; dispatches a trailing event that lacked its blank line. */
  flush(): RawSseEvent[];
}

/** Incremental Server-Sent-Events parser: buffers partial chunks and partial lines. */
export function createSseParser(): SseParser {
  let buffer = '';
  let eventName = '';
  let dataLines: string[] = [];

  const dispatch = (out: RawSseEvent[]): void => {
    if (dataLines.length > 0) {
      out.push({ event: eventName || 'message', data: dataLines.join('\n') });
    }
    eventName = '';
    dataLines = [];
  };

  const processLine = (line: string, out: RawSseEvent[]): void => {
    if (line === '') {
      dispatch(out);
      return;
    }
    if (line.startsWith(':')) return;
    const colon = line.indexOf(':');
    const field = colon === -1 ? line : line.slice(0, colon);
    let value = colon === -1 ? '' : line.slice(colon + 1);
    if (value.startsWith(' ')) value = value.slice(1);
    if (field === 'event') eventName = value;
    else if (field === 'data') dataLines.push(value);
  };

  return {
    feed(chunk) {
      const out: RawSseEvent[] = [];
      buffer += chunk;
      // A trailing "\r" may be the first half of "\r\n"; keep it for the next chunk.
      const pendingCr = buffer.endsWith('\r');
      const text = pendingCr ? buffer.slice(0, -1) : buffer;
      const lines = text.split(/\r\n|\n|\r/);
      buffer = (lines.pop() ?? '') + (pendingCr ? '\r' : '');
      for (const line of lines) processLine(line, out);
      return out;
    },
    flush() {
      const out: RawSseEvent[] = [];
      const rest = buffer.replace(/\r$/, '');
      buffer = '';
      if (rest !== '') processLine(rest, out);
      dispatch(out);
      return out;
    },
  };
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function asString(value: unknown, fallback = ''): string {
  return typeof value === 'string' ? value : fallback;
}

function asNumberArray(value: unknown): number[] {
  return Array.isArray(value)
    ? value.filter((entry): entry is number => typeof entry === 'number')
    : [];
}

function asWindow(value: unknown): TimeWindow | undefined {
  if (!isRecord(value)) return undefined;
  return {
    start: asString(value.start),
    end: asString(value.end),
    assumed: value.assumed === true,
  };
}

const malformed: StreamEvent = {
  type: 'error',
  code: 'invalid_event',
  message: 'Received a malformed response from the server.',
};

/** Converts a raw SSE event to a typed one; unknown event names are ignored (null). */
export function toStreamEvent(raw: RawSseEvent): StreamEvent | null {
  if (!['status', 'meta', 'token', 'reset', 'done', 'error'].includes(raw.event)) return null;
  let payload: unknown;
  try {
    payload = JSON.parse(raw.data);
  } catch {
    return malformed;
  }
  if (!isRecord(payload)) return malformed;

  switch (raw.event) {
    case 'status':
      return {
        type: 'status',
        stage: asString(payload.stage),
        message: asString(payload.message),
      };
    case 'meta': {
      const topics = Array.isArray(payload.topics)
        ? payload.topics.filter((topic): topic is string => typeof topic === 'string')
        : [];
      return { type: 'meta', window: asWindow(payload.window), topics };
    }
    case 'token':
      return typeof payload.text === 'string' ? { type: 'token', text: payload.text } : malformed;
    case 'reset':
      return { type: 'reset' };
    case 'done':
      return {
        type: 'done',
        messageId: typeof payload.message_id === 'number' ? payload.message_id : null,
        eventIds: asNumberArray(payload.event_ids),
      };
    default:
      return {
        type: 'error',
        code: asString(payload.code, 'internal_error'),
        message: asString(payload.message, 'Something went wrong.'),
      };
  }
}

export function isTerminal(event: StreamEvent): event is TerminalStreamEvent {
  return event.type === 'done' || event.type === 'error';
}

function errorEvent(code: string, message: string): StreamEvent {
  return { type: 'error', code, message };
}

/**
 * POSTs a chat message and yields typed SSE events. Failures (HTTP, network, truncated stream)
 * are surfaced as a final `error` event. If `signal` aborts, the generator just ends.
 */
export async function* streamChat(
  sessionId: string,
  message: string,
  signal?: AbortSignal,
): AsyncGenerator<StreamEvent, void, undefined> {
  let response: Response;
  try {
    response = await fetch(`${API_BASE}/sessions/${encodeURIComponent(sessionId)}/chat`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', Accept: 'text/event-stream' },
      body: JSON.stringify({ message }),
      signal,
    });
  } catch {
    if (!signal?.aborted) yield errorEvent('network_error', 'Could not reach the SysSage server.');
    return;
  }

  if (!response.ok) {
    const errorInfo = await readErrorInfo(response);
    yield errorEvent(errorInfo.code, errorInfo.message);
    return;
  }
  if (!response.body) {
    yield errorEvent('invalid_response', 'The server returned an empty response.');
    return;
  }

  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  const parser = createSseParser();

  try {
    for (;;) {
      const { done, value } = await reader.read();
      const raws = done ? parser.flush() : parser.feed(decoder.decode(value, { stream: true }));
      for (const raw of raws) {
        const event = toStreamEvent(raw);
        if (!event) continue;
        yield event;
        if (isTerminal(event)) return;
      }
      if (done) break;
    }
    yield errorEvent('stream_interrupted', 'The connection closed before the answer finished.');
  } catch {
    if (!signal?.aborted) {
      yield errorEvent('stream_interrupted', 'The connection was lost while receiving the answer.');
    }
  } finally {
    await reader.cancel().catch(() => undefined);
  }
}
