import type { RefObject } from 'react';
import type { Session } from '../api/types';
import { CollapseIcon, LockIcon, PlusIcon } from './icons';
import { LogoMark } from './Logo';
import { SessionList } from './SessionList';

interface SidebarProps {
  sessions: Session[];
  activeSessionId: string | undefined;
  isLoading?: boolean;
  isError?: boolean;
  onRetry?: () => void;
  onNewChat: () => void;
  onCollapse: () => void;
  onNavigate?: () => void;
  onRename?: (sessionId: string, title: string) => Promise<void>;
  onDelete?: (sessionId: string) => Promise<void>;
  collapseRef?: RefObject<HTMLButtonElement>;
  now?: number;
}

export function Sidebar({
  sessions,
  activeSessionId,
  isLoading = false,
  isError = false,
  onRetry,
  onNewChat,
  onCollapse,
  onNavigate,
  onRename,
  onDelete,
  collapseRef,
  now,
}: SidebarProps) {
  return (
    <nav aria-label="Conversation history" className="flex h-full w-full flex-col bg-sidebar">
      <div className="flex items-center justify-between px-4 py-3">
        <span className="flex items-center gap-2.5">
          <LogoMark size={28} />
          <span className="text-lg font-semibold tracking-tight text-fg">SysSage</span>
        </span>
        <button
          type="button"
          ref={collapseRef}
          onClick={onCollapse}
          aria-label="Collapse sidebar"
          className="rounded-lg p-2 text-muted hover:bg-surface-hover hover:text-fg"
        >
          <CollapseIcon />
        </button>
      </div>
      <div className="px-3 pb-2">
        <button
          type="button"
          onClick={onNewChat}
          className="flex w-full items-center gap-2 rounded-xl bg-accent px-3 py-2.5 text-sm font-medium text-accent-fg shadow-sm transition hover:opacity-90"
        >
          <PlusIcon />
          <span>New chat</span>
        </button>
      </div>
      <h2 className="px-4 pb-1 pt-3 text-xs font-semibold uppercase tracking-wide text-muted">
        Recent
      </h2>
      <div className="min-h-0 flex-1 overflow-y-auto px-2 pb-4">
        {isLoading ? (
          <div role="status" className="space-y-2 px-3 py-2">
            <span className="sr-only">Loading…</span>
            {[80, 60, 72, 50].map((width) => (
              <div
                key={width}
                aria-hidden="true"
                className="h-7 animate-pulse rounded-lg bg-surface-hover"
                style={{ width: `${width}%` }}
              />
            ))}
          </div>
        ) : isError ? (
          <div className="px-3 py-2 text-sm text-muted">
            <p>Couldn’t load conversations.</p>
            {onRetry ? (
              <button type="button" onClick={onRetry} className="mt-1 underline hover:text-fg">
                Retry
              </button>
            ) : null}
          </div>
        ) : sessions.length === 0 ? (
          <p className="px-3 py-2 text-sm text-muted">No conversations yet.</p>
        ) : (
          <SessionList
            sessions={sessions}
            activeSessionId={activeSessionId}
            onNavigate={onNavigate}
            onRename={onRename}
            onDelete={onDelete}
            now={now}
          />
        )}
      </div>
      <div className="flex items-center gap-2 border-t border-line px-4 py-3 text-xs text-muted">
        <LockIcon />
        <span>Local and private · read-only</span>
      </div>
    </nav>
  );
}
