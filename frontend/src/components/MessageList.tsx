import { ArrowDownIcon } from './icons';
import type { DisplayMessage } from './MessageBubble';
import { MessageBubble } from './MessageBubble';
import { useAutoScroll } from '../hooks/useAutoScroll';

interface MessageListProps {
  messages: DisplayMessage[];
  resetKey: string;
  onRetry: () => void;
}

export function MessageList({ messages, resetKey, onRetry }: MessageListProps) {
  const last = messages[messages.length - 1];
  const contentKey = `${messages.length}:${last?.content.length ?? 0}:${last?.statusText ?? ''}:${last?.error?.message ?? ''}`;
  const { containerRef, showJump, scrollToBottom, onScroll } = useAutoScroll(contentKey, resetKey);

  return (
    <div className="relative min-h-0 flex-1">
      <div
        ref={containerRef}
        onScroll={onScroll}
        className="h-full overflow-y-auto"
        // eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex -- keyboard users must be able to scroll the transcript
        tabIndex={0}
        role="region"
        aria-label="Conversation"
      >
        <div className="mx-auto flex max-w-chat flex-col gap-6 px-4 py-6">
          <h1 className="sr-only">Conversation</h1>
          {messages.map((message) => (
            <MessageBubble
              key={message.key}
              message={message}
              onRetry={message.error ? onRetry : undefined}
            />
          ))}
        </div>
      </div>
      {showJump ? (
        <button
          type="button"
          onClick={scrollToBottom}
          aria-label="Scroll to bottom"
          className="absolute bottom-3 left-1/2 flex h-9 w-9 -translate-x-1/2 items-center justify-center rounded-full border border-line bg-surface text-fg shadow-md hover:bg-surface-hover"
        >
          <ArrowDownIcon />
        </button>
      ) : null}
    </div>
  );
}
