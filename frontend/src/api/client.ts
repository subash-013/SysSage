import type { ApiErrorInfo, ApiMessage, Session } from './types';

export const API_BASE: string = import.meta.env.VITE_API_BASE ?? '/api/v1';

export class ApiError extends Error {
  readonly code: string;
  readonly status: number;

  constructor(code: string, message: string, status = 0) {
    super(message);
    this.name = 'ApiError';
    this.code = code;
    this.status = status;
  }
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null;
}

/** Extracts `{error:{code,message}}` from a failed response, with a generic fallback. */
export async function readErrorInfo(response: Response): Promise<ApiErrorInfo> {
  try {
    const body: unknown = await response.json();
    if (isRecord(body) && isRecord(body.error)) {
      const { code, message } = body.error;
      if (typeof code === 'string' && typeof message === 'string') {
        return { code, message };
      }
    }
  } catch {
    // Body was empty or not JSON; fall through to the generic message.
  }
  return {
    code: 'http_error',
    message: `The server responded with an error (${response.status}).`,
  };
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  let response: Response;
  try {
    response = await fetch(`${API_BASE}${path}`, init);
  } catch (error) {
    if (init?.signal?.aborted) throw error;
    throw new ApiError('network_error', 'Could not reach the SysSage server.');
  }
  if (!response.ok) {
    const errorInfo = await readErrorInfo(response);
    if (response.status === 405) {
      // The page is newer than the backend that is still running.
      errorInfo.message =
        'The running SysSage backend is out of date and does not support this action. Restart the backend to update it.';
    }
    throw new ApiError(errorInfo.code, errorInfo.message, response.status);
  }
  if (response.status === 204) return undefined as T;
  return (await response.json()) as T;
}

export function createSession(signal?: AbortSignal): Promise<Session> {
  return request<Session>('/sessions', { method: 'POST', signal });
}

export interface Health {
  status: string;
  events_db: string;
  ollama: string;
  last_metric_ts: number | null;
  server_time: number;
}

export function getHealth(signal?: AbortSignal): Promise<Health> {
  return request<Health>('/health', { signal });
}

export function renameSession(sessionId: string, title: string): Promise<Session> {
  return request<Session>(`/sessions/${encodeURIComponent(sessionId)}`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ title }),
  });
}

export function deleteSession(sessionId: string): Promise<void> {
  return request<void>(`/sessions/${encodeURIComponent(sessionId)}`, { method: 'DELETE' });
}

export function listSessions(limit = 50, signal?: AbortSignal): Promise<Session[]> {
  return request<Session[]>(`/sessions?limit=${limit}`, { signal });
}

export function getMessages(sessionId: string, signal?: AbortSignal): Promise<ApiMessage[]> {
  return request<ApiMessage[]>(`/sessions/${encodeURIComponent(sessionId)}/messages`, { signal });
}
