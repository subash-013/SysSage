import { useEffect, useRef, useState, type KeyboardEvent } from 'react';
import { Link } from 'react-router-dom';
import type { Session } from '../api/types';
import { cn } from '../lib/cn';
import { groupByDate } from '../lib/groupByDate';
import { ConfirmDeleteDialog } from './ConfirmDeleteDialog';
import { MoreIcon, PencilIcon, TrashIcon } from './icons';

interface SessionListProps {
  sessions: Session[];
  activeSessionId: string | undefined;
  onNavigate?: () => void;
  onRename?: (sessionId: string, title: string) => Promise<void>;
  onDelete?: (sessionId: string) => Promise<void>;
  now?: number;
}

interface RenameFieldProps {
  initial: string;
  onSave: (title: string) => void;
  onCancel: () => void;
}

function RenameField({ initial, onSave, onCancel }: RenameFieldProps) {
  const [value, setValue] = useState(initial);
  const done = useRef(false);

  const finish = (save: boolean) => {
    if (done.current) return;
    done.current = true;
    const title = value.trim();
    if (save && title && title !== initial) onSave(title);
    else onCancel();
  };

  return (
    <input
      // eslint-disable-next-line jsx-a11y/no-autofocus
      autoFocus
      aria-label="Chat name"
      value={value}
      maxLength={100}
      onChange={(event) => setValue(event.target.value)}
      onFocus={(event) => event.target.select()}
      onBlur={() => finish(true)}
      onKeyDown={(event) => {
        if (event.key === 'Enter') {
          event.preventDefault();
          finish(true);
        } else if (event.key === 'Escape') {
          event.preventDefault();
          event.stopPropagation();
          finish(false);
        }
      }}
      className="w-full rounded-lg border border-accent bg-bg px-3 py-1.5 text-sm text-fg outline-none"
    />
  );
}

export function SessionList({
  sessions,
  activeSessionId,
  onNavigate,
  onRename,
  onDelete,
  now,
}: SessionListProps) {
  const containerRef = useRef<HTMLDivElement>(null);
  const [menuFor, setMenuFor] = useState<string | null>(null);
  const [renaming, setRenaming] = useState<string | null>(null);
  const [deleting, setDeleting] = useState<Session | null>(null);
  const groups = groupByDate(sessions, now);
  const hasActions = Boolean(onRename ?? onDelete);

  useEffect(() => {
    if (menuFor === null) return;
    const close = (event: Event) => {
      const target = event.target as Element | null;
      if (!target?.closest('[data-session-menu]')) setMenuFor(null);
    };
    const onKey = (event: globalThis.KeyboardEvent) => {
      if (event.key === 'Escape') setMenuFor(null);
    };
    document.addEventListener('mousedown', close);
    document.addEventListener('keydown', onKey);
    return () => {
      document.removeEventListener('mousedown', close);
      document.removeEventListener('keydown', onKey);
    };
  }, [menuFor]);

  // Arrow keys move focus between conversation links (Tab still works as usual).
  const handleKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    if (
      event.key !== 'ArrowDown' &&
      event.key !== 'ArrowUp' &&
      event.key !== 'Home' &&
      event.key !== 'End'
    ) {
      return;
    }
    if ((event.target as Element).closest('[role="menu"], input')) return;
    const links = Array.from(containerRef.current?.querySelectorAll<HTMLAnchorElement>('a') ?? []);
    if (links.length === 0) return;
    const current = links.indexOf(document.activeElement as HTMLAnchorElement);
    let next = current;
    if (event.key === 'ArrowDown') next = Math.min(current + 1, links.length - 1);
    else if (event.key === 'ArrowUp') next = Math.max(current - 1, 0);
    else if (event.key === 'Home') next = 0;
    else next = links.length - 1;
    event.preventDefault();
    links[next]?.focus();
  };

  const saveRename = (sessionId: string, title: string) => {
    setRenaming(null);
    void onRename?.(sessionId, title).catch(() => undefined);
  };

  return (
    <>
      {/* The handler only enhances native Tab navigation of the links inside. */}
      {/* eslint-disable-next-line jsx-a11y/no-static-element-interactions */}
      <div ref={containerRef} onKeyDown={handleKeyDown}>
        {groups.map((group) => (
          <section key={group.label} aria-label={group.label} className="mb-3">
            <h3 className="px-3 pb-1 pt-2 text-xs font-medium text-muted">{group.label}</h3>
            <ul>
              {group.sessions.map((session) => {
                const active = session.id === activeSessionId;
                const title = session.title || 'New conversation';
                const menuOpen = menuFor === session.id;
                return (
                  <li key={session.id} className="group relative" data-session-menu>
                    {renaming === session.id ? (
                      <RenameField
                        initial={session.title}
                        onSave={(next) => saveRename(session.id, next)}
                        onCancel={() => setRenaming(null)}
                      />
                    ) : (
                      <>
                        <Link
                          to={`/c/${session.id}`}
                          onClick={onNavigate}
                          aria-current={active ? 'page' : undefined}
                          title={session.title}
                          className={cn(
                            'block truncate rounded-lg py-2 pl-3 text-sm text-fg hover:bg-surface-hover',
                            hasActions ? 'pr-10' : 'pr-3',
                            (active || menuOpen) && 'bg-surface-hover',
                            active && 'font-medium',
                          )}
                        >
                          {title}
                        </Link>
                        {hasActions ? (
                          <button
                            type="button"
                            aria-label={`Options for ${title}`}
                            aria-haspopup="menu"
                            aria-expanded={menuOpen}
                            onClick={() => setMenuFor(menuOpen ? null : session.id)}
                            className={cn(
                              'absolute right-1 top-1/2 -translate-y-1/2 rounded-md p-1.5 text-muted hover:bg-line hover:text-fg',
                              'focus-visible:opacity-100 md:opacity-0 md:group-focus-within:opacity-100 md:group-hover:opacity-100',
                              menuOpen && 'opacity-100 md:opacity-100',
                            )}
                          >
                            <MoreIcon />
                          </button>
                        ) : null}
                        {menuOpen ? (
                          <div
                            role="menu"
                            aria-label={`Actions for ${title}`}
                            className="absolute right-1 top-full z-20 mt-1 w-40 rounded-xl border border-line bg-bg p-1 text-sm shadow-lg"
                          >
                            {onRename ? (
                              <button
                                type="button"
                                role="menuitem"
                                onClick={() => {
                                  setMenuFor(null);
                                  setRenaming(session.id);
                                }}
                                className="flex w-full items-center gap-2 rounded-lg px-3 py-2 text-left hover:bg-surface-hover"
                              >
                                <PencilIcon />
                                <span>Rename</span>
                              </button>
                            ) : null}
                            {onDelete ? (
                              <button
                                type="button"
                                role="menuitem"
                                onClick={() => {
                                  setMenuFor(null);
                                  setDeleting(session);
                                }}
                                className="flex w-full items-center gap-2 rounded-lg px-3 py-2 text-left text-danger hover:bg-surface-hover"
                              >
                                <TrashIcon />
                                <span>Delete</span>
                              </button>
                            ) : null}
                          </div>
                        ) : null}
                      </>
                    )}
                  </li>
                );
              })}
            </ul>
          </section>
        ))}
      </div>
      {deleting && onDelete ? (
        <ConfirmDeleteDialog
          title={deleting.title || 'New conversation'}
          onCancel={() => setDeleting(null)}
          onConfirm={async () => {
            await onDelete(deleting.id);
            setDeleting(null);
          }}
        />
      ) : null}
    </>
  );
}
