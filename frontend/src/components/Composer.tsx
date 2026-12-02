import { useEffect, useLayoutEffect, useRef, type KeyboardEvent } from 'react';
import { MAX_MESSAGE_LENGTH } from '../api/types';
import { cn } from '../lib/cn';
import { ArrowUpIcon, StopIcon } from './icons';

const COUNTER_THRESHOLD = 1800;
const MAX_HEIGHT_PX = 192; // ~8 lines

interface ComposerProps {
  value: string;
  onChange: (value: string) => void;
  onSend: (text: string) => void;
  onStop: () => void;
  isStreaming: boolean;
  /** Changing this value moves focus to the textarea (new chat / switched conversation). */
  focusKey?: string;
}

export function Composer({
  value,
  onChange,
  onSend,
  onStop,
  isStreaming,
  focusKey,
}: ComposerProps) {
  const textareaRef = useRef<HTMLTextAreaElement>(null);
  const trimmed = value.trim();
  const canSend = trimmed.length > 0 && value.length <= MAX_MESSAGE_LENGTH && !isStreaming;

  useEffect(() => {
    textareaRef.current?.focus();
  }, [focusKey]);

  useLayoutEffect(() => {
    const el = textareaRef.current;
    if (!el) return;
    el.style.height = 'auto';
    el.style.height = `${Math.min(el.scrollHeight, MAX_HEIGHT_PX)}px`;
  }, [value]);

  const submit = () => {
    if (!canSend) return;
    onSend(trimmed);
    textareaRef.current?.focus();
  };

  const handleKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.key !== 'Enter' || event.shiftKey || event.nativeEvent.isComposing) return;
    event.preventDefault();
    submit();
  };

  const handleButton = () => {
    if (isStreaming) onStop();
    else submit();
  };

  const nearLimit = value.length >= COUNTER_THRESHOLD;

  return (
    <div className="mx-auto w-full max-w-chat px-4 pb-4">
      <div className="rounded-2xl border border-line bg-surface px-4 py-3 shadow-md focus-within:border-accent focus-within:ring-2 focus-within:ring-accent/25">
        <div className="flex items-end gap-2">
          <textarea
            ref={textareaRef}
            value={value}
            onChange={(event) => onChange(event.target.value)}
            onKeyDown={handleKeyDown}
            rows={1}
            maxLength={MAX_MESSAGE_LENGTH}
            placeholder="Ask about your system…"
            aria-label="Message"
            aria-describedby={nearLimit ? 'composer-counter' : undefined}
            className="max-h-48 min-h-[28px] flex-1 resize-none bg-transparent py-1 text-fg placeholder:text-muted focus:outline-none"
          />
          <button
            type="button"
            onClick={handleButton}
            disabled={!isStreaming && !canSend}
            aria-label={isStreaming ? 'Stop generating' : 'Send message'}
            className={cn(
              'flex h-9 w-9 shrink-0 items-center justify-center rounded-full bg-accent text-accent-fg',
              'hover:opacity-90 disabled:cursor-not-allowed disabled:opacity-30',
            )}
          >
            {isStreaming ? <StopIcon /> : <ArrowUpIcon />}
          </button>
        </div>
        {nearLimit ? (
          <p
            id="composer-counter"
            className={cn(
              'mt-1 text-right text-xs',
              value.length >= MAX_MESSAGE_LENGTH ? 'text-danger' : 'text-muted',
            )}
          >
            {value.length} / {MAX_MESSAGE_LENGTH}
          </p>
        ) : null}
      </div>
      <p className="mt-2 text-center text-xs text-muted">
        Enter to send · Shift+Enter for a new line · Answers come from data recorded on this
        machine, so verify before acting on them.
      </p>
    </div>
  );
}
