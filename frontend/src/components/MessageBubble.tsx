import { useState } from 'react';
import type { ApiErrorInfo } from '../api/types';
import { copyText } from '../lib/clipboard';
import { CheckIcon, CopyIcon } from './icons';
import { LogoMark } from './Logo';
import { Markdown } from './Markdown';
import { StatusLine } from './StatusLine';

export interface DisplayMessage {
  key: string;
  role: 'user' | 'assistant';
  content: string;
  streaming?: boolean;
  statusText?: string | null;
  error?: ApiErrorInfo | null;
}

interface MessageBubbleProps {
  message: DisplayMessage;
  onRetry?: () => void;
}

function PulsingDots() {
  return (
    <span className="inline-flex items-center gap-1 py-2" data-testid="pulsing-dots">
      {[0, 1, 2].map((dotIndex) => (
        <span
          key={dotIndex}
          className="h-2 w-2 animate-pulse rounded-full bg-muted"
          style={{ animationDelay: `${dotIndex * 200}ms` }}
          aria-hidden="true"
        />
      ))}
      <span className="sr-only">SysSage is working on an answer</span>
    </span>
  );
}

function CopyButton({ text }: { text: string }) {
  const [copied, setCopied] = useState(false);
  const copy = async () => {
    if (await copyText(text)) {
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1800);
    }
  };
  return (
    <button
      type="button"
      onClick={() => void copy()}
      aria-label={copied ? 'Copied' : 'Copy answer'}
      className="mt-2 inline-flex items-center gap-1.5 rounded-md px-2 py-1 text-xs text-muted hover:bg-surface-hover hover:text-fg"
    >
      {copied ? <CheckIcon /> : <CopyIcon />}
      <span>{copied ? 'Copied' : 'Copy'}</span>
    </button>
  );
}

export function MessageBubble({ message, onRetry }: MessageBubbleProps) {
  if (message.role === 'user') {
    return (
      <div className="flex justify-end">
        <div className="max-w-[85%] whitespace-pre-wrap break-words rounded-2xl rounded-br-md bg-accent px-4 py-2.5 text-accent-fg shadow-sm">
          {message.content}
        </div>
      </div>
    );
  }

  const waiting = message.streaming === true && message.content === '';
  return (
    <div className="flex items-start gap-3">
      <LogoMark size={28} className="mt-0.5 shrink-0" />
      <div
        className="min-w-0 flex-1"
        aria-live={message.streaming ? 'polite' : undefined}
        aria-busy={message.streaming ? true : undefined}
      >
        {waiting && message.statusText ? <StatusLine text={message.statusText} /> : null}
        {waiting ? <PulsingDots /> : null}
        {message.content ? <Markdown>{message.content}</Markdown> : null}
        {message.content && !message.streaming ? <CopyButton text={message.content} /> : null}
        {message.error ? (
          <div
            role="alert"
            className="mt-2 flex flex-wrap items-center gap-3 rounded-xl border border-danger/40 bg-danger/10 px-4 py-3 text-sm text-fg"
          >
            <span>{message.error.message}</span>
            {onRetry ? (
              <button
                type="button"
                onClick={onRetry}
                className="rounded-lg border border-line px-3 py-1 font-medium hover:bg-surface-hover"
              >
                Retry
              </button>
            ) : null}
          </div>
        ) : null}
      </div>
    </div>
  );
}
