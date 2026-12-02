import { useQuery } from '@tanstack/react-query';
import { getHealth } from '../api/client';

export const healthKey = ['health'] as const;
const REFRESH_MS = 30_000;

export function useHealth() {
  return useQuery({
    queryKey: healthKey,
    queryFn: ({ signal }) => getHealth(signal),
    refetchInterval: REFRESH_MS,
    retry: false,
  });
}
