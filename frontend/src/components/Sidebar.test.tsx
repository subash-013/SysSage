import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router-dom';
import { describe, expect, it, vi } from 'vitest';
import type { Session } from '../api/types';
import { routerFuture } from '../lib/routerFuture';
import { Sidebar } from './Sidebar';

const NOW = new Date(2026, 9, 28, 15, 0, 0).getTime();
const at = (day: number): number => new Date(2026, 9, day, 12, 0, 0).getTime();
const session = (id: string, title: string, lastActive: number): Session => ({
  id,
  title,
  created_at: lastActive,
  last_active: lastActive,
});

const sessions = [
  session('s1', 'Why was the server slow?', at(28)),
  session('s2', 'Failed services', at(27)),
  session('s3', 'Suspicious logins', at(24)),
  session('s4', 'Disk space', at(2)),
];

function renderSidebar(props: Partial<Parameters<typeof Sidebar>[0]> = {}) {
  const onNewChat = vi.fn();
  const onCollapse = vi.fn();
  render(
    <MemoryRouter future={routerFuture}>
      <Sidebar
        sessions={sessions}
        activeSessionId="s2"
        onNewChat={onNewChat}
        onCollapse={onCollapse}
        now={NOW}
        {...props}
      />
    </MemoryRouter>,
  );
  return { onNewChat, onCollapse };
}

describe('Sidebar', () => {
  it('is a navigation landmark with the app name', () => {
    renderSidebar();
    const nav = screen.getByRole('navigation', { name: 'Conversation history' });
    expect(within(nav).getByText('SysSage')).toBeInTheDocument();
  });

  it('lists sessions grouped by date under Recent', () => {
    renderSidebar();
    expect(screen.getByRole('heading', { name: 'Recent' })).toBeInTheDocument();
    for (const [label, title] of [
      ['Today', 'Why was the server slow?'],
      ['Yesterday', 'Failed services'],
      ['Previous 7 days', 'Suspicious logins'],
      ['Older', 'Disk space'],
    ] as const) {
      const group = screen.getByRole('region', { name: label });
      expect(within(group).getByRole('link', { name: title })).toBeInTheDocument();
    }
    expect(screen.getAllByRole('link')).toHaveLength(4);
  });

  it('links each conversation to /c/:id', () => {
    renderSidebar();
    expect(screen.getByRole('link', { name: 'Disk space' })).toHaveAttribute('href', '/c/s4');
  });

  it('marks only the active conversation with aria-current', () => {
    renderSidebar();
    expect(screen.getByRole('link', { name: 'Failed services' })).toHaveAttribute(
      'aria-current',
      'page',
    );
    expect(screen.getByRole('link', { name: 'Disk space' })).not.toHaveAttribute('aria-current');
  });

  it('has no active item on the new-chat screen', () => {
    renderSidebar({ activeSessionId: undefined });
    for (const link of screen.getAllByRole('link')) {
      expect(link).not.toHaveAttribute('aria-current');
    }
  });

  it('calls onNewChat and onCollapse from their buttons', async () => {
    const { onNewChat, onCollapse } = renderSidebar();
    await userEvent.click(screen.getByRole('button', { name: /new chat/i }));
    await userEvent.click(screen.getByRole('button', { name: 'Collapse sidebar' }));
    expect(onNewChat).toHaveBeenCalledTimes(1);
    expect(onCollapse).toHaveBeenCalledTimes(1);
  });

  it('moves focus between conversations with the arrow keys', async () => {
    renderSidebar();
    const links = screen.getAllByRole('link');
    links[0]?.focus();
    await userEvent.keyboard('{ArrowDown}');
    expect(links[1]).toHaveFocus();
    await userEvent.keyboard('{End}');
    expect(links[3]).toHaveFocus();
    await userEvent.keyboard('{ArrowUp}');
    expect(links[2]).toHaveFocus();
  });

  it('shows an empty state', () => {
    renderSidebar({ sessions: [] });
    expect(screen.getByText('No conversations yet.')).toBeInTheDocument();
  });

  it('shows a loading placeholder', () => {
    renderSidebar({ sessions: [], isLoading: true });
    expect(screen.getByText('Loading…')).toBeInTheDocument();
  });

  it('shows an error with Retry', async () => {
    const onRetry = vi.fn();
    renderSidebar({ sessions: [], isError: true, onRetry });
    await userEvent.click(screen.getByRole('button', { name: 'Retry' }));
    expect(onRetry).toHaveBeenCalled();
  });

  describe('chat actions', () => {
    const open = async (title: string) => {
      await userEvent.click(screen.getByRole('button', { name: `Options for ${title}` }));
    };

    it('offers Rename and Delete from a menu beside each chat', async () => {
      renderSidebar({ onRename: vi.fn(), onDelete: vi.fn() });
      expect(screen.getAllByRole('button', { name: /^Options for / })).toHaveLength(4);
      await open('Disk space');
      const menu = screen.getByRole('menu', { name: 'Actions for Disk space' });
      expect(within(menu).getByRole('menuitem', { name: 'Rename' })).toBeInTheDocument();
      expect(within(menu).getByRole('menuitem', { name: 'Delete' })).toBeInTheDocument();
    });

    it('shows no menu buttons when no actions are provided', () => {
      renderSidebar();
      expect(screen.queryByRole('button', { name: /^Options for / })).not.toBeInTheDocument();
    });

    it('asks for confirmation before deleting', async () => {
      const onDelete = vi.fn().mockResolvedValue(undefined);
      renderSidebar({ onRename: vi.fn(), onDelete });
      await open('Disk space');
      await userEvent.click(screen.getByRole('menuitem', { name: 'Delete' }));

      const dialog = screen.getByRole('alertdialog');
      expect(within(dialog).getByText(/are you sure you want to delete/i)).toBeInTheDocument();
      expect(onDelete).not.toHaveBeenCalled();
      await userEvent.click(within(dialog).getByRole('button', { name: 'Delete' }));
      expect(onDelete).toHaveBeenCalledWith('s4');
      expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument();
    });

    it('does not delete when the dialog is cancelled', async () => {
      const onDelete = vi.fn().mockResolvedValue(undefined);
      renderSidebar({ onRename: vi.fn(), onDelete });
      await open('Failed services');
      await userEvent.click(screen.getByRole('menuitem', { name: 'Delete' }));
      await userEvent.click(screen.getByRole('button', { name: 'Cancel' }));
      expect(onDelete).not.toHaveBeenCalled();
      expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument();
    });

    it('keeps the dialog open and shows the error when deleting fails', async () => {
      const onDelete = vi.fn().mockRejectedValue(new Error('The server is unreachable.'));
      renderSidebar({ onRename: vi.fn(), onDelete });
      await open('Disk space');
      await userEvent.click(screen.getByRole('menuitem', { name: 'Delete' }));
      await userEvent.click(
        within(screen.getByRole('alertdialog')).getByRole('button', { name: 'Delete' }),
      );
      expect(await screen.findByRole('alert')).toHaveTextContent('The server is unreachable.');
      expect(screen.getByRole('alertdialog')).toBeInTheDocument();
    });

    it('renames a chat inline with Enter', async () => {
      const onRename = vi.fn().mockResolvedValue(undefined);
      renderSidebar({ onRename, onDelete: vi.fn() });
      await open('Disk space');
      await userEvent.click(screen.getByRole('menuitem', { name: 'Rename' }));
      const input = screen.getByRole('textbox', { name: 'Chat name' });
      expect(input).toHaveValue('Disk space');
      await userEvent.clear(input);
      await userEvent.type(input, 'Disk alerts{Enter}');
      expect(onRename).toHaveBeenCalledWith('s4', 'Disk alerts');
      expect(screen.queryByRole('textbox')).not.toBeInTheDocument();
    });

    it('cancels a rename with Escape and ignores unchanged or empty names', async () => {
      const onRename = vi.fn().mockResolvedValue(undefined);
      renderSidebar({ onRename, onDelete: vi.fn() });
      await open('Disk space');
      await userEvent.click(screen.getByRole('menuitem', { name: 'Rename' }));
      await userEvent.type(screen.getByRole('textbox'), ' extra{Escape}');
      expect(onRename).not.toHaveBeenCalled();
      expect(screen.getByRole('link', { name: 'Disk space' })).toBeInTheDocument();

      await open('Disk space');
      await userEvent.click(screen.getByRole('menuitem', { name: 'Rename' }));
      await userEvent.clear(screen.getByRole('textbox'));
      await userEvent.keyboard('{Enter}');
      expect(onRename).not.toHaveBeenCalled();
    });
  });
});
