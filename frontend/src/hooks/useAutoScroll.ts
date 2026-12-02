import { useCallback, useLayoutEffect, useRef, useState } from 'react';

const NEAR_BOTTOM_PX = 80;

/**
 * Keeps a scroll container pinned to the bottom while `contentKey` changes, unless the user
 * has scrolled up. `resetKey` (e.g. the session id) forces a jump to the bottom.
 */
export function useAutoScroll(contentKey: unknown, resetKey: unknown) {
  const containerRef = useRef<HTMLDivElement>(null);
  const pinnedRef = useRef(true);
  const [showJump, setShowJump] = useState(false);

  const scrollToBottom = useCallback(() => {
    const el = containerRef.current;
    if (!el) return;
    pinnedRef.current = true;
    setShowJump(false);
    el.scrollTo({ top: el.scrollHeight });
  }, []);

  const onScroll = useCallback(() => {
    const el = containerRef.current;
    if (!el) return;
    const pinned = el.scrollHeight - el.scrollTop - el.clientHeight < NEAR_BOTTOM_PX;
    pinnedRef.current = pinned;
    setShowJump(!pinned);
  }, []);

  useLayoutEffect(() => {
    pinnedRef.current = true;
    setShowJump(false);
  }, [resetKey]);

  useLayoutEffect(() => {
    const el = containerRef.current;
    if (el && pinnedRef.current) el.scrollTo({ top: el.scrollHeight });
  }, [contentKey, resetKey]);

  return { containerRef, showJump, scrollToBottom, onScroll };
}
