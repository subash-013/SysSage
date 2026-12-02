import { useState } from 'react';
import { useChatStream } from '../hooks/useChatStream';
import { useMessages } from '../hooks/useMessages';
import { Composer } from './Composer';
import { EmptyState } from './EmptyState';
import type { DisplayMessage } from './MessageBubble';
import { MessageList } from './MessageList';

export function ChatWindow({ sessionId }: { sessionId: string | undefined }) {
  const stream = useChatStream(sessionId);
  const messagesQuery = useMessages(sessionId, stream.isActive);
  const [draft, setDraft] = useState('');
  const { state } = stream;

  const messages: DisplayMessage[] = (messagesQuery.data ?? []).map((message, index) => ({
    key: `m${index}`,
    role: message.role,
    content: message.content,
  }));

  if (state) {
    messages.push({ key: `m${messages.length}`, role: 'user', content: state.userText });
    messages.push({
      key: `m${messages.length}`,
      role: 'assistant',
      content: state.assistantText,
      streaming: state.phase !== 'error',
      statusText: state.phase === 'creating' ? 'Starting a new conversation…' : state.statusText,
      error: state.error,
    });
  }

  const loadError = sessionId !== undefined && !state ? messagesQuery.error : null;
  if (loadError) {
    messages.push({
      key: 'load-error',
      role: 'assistant',
      content: '',
      error: {
        code: 'load_failed',
        message: loadError.message || 'Could not load this conversation.',
      },
    });
  }

  const loading = sessionId !== undefined && messagesQuery.isPending && !state && !loadError;
  const empty = messages.length === 0 && !loading;
  const onRetry = loadError ? () => void messagesQuery.refetch() : stream.retry;

  const handleSend = (text: string) => {
    stream.send(text);
    setDraft('');
  };

  return (
    <div className="flex h-full min-h-0 flex-col">
      {empty ? (
        <div className="flex min-h-0 flex-1 overflow-y-auto">
          <div className="m-auto w-full py-6">
            <EmptyState onPick={handleSend} />
          </div>
        </div>
      ) : loading ? (
        <div role="status" className="mx-auto w-full max-w-chat flex-1 space-y-4 px-4 py-8">
          <span className="sr-only">Loading conversation…</span>
          {[70, 100, 85, 40].map((width, index) => (
            <div
              key={index}
              aria-hidden="true"
              className="h-4 animate-pulse rounded bg-bubble"
              style={{ width: `${width}%` }}
            />
          ))}
        </div>
      ) : (
        <MessageList messages={messages} resetKey={sessionId ?? 'new'} onRetry={onRetry} />
      )}
      <Composer
        value={draft}
        onChange={setDraft}
        onSend={handleSend}
        onStop={stream.stop}
        isStreaming={stream.isActive}
        focusKey={sessionId ?? 'new'}
      />
    </div>
  );
}
