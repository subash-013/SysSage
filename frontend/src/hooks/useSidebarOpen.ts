import { useEffect, useState, useSyncExternalStore } from 'react';

const DESKTOP_QUERY = '(min-width: 768px)';

function subscribe(callback: () => void): () => void {
  if (typeof window.matchMedia !== 'function') return () => undefined;
  const mql = window.matchMedia(DESKTOP_QUERY);
  mql.addEventListener('change', callback);
  return () => mql.removeEventListener('change', callback);
}

function getSnapshot(): boolean {
  return typeof window.matchMedia === 'function' ? window.matchMedia(DESKTOP_QUERY).matches : true;
}

export function useIsDesktop(): boolean {
  return useSyncExternalStore(subscribe, getSnapshot, () => true);
}

/** Sidebar visibility: open on desktop by default, closed (drawer) on mobile. */
export function useSidebarOpen(): [boolean, (open: boolean) => void] {
  const isDesktop = useIsDesktop();
  const [open, setOpen] = useState(isDesktop);
  useEffect(() => {
    setOpen(isDesktop);
  }, [isDesktop]);
  return [open, setOpen];
}
