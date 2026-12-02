import { useQueryClient } from '@tanstack/react-query';
import { createContext, useContext, useState, type ReactNode } from 'react';
import { ChatStreamStore } from './chatStreamStore';

const ChatStreamContext = createContext<ChatStreamStore | null>(null);

export function ChatStreamProvider({
  children,
  store,
}: {
  children: ReactNode;
  store?: ChatStreamStore;
}) {
  const queryClient = useQueryClient();
  const [value] = useState(() => store ?? new ChatStreamStore(queryClient));
  return <ChatStreamContext.Provider value={value}>{children}</ChatStreamContext.Provider>;
}

export function useChatStreamStore(): ChatStreamStore {
  const store = useContext(ChatStreamContext);
  if (!store) throw new Error('useChatStreamStore must be used inside <ChatStreamProvider>');
  return store;
}
