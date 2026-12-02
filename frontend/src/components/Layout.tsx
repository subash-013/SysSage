import { useEffect, useRef } from 'react';
import { Outlet, useMatch, useNavigate } from 'react-router-dom';
import { useIsDesktop, useSidebarOpen } from '../hooks/useSidebarOpen';
import { useDeleteSession, useRenameSession, useSessions } from '../hooks/useSessions';
import { cn } from '../lib/cn';
import { useChatStreamStore } from '../stores/ChatStreamProvider';
import { NEW_CHAT_KEY } from '../stores/chatStreamStore';
import { HealthPill } from './HealthPill';
import { MenuIcon } from './icons';
import { LogoMark } from './Logo';
import { Sidebar } from './Sidebar';
import { ThemeToggle } from './ThemeToggle';
import { useToast } from './Toast';

export function Layout() {
  const navigate = useNavigate();
  const store = useChatStreamStore();
  const match = useMatch('/c/:sessionId');
  const sessions = useSessions();
  const renameSession = useRenameSession();
  const deleteSession = useDeleteSession();
  const toast = useToast();
  const isDesktop = useIsDesktop();
  const [open, setOpen] = useSidebarOpen();

  const menuRef = useRef<HTMLButtonElement>(null);
  const collapseRef = useRef<HTMLButtonElement>(null);
  const pendingFocus = useRef<'menu' | 'collapse' | null>(null);

  useEffect(() => {
    const want = pendingFocus.current;
    pendingFocus.current = null;
    if (want === 'menu' && !open) menuRef.current?.focus();
    if (want === 'collapse' && open) collapseRef.current?.focus();
  }, [open]);

  const closeDrawer = () => {
    if (!isDesktop) setOpen(false);
  };

  const collapse = () => {
    pendingFocus.current = 'menu';
    setOpen(false);
  };

  const openSidebar = () => {
    pendingFocus.current = 'collapse';
    setOpen(true);
  };

  useEffect(() => {
    if (isDesktop || !open) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        pendingFocus.current = 'menu';
        setOpen(false);
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [isDesktop, open, setOpen]);

  const handleNewChat = () => {
    store.dismissError(NEW_CHAT_KEY);
    void navigate('/');
    closeDrawer();
  };

  const handleRename = async (sessionId: string, title: string) => {
    try {
      await renameSession.mutateAsync({ sessionId, title });
      toast.success('Chat renamed.');
    } catch (error) {
      toast.error(
        error instanceof Error
          ? `Couldn’t rename the chat: ${error.message}`
          : 'Couldn’t rename the chat.',
      );
    }
  };

  const handleDelete = async (sessionId: string) => {
    store.stop(sessionId);
    await deleteSession.mutateAsync(sessionId);
    store.dismissError(sessionId);
    toast.success('Chat deleted.');
    if (match?.params.sessionId === sessionId) void navigate('/');
  };

  const activeTitle = sessions.data?.find(
    (session) => session.id === match?.params.sessionId,
  )?.title;

  return (
    <div className="flex h-dvh w-full overflow-hidden bg-bg text-fg">
      {open && !isDesktop ? (
        <div
          className="fixed inset-0 z-30 bg-black/40 md:hidden"
          aria-hidden="true"
          onClick={() => setOpen(false)}
        />
      ) : null}
      <div
        id="sidebar"
        className={cn(
          'fixed inset-y-0 left-0 z-40 w-sidebar max-w-[85vw] border-r border-line transition-transform',
          'md:static md:max-w-none md:shrink-0 md:translate-x-0 md:transition-none',
          open ? 'translate-x-0' : '-translate-x-full invisible md:hidden',
        )}
      >
        <Sidebar
          sessions={sessions.data ?? []}
          activeSessionId={match?.params.sessionId}
          isLoading={sessions.isPending}
          isError={sessions.isError}
          onRetry={() => void sessions.refetch()}
          onNewChat={handleNewChat}
          onCollapse={collapse}
          onNavigate={closeDrawer}
          onRename={handleRename}
          onDelete={handleDelete}
          collapseRef={collapseRef}
        />
      </div>
      <main className="flex min-w-0 flex-1 flex-col">
        <header className="flex h-14 shrink-0 items-center gap-2 border-b border-line bg-bg/80 px-3 backdrop-blur">
          {!open || !isDesktop ? (
            <button
              type="button"
              ref={menuRef}
              onClick={openSidebar}
              aria-label="Open sidebar"
              aria-controls="sidebar"
              aria-expanded={open}
              className={cn(
                'rounded-lg p-2 text-muted hover:bg-surface-hover hover:text-fg',
                open && 'md:hidden',
              )}
            >
              <MenuIcon />
            </button>
          ) : null}
          {!open ? <LogoMark size={24} className="hidden md:block" /> : null}
          <p className="min-w-0 flex-1 truncate text-sm font-medium text-fg">
            {activeTitle || (match ? 'Conversation' : 'New chat')}
          </p>
          <HealthPill />
          <ThemeToggle />
        </header>
        <div className="min-h-0 flex-1">
          <Outlet />
        </div>
      </main>
    </div>
  );
}
