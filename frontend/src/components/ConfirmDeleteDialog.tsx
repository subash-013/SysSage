import { useEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { TrashIcon } from './icons';

interface ConfirmDeleteDialogProps {
  title: string;
  onConfirm: () => Promise<void>;
  onCancel: () => void;
}

/** Modal "are you sure" prompt. Escape or Cancel closes it; focus starts on the safe choice. */
export function ConfirmDeleteDialog({ title, onConfirm, onCancel }: ConfirmDeleteDialogProps) {
  const cancelRef = useRef<HTMLButtonElement>(null);
  const onCancelRef = useRef(onCancel);
  onCancelRef.current = onCancel;
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    cancelRef.current?.focus();
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') onCancelRef.current();
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, []);

  const confirm = async () => {
    setBusy(true);
    setError(null);
    try {
      await onConfirm();
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : 'Could not delete the chat.');
      setBusy(false);
    }
  };

  // Rendered into <body> so the backdrop covers the whole page, not just the sidebar it opens from.
  return createPortal(
    <div className="animate-fade fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-4 backdrop-blur-sm">
      <div
        role="alertdialog"
        aria-modal="true"
        aria-labelledby="delete-chat-title"
        aria-describedby="delete-chat-body"
        className="animate-pop w-full max-w-md rounded-2xl border border-line bg-bg p-6 text-fg shadow-2xl"
      >
        <div className="flex items-start gap-4">
          <span
            aria-hidden="true"
            className="flex h-10 w-10 shrink-0 items-center justify-center rounded-full bg-danger/10 text-danger"
          >
            <TrashIcon />
          </span>
          <div className="min-w-0">
            <h2 id="delete-chat-title" className="text-base font-semibold">
              Delete chat?
            </h2>
            <p id="delete-chat-body" className="mt-1.5 text-sm leading-relaxed text-muted">
              Are you sure you want to delete “{title}”? This permanently removes the conversation
              and cannot be undone.
            </p>
            {error ? (
              <p role="alert" className="mt-3 text-sm font-medium text-danger">
                {error}
              </p>
            ) : null}
          </div>
        </div>
        <div className="mt-6 flex justify-end gap-2">
          <button
            type="button"
            ref={cancelRef}
            onClick={onCancel}
            disabled={busy}
            className="rounded-lg border border-line px-4 py-2 text-sm font-medium hover:bg-surface-hover disabled:opacity-60"
          >
            Cancel
          </button>
          <button
            type="button"
            onClick={() => void confirm()}
            disabled={busy}
            className="rounded-lg bg-danger px-4 py-2 text-sm font-medium text-white shadow-sm hover:opacity-90 disabled:opacity-60"
          >
            {busy ? 'Deleting…' : 'Delete'}
          </button>
        </div>
      </div>
    </div>,
    document.body,
  );
}
