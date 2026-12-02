import { useQuery } from '@tanstack/react-query';
import { ApiError, getMessages } from '../api/client';
import { messagesKey } from '../api/queryKeys';

/**
 * Loads a conversation. `paused` stops fetching while a stream is live for the session, so
 * a refetch can't duplicate the optimistic messages that the stream store is displaying.
 * Messages only change through our own streams (which update the cache), hence no staleness.
 */
export function useMessages(sessionId: string | undefined, paused: boolean) {
  return useQuery({
    queryKey: messagesKey(sessionId ?? ''),
    queryFn: ({ signal }) => getMessages(sessionId ?? '', signal),
    enabled: sessionId !== undefined && !paused,
    staleTime: Infinity,
    retry: (count, error) => !(error instanceof ApiError && error.status > 0) && count < 2,
  });
}
