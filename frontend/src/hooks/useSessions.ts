import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { deleteSession, listSessions, renameSession } from '../api/client';
import type { Session } from '../api/types';
import { messagesKey, sessionsKey } from '../api/queryKeys';

export function useSessions() {
  return useQuery({
    queryKey: sessionsKey,
    queryFn: ({ signal }) => listSessions(50, signal),
  });
}

export function useRenameSession() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ sessionId, title }: { sessionId: string; title: string }) =>
      renameSession(sessionId, title),
    // Show the new name immediately; roll back if the server refuses it.
    onMutate: async ({ sessionId, title }) => {
      await queryClient.cancelQueries({ queryKey: sessionsKey });
      const previous = queryClient.getQueryData<Session[]>(sessionsKey);
      queryClient.setQueryData<Session[]>(sessionsKey, (old) =>
        old?.map((session) => (session.id === sessionId ? { ...session, title } : session)),
      );
      return { previous };
    },
    onError: (_error, _vars, context) => {
      if (context?.previous) queryClient.setQueryData(sessionsKey, context.previous);
    },
    onSettled: () => queryClient.invalidateQueries({ queryKey: sessionsKey }),
  });
}

export function useDeleteSession() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (sessionId: string) => deleteSession(sessionId),
    onSuccess: (_data, sessionId) => {
      queryClient.removeQueries({ queryKey: messagesKey(sessionId) });
    },
    onSettled: () => queryClient.invalidateQueries({ queryKey: sessionsKey }),
  });
}
