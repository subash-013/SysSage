import { useCallback, useEffect, useRef, useSyncExternalStore } from 'react';
import { useNavigate } from 'react-router-dom';
import { NEW_CHAT_KEY, type ChatStreamState } from '../stores/chatStreamStore';
import { useChatStreamStore } from '../stores/ChatStreamProvider';

export interface UseChatStream {
  state: ChatStreamState | undefined;
  isActive: boolean;
  send: (text: string) => void;
  stop: () => void;
  retry: () => void;
}

/** Binds the stream store to the session shown on screen (`undefined` = new chat on `/`). */
export function useChatStream(sessionId: string | undefined): UseChatStream {
  const store = useChatStreamStore();
  const navigate = useNavigate();
  const key = sessionId ?? NEW_CHAT_KEY;
  const state = useSyncExternalStore(store.subscribe, () => store.getState(key));

  const keyRef = useRef(key);
  keyRef.current = key;
  const mountedRef = useRef(true);
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  // Only follow a freshly created session if the user is still looking at the new-chat screen.
  const onCreated = useCallback(
    (id: string) => {
      if (mountedRef.current && keyRef.current === NEW_CHAT_KEY) {
        void navigate(`/c/${id}`, { replace: true });
      }
    },
    [navigate],
  );

  const send = useCallback(
    (text: string) => {
      void store.send(key, text, onCreated);
    },
    [store, key, onCreated],
  );
  const stop = useCallback(() => {
    store.stop(key);
  }, [store, key]);
  const retry = useCallback(() => {
    void store.retry(key, onCreated);
  }, [store, key, onCreated]);

  return {
    state,
    isActive: state?.phase === 'creating' || state?.phase === 'streaming',
    send,
    stop,
    retry,
  };
}
