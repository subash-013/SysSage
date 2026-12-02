import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import { MessageBubble } from './MessageBubble';

describe('MessageBubble', () => {
  it('renders a user message as plain text', () => {
    render(<MessageBubble message={{ key: '1', role: 'user', content: '**not bold**' }} />);
    expect(screen.getByText('**not bold**')).toBeInTheDocument();
  });

  it('renders assistant markdown: headings, lists, tables, inline and block code', () => {
    const content = [
      '## Findings',
      '',
      '- first',
      '- second',
      '',
      '| unit | status |',
      '| --- | --- |',
      '| app.service | failed |',
      '',
      'Run `systemctl status app` now.',
      '',
      '```',
      'journalctl -u app',
      '```',
    ].join('\n');
    render(<MessageBubble message={{ key: '1', role: 'assistant', content }} />);

    expect(screen.getByRole('heading', { level: 2, name: 'Findings' })).toBeInTheDocument();
    expect(screen.getAllByRole('listitem')).toHaveLength(2);
    expect(screen.getByRole('table')).toBeInTheDocument();
    expect(screen.getByRole('cell', { name: 'app.service' })).toBeInTheDocument();
    expect(screen.getByText('systemctl status app').tagName).toBe('CODE');
    expect(screen.getByText('journalctl -u app').closest('pre')).not.toBeNull();
  });

  it('renders [E1234] citations as monospace chips', () => {
    render(
      <MessageBubble
        message={{
          key: '1',
          role: 'assistant',
          content: 'The java process was killed [E4412] and the unit failed [E4415].',
        }}
      />,
    );
    const chips = screen.getAllByTestId('citation');
    expect(chips.map((c) => c.textContent)).toEqual(['E4412', 'E4415']);
    expect(chips[0]).toHaveClass('font-mono');
    expect(chips[0]?.tagName).toBe('SPAN');
  });

  it('keeps an unseparated prose conclusion out of a multi-column table', () => {
    const content = [
      '| Metric | Value |',
      '| --- | --- |',
      '| Disk | 42 |',
      'The highest disk usage was 42. See [E12].',
    ].join('\n');
    render(<MessageBubble message={{ key: '1', role: 'assistant', content }} />);
    const table = screen.getByRole('table');
    expect(within(table).getAllByRole('row')).toHaveLength(2);
    expect(within(table).queryByText(/highest disk/)).toBeNull();
    expect(screen.getByText(/highest disk/).tagName).toBe('P');
    expect(screen.getByTestId('citation')).toHaveTextContent('E12');
  });

  it('keeps explicit piped table rows and single-column tables intact', () => {
    const content = [
      '| Metric | Value |',
      '| --- | --- |',
      '| Status is normal. | |',
      '',
      '| Note |',
      '| --- |',
      'This is a row.',
    ].join('\n');
    render(<MessageBubble message={{ key: '1', role: 'assistant', content }} />);
    expect(screen.getByRole('cell', { name: 'Status is normal.' })).toBeInTheDocument();
    expect(screen.getByRole('cell', { name: 'This is a row.' })).toBeInTheDocument();
  });

  it('does not turn citations inside code into chips', () => {
    render(
      <MessageBubble message={{ key: '1', role: 'assistant', content: 'Literal `[E1]` text' }} />,
    );
    expect(screen.queryByTestId('citation')).toBeNull();
    expect(screen.getByText('[E1]')).toBeInTheDocument();
  });

  it('does not render raw HTML', () => {
    render(
      <MessageBubble
        message={{ key: '1', role: 'assistant', content: 'hi <img src=x onerror="alert(1)">' }}
      />,
    );
    expect(document.querySelector('img')).toBeNull();
  });

  it('shows the status line and pulsing dots before the first token, in a polite live region', () => {
    const { container } = render(
      <MessageBubble
        message={{
          key: '1',
          role: 'assistant',
          content: '',
          streaming: true,
          statusText: 'Collecting memory and disk events…',
        }}
      />,
    );
    expect(screen.getByText('Collecting memory and disk events…')).toBeInTheDocument();
    expect(screen.getByTestId('pulsing-dots')).toBeInTheDocument();
    expect(container.querySelector('[aria-live="polite"]')).not.toBeNull();
  });

  it('hides status and dots once tokens arrive', () => {
    render(
      <MessageBubble
        message={{
          key: '1',
          role: 'assistant',
          content: 'Hello',
          streaming: true,
          statusText: 'Collecting…',
        }}
      />,
    );
    expect(screen.queryByTestId('pulsing-dots')).toBeNull();
    expect(screen.queryByText('Collecting…')).toBeNull();
  });

  it('shows an inline error with a working Retry button', async () => {
    const onRetry = vi.fn();
    render(
      <MessageBubble
        message={{
          key: '1',
          role: 'assistant',
          content: '',
          error: { code: 'llm_unavailable', message: 'Could not reach the local model.' },
        }}
        onRetry={onRetry}
      />,
    );
    const alert = screen.getByRole('alert');
    expect(alert).toHaveTextContent('Could not reach the local model.');
    await userEvent.click(within(alert).getByRole('button', { name: 'Retry' }));
    expect(onRetry).toHaveBeenCalledTimes(1);
  });

  describe('long lists and tables', () => {
    const bullets = (n: number) =>
      Array.from({ length: n }, (_, i) => `- service-${i + 1}`).join('\n');

    it('shows the first 10 items of a long list and reveals the rest on demand', async () => {
      render(<MessageBubble message={{ key: '1', role: 'assistant', content: bullets(57) }} />);
      expect(screen.getAllByRole('listitem')).toHaveLength(10);
      expect(screen.queryByText('service-11')).toBeNull();

      await userEvent.click(screen.getByRole('button', { name: 'Show all 57' }));
      expect(screen.getAllByRole('listitem')).toHaveLength(57);
      expect(screen.getByText('service-57')).toBeInTheDocument();

      await userEvent.click(screen.getByRole('button', { name: 'Show top 10' }));
      expect(screen.getAllByRole('listitem')).toHaveLength(10);
    });

    it('leaves lists of 10 or fewer untouched', () => {
      render(<MessageBubble message={{ key: '1', role: 'assistant', content: bullets(10) }} />);
      expect(screen.getAllByRole('listitem')).toHaveLength(10);
      expect(screen.queryByRole('button', { name: /show all/i })).toBeNull();
    });

    it('collapses long table bodies the same way', async () => {
      const rows = Array.from({ length: 14 }, (_, i) => `| day-${i + 1} | ${i} |`).join('\n');
      const content = `| day | value |\n| --- | --- |\n${rows}`;
      render(<MessageBubble message={{ key: '1', role: 'assistant', content }} />);
      expect(screen.getAllByRole('row')).toHaveLength(11); // header + 10
      await userEvent.click(screen.getByRole('button', { name: 'Show all 14' }));
      expect(screen.getAllByRole('row')).toHaveLength(15);
    });
  });
});
