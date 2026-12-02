export const MAX_MESSAGE_LENGTH = 2000;

export interface Session {
  id: string;
  title: string;
  created_at: number;
  last_active: number;
}

export interface TimeWindow {
  start: string;
  end: string;
  assumed: boolean;
}

export interface MessageMeta {
  window?: TimeWindow;
  topics?: string[];
  event_ids?: number[];
}

export type Role = 'user' | 'assistant';

export interface ApiMessage {
  id: number;
  role: Role;
  content: string;
  ts: number;
  meta: MessageMeta | null;
}

export interface ApiErrorInfo {
  code: string;
  message: string;
}

export type StreamEvent =
  | { type: 'status'; stage: string; message: string }
  | { type: 'meta'; window?: TimeWindow; topics: string[] }
  | { type: 'token'; text: string }
  | { type: 'reset' }
  | { type: 'done'; messageId: number | null; eventIds: number[] }
  | ({ type: 'error' } & ApiErrorInfo);

export type TerminalStreamEvent = Extract<StreamEvent, { type: 'done' | 'error' }>;
