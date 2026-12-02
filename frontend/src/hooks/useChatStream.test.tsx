import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, renderHook, waitFor } from '@testing-library/react';
import type { ReactNode } from 'react';
import { MemoryRouter, useLocation } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { ApiError, createSession } from '../api/client';
import { messagesKey, sessionsKey } from '../api/queryKeys';
import { streamChat } from '../api/stream';
import type { ApiMessage, StreamEvent } from '../api/types';
import { routerFuture } from '../lib/routerFuture';
import { ChatStreamProvider } from '../stores/ChatStreamProvider';
import { useChatStream } from './useChatStream';

vi.mock('../api/stream', () => ({ streamChat: vi.fn() }));
vi.mock('../api/client', async () => ({
  ...(await vi.importActual<Record<string, unknown>>('../api/client')),
  createSession: vi.fn(),
}));

const streamChatMock = vi.mocked(streamChat);
const createSessionMock = vi.mocked(createSession);

/** A hand-driven event stream so tests can observe intermediate states. */
function channel() {
  const queue: StreamEvent[] = [];
  let wake: (() => void) | null = null;
  let closed = false;
  const notify = () => {
    wake?.();
    wake = null;
  };
  return {
    push(event: StreamEvent) {
      queue.push(event);
      notify();
    },
    close() {
      closed = true;
      notify();
    },
    async *iterate(signal?: AbortSignal): AsyncGenerator<StreamEvent, void, undefined> {
      for (;;) {
        if (signal?.aborted) return;
        const next = queue.shift();
        if (next) {
          yield next;
          continue;
        }
        if (closed) return;
        await new Promise<void>((resolve) => {
          wake = resolve;
          signal?.addEventListener('abort', () => resolve(), { once: true });
        });
      }
    },
  };
}

function setup(sessionId: string | undefined, cached?: ApiMessage[]) {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  if (sessionId && cached) queryClient.setQueryData(messagesKey(sessionId), cached);
  const invalidate = vi.spyOn(queryClient, 'invalidateQueries');

  function Wrapper({ children }: { children: ReactNode }) {
    return (
      <QueryClientProvider client={queryClient}>
        <ChatStreamProvider>
          <MemoryRouter
            future={routerFuture}
            initialEntries={[sessionId ? `/c/${sessionId}` : '/']}
          >
            {children}
          </MemoryRouter>
        </ChatStreamProvider>
      </QueryClientProvider>
    );
  }

  const view = renderHook(
    () => ({ stream: useChatStream(sessionId), path: useLocation().pathname }),
    { wrapper: Wrapper },
  );
  return { ...view, queryClient, invalidate };
}

const status = (message: string): StreamEvent => ({ type: 'status', stage: 'gathering', message });
const token = (text: string): StreamEvent => ({ type: 'token', text });
const done: StreamEvent = { type: 'done', messageId: 42, eventIds: [4412] };

const history: ApiMessage[] = [
  { id: 1, role: 'user', content: 'earlier', ts: 1, meta: null },
  { id: 2, role: 'assistant', content: 'earlier answer', ts: 2, meta: null },
];

beforeEach(() => {
  vi.clearAllMocks();
});

describe('useChatStream', () => {
  it('discards the provisional answer when the server sends a reset', async () => {
    const ch = channel();
    streamChatMock.mockImplementation((_id, _text, signal) => ch.iterate(signal));
    const { result } = setup('s1', history);
    act(() => result.current.stream.send('why slow?'));
    act(() => {
      ch.push(token('first draft'));
      ch.push({ type: 'reset' });
      ch.push(token('final answer'));
    });
    await waitFor(() => expect(result.current.stream.state?.assistantText).toBe('final answer'));
  });

  it('streams status then tokens, then moves the exchange into the messages cache', async () => {
    const ch = channel();
    streamChatMock.mockImplementation((_id, _text, signal) => ch.iterate(signal));
    const { result, queryClient, invalidate } = setup('s1', history);

    expect(result.current.stream.state).toBeUndefined();
    act(() => result.current.stream.send('why slow?'));

    expect(streamChatMock).toHaveBeenCalledWith('s1', 'why slow?', expect.any(AbortSignal));
    expect(result.current.stream.isActive).toBe(true);
    expect(result.current.stream.state).toMatchObject({
      phase: 'streaming',
      userText: 'why slow?',
      assistantText: '',
    });

    act(() => ch.push(status('Collecting memory events…')));
    await waitFor(() =>
      expect(result.current.stream.state?.statusText).toBe('Collecting memory events…'),
    );
    // The sidebar learns about the new title/order as soon as the stream starts.
    expect(invalidate).toHaveBeenCalledWith({ queryKey: sessionsKey });

    act(() => {
      ch.push({ type: 'meta', topics: ['memory'] });
      ch.push(token('Memory '));
      ch.push(token('ran out [E4412].'));
    });
    await waitFor(() =>
      expect(result.current.stream.state?.assistantText).toBe('Memory ran out [E4412].'),
    );
    expect(result.current.stream.state?.statusText).toBeNull();

    act(() => ch.push(done));
    await waitFor(() => expect(result.current.stream.state).toBeUndefined());

    const cached = queryClient.getQueryData<ApiMessage[]>(messagesKey('s1'));
    expect(cached?.map((m) => [m.role, m.content])).toEqual([
      ['user', 'earlier'],
      ['assistant', 'earlier answer'],
      ['user', 'why slow?'],
      ['assistant', 'Memory ran out [E4412].'],
    ]);
    expect(cached?.[3]).toMatchObject({ id: 42, meta: { event_ids: [4412], topics: ['memory'] } });
    expect(invalidate).toHaveBeenCalledWith({ queryKey: sessionsKey });
  });

  it('marks the message failed on an error event and Retry re-sends it', async () => {
    const first = channel();
    streamChatMock.mockImplementationOnce((_id, _text, signal) => first.iterate(signal));
    const { result, queryClient } = setup('s1', []);

    act(() => result.current.stream.send('hello'));
    act(() => {
      first.push(token('partial'));
      first.push({ type: 'error', code: 'llm_unavailable', message: 'Could not reach the model.' });
    });
    await waitFor(() => expect(result.current.stream.state?.phase).toBe('error'));
    expect(result.current.stream.isActive).toBe(false);
    expect(result.current.stream.state).toMatchObject({
      assistantText: 'partial',
      error: { code: 'llm_unavailable', message: 'Could not reach the model.' },
    });

    const second = channel();
    streamChatMock.mockImplementationOnce((_id, _text, signal) => second.iterate(signal));
    act(() => result.current.stream.retry());
    expect(streamChatMock).toHaveBeenLastCalledWith('s1', 'hello', expect.any(AbortSignal));
    expect(result.current.stream.state).toMatchObject({ phase: 'streaming', error: null });

    act(() => {
      second.push(token('Recovered'));
      second.push(done);
    });
    await waitFor(() => expect(result.current.stream.state).toBeUndefined());

    expect(
      queryClient.getQueryData<ApiMessage[]>(messagesKey('s1'))?.map((m) => m.content),
    ).toEqual(['hello', 'Recovered']);
  });

  it('Stop aborts the request and keeps the partial answer', async () => {
    const ch = channel();
    let signal: AbortSignal | undefined;
    streamChatMock.mockImplementation((_id, _text, s) => {
      signal = s;
      return ch.iterate(s);
    });
    const { result, queryClient } = setup('s1', []);

    act(() => result.current.stream.send('question'));
    act(() => ch.push(token('half an ans')));
    await waitFor(() => expect(result.current.stream.state?.assistantText).toBe('half an ans'));

    act(() => result.current.stream.stop());
    expect(signal?.aborted).toBe(true);
    await waitFor(() => expect(result.current.stream.state).toBeUndefined());
    expect(
      queryClient.getQueryData<ApiMessage[]>(messagesKey('s1'))?.map((m) => m.content),
    ).toEqual(['question', 'half an ans']);
  });

  it('does not start a second stream while one is active', () => {
    streamChatMock.mockImplementation((_id, _text, signal) => channel().iterate(signal));
    const { result } = setup('s1', []);
    act(() => result.current.stream.send('one'));
    act(() => result.current.stream.send('two'));
    expect(streamChatMock).toHaveBeenCalledTimes(1);
  });

  it('keeps streaming after the viewing component unmounts (navigation does not abort)', async () => {
    const ch = channel();
    let signal: AbortSignal | undefined;
    streamChatMock.mockImplementation((_id, _text, s) => {
      signal = s;
      return ch.iterate(s);
    });
    const { result, unmount, queryClient } = setup('s1', []);

    act(() => result.current.stream.send('question'));
    unmount();
    expect(signal?.aborted).toBe(false);

    await act(async () => {
      ch.push(token('answer'));
      ch.push(done);
      await Promise.resolve();
    });
    await waitFor(() =>
      expect(queryClient.getQueryData<ApiMessage[]>(messagesKey('s1'))).toHaveLength(2),
    );
  });

  it('creates the session lazily on first send, navigates (replace), then streams', async () => {
    createSessionMock.mockResolvedValue({ id: 'new-id', title: '', created_at: 1, last_active: 1 });
    const ch = channel();
    streamChatMock.mockImplementation((_id, _text, signal) => ch.iterate(signal));
    const { result, queryClient } = setup(undefined);

    expect(createSessionMock).not.toHaveBeenCalled();
    act(() => result.current.stream.send('first question'));
    expect(result.current.stream.state?.phase).toBe('creating');
    expect(createSessionMock).toHaveBeenCalledTimes(1);

    await waitFor(() => expect(result.current.path).toBe('/c/new-id'));
    expect(streamChatMock).toHaveBeenCalledWith(
      'new-id',
      'first question',
      expect.any(AbortSignal),
    );
    expect(queryClient.getQueryData<ApiMessage[]>(messagesKey('new-id'))).toEqual([]);
  });

  it('reports a session-creation failure and Retry creates the session again', async () => {
    createSessionMock.mockRejectedValueOnce(
      new ApiError('db_unavailable', 'Database is down', 503),
    );
    const { result } = setup(undefined);

    act(() => result.current.stream.send('hello'));
    await waitFor(() => expect(result.current.stream.state?.phase).toBe('error'));
    expect(result.current.stream.state?.error).toEqual({
      code: 'db_unavailable',
      message: 'Database is down',
    });
    expect(streamChatMock).not.toHaveBeenCalled();

    createSessionMock.mockResolvedValue({ id: 'ok', title: '', created_at: 1, last_active: 1 });
    streamChatMock.mockImplementation((_id, _text, signal) => channel().iterate(signal));
    act(() => result.current.stream.retry());
    await waitFor(() => expect(result.current.path).toBe('/c/ok'));
    expect(createSessionMock).toHaveBeenCalledTimes(2);
  });
});
