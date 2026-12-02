import type { QueryClient } from '@tanstack/react-query';
import { createSession, ApiError } from '../api/client';
import { messagesKey, sessionsKey } from '../api/queryKeys';
import { streamChat } from '../api/stream';
import type { ApiErrorInfo, ApiMessage, MessageMeta } from '../api/types';

/** Key used for the not-yet-created session shown on `/`. */
export const NEW_CHAT_KEY = '__new__';

export type ChatPhase = 'creating' | 'streaming' | 'error';

export interface ChatStreamState {
  phase: ChatPhase;
  userText: string;
  assistantText: string;
  statusText: string | null;
  meta: MessageMeta | null;
  error: ApiErrorInfo | null;
}

export type SessionCreatedHandler = (sessionId: string) => void;

let localId = 0;
const nextLocalId = (): number => --localId;

function toErrorInfo(error: unknown): ApiErrorInfo {
  if (error instanceof ApiError) return { code: error.code, message: error.message };
  return { code: 'internal_error', message: 'Something went wrong. Please try again.' };
}

/**
 * Holds in-flight chat streams keyed by session id, outside React, so that navigating between
 * routes or sidebar items never aborts a stream. Finished exchanges are written to the
 * TanStack Query messages cache.
 */
export class ChatStreamStore {
  private readonly states = new Map<string, ChatStreamState>();
  private readonly controllers = new Map<string, AbortController>();
  private readonly listeners = new Set<() => void>();

  constructor(private readonly queryClient: QueryClient) {}

  subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener);
    return () => {
      this.listeners.delete(listener);
    };
  };

  getState = (key: string): ChatStreamState | undefined => this.states.get(key);

  isActive(key: string): boolean {
    const phase = this.states.get(key)?.phase;
    return phase === 'creating' || phase === 'streaming';
  }

  async send(key: string, text: string, onCreated?: SessionCreatedHandler): Promise<void> {
    if (this.isActive(key)) return;
    this.settleFailed(key);

    const controller = new AbortController();
    this.controllers.set(key, controller);
    this.set(key, {
      phase: key === NEW_CHAT_KEY ? 'creating' : 'streaming',
      userText: text,
      assistantText: '',
      statusText: null,
      meta: null,
      error: null,
    });

    let sessionId = key;
    if (key === NEW_CHAT_KEY) {
      try {
        sessionId = (await createSession(controller.signal)).id;
      } catch (error) {
        this.controllers.delete(key);
        if (controller.signal.aborted) this.remove(key);
        else this.patch(key, { phase: 'error', error: toErrorInfo(error) });
        return;
      }
      this.queryClient.setQueryData<ApiMessage[]>(messagesKey(sessionId), []);
      void this.queryClient.invalidateQueries({ queryKey: sessionsKey });
      this.controllers.delete(key);
      this.controllers.set(sessionId, controller);
      this.rekey(key, sessionId);
      onCreated?.(sessionId);
    }

    await this.consume(sessionId, text, controller);
  }

  /** Aborts the in-flight request; partial text is kept as the answer. */
  stop(key: string): void {
    this.controllers.get(key)?.abort();
  }

  /** Re-sends the failed message, discarding the failed attempt from the UI. */
  retry(key: string, onCreated?: SessionCreatedHandler): Promise<void> {
    const state = this.states.get(key);
    if (state?.phase !== 'error') return Promise.resolve();
    this.remove(key);
    return this.send(key, state.userText, onCreated);
  }

  dismissError(key: string): void {
    if (this.states.get(key)?.phase === 'error') this.remove(key);
  }

  private async consume(id: string, text: string, controller: AbortController): Promise<void> {
    let finished = false;
    let firstEvent = true;
    try {
      for await (const event of streamChat(id, text, controller.signal)) {
        if (controller.signal.aborted) break;
        if (firstEvent) {
          // The backend has stored the question (and title) by now: show it in the sidebar.
          firstEvent = false;
          void this.queryClient.invalidateQueries({ queryKey: sessionsKey });
        }
        switch (event.type) {
          case 'status':
            this.patch(id, { statusText: event.message });
            break;
          case 'meta':
            this.patch(id, { meta: { window: event.window, topics: event.topics } });
            break;
          case 'token':
            this.append(id, event.text);
            break;
          case 'reset':
            // The server discarded a provisional answer that was followed by more retrieval.
            this.patch(id, { assistantText: '' });
            break;
          case 'done':
            this.commit(id, event.messageId, event.eventIds);
            finished = true;
            break;
          case 'error':
            this.patch(id, {
              phase: 'error',
              statusText: null,
              error: { code: event.code, message: event.message },
            });
            void this.queryClient.invalidateQueries({ queryKey: sessionsKey });
            finished = true;
            break;
        }
        if (finished) break;
      }
    } catch (error) {
      if (!controller.signal.aborted) {
        this.patch(id, { phase: 'error', statusText: null, error: toErrorInfo(error) });
        finished = true;
      }
    } finally {
      if (this.controllers.get(id) === controller) this.controllers.delete(id);
    }
    // Aborted by Stop: keep what has been received so far.
    if (!finished) this.commit(id, null, []);
  }

  /** Moves a finished exchange from the live state into the messages cache. */
  private commit(id: string, messageId: number | null, eventIds: number[]): void {
    const state = this.states.get(id);
    if (!state) return;
    const now = Date.now();
    const added: ApiMessage[] = [
      { id: nextLocalId(), role: 'user', content: state.userText, ts: now, meta: null },
    ];
    if (state.assistantText) {
      added.push({
        id: messageId ?? nextLocalId(),
        role: 'assistant',
        content: state.assistantText,
        ts: now,
        meta: { ...state.meta, event_ids: eventIds },
      });
    }
    this.appendToCache(id, added);
    this.remove(id);
    void this.queryClient.invalidateQueries({ queryKey: sessionsKey });
  }

  /** Before a new send, keep an earlier failed exchange visible by moving it to the cache. */
  private settleFailed(key: string): void {
    const state = this.states.get(key);
    if (state?.phase !== 'error') return;
    if (key !== NEW_CHAT_KEY) {
      const now = Date.now();
      const added: ApiMessage[] = [
        { id: nextLocalId(), role: 'user', content: state.userText, ts: now, meta: null },
      ];
      if (state.assistantText) {
        added.push({
          id: nextLocalId(),
          role: 'assistant',
          content: state.assistantText,
          ts: now,
          meta: null,
        });
      }
      this.appendToCache(key, added);
    }
    this.remove(key);
  }

  private appendToCache(id: string, added: ApiMessage[]): void {
    const key = messagesKey(id);
    if (this.queryClient.getQueryData<ApiMessage[]>(key)) {
      this.queryClient.setQueryData<ApiMessage[]>(key, (old) => [...(old ?? []), ...added]);
    } else {
      void this.queryClient.invalidateQueries({ queryKey: key });
    }
  }

  private append(id: string, text: string): void {
    const state = this.states.get(id);
    if (!state) return;
    this.set(id, { ...state, assistantText: state.assistantText + text, statusText: null });
  }

  private patch(id: string, changes: Partial<ChatStreamState>): void {
    const state = this.states.get(id);
    if (state) this.set(id, { ...state, ...changes });
  }

  private rekey(from: string, to: string): void {
    const state = this.states.get(from);
    this.states.delete(from);
    if (state) this.states.set(to, { ...state, phase: 'streaming' });
    this.emit();
  }

  private set(key: string, state: ChatStreamState): void {
    this.states.set(key, state);
    this.emit();
  }

  private remove(key: string): void {
    this.states.delete(key);
    this.emit();
  }

  private emit(): void {
    this.listeners.forEach((listener) => listener());
  }
}
