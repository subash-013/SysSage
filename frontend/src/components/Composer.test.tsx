import { fireEvent, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { useState } from 'react';
import { describe, expect, it, vi } from 'vitest';
import { Composer } from './Composer';

interface HarnessProps {
  initial?: string;
  isStreaming?: boolean;
  onSend?: (text: string) => void;
  onStop?: () => void;
}

function Harness({
  initial = '',
  isStreaming = false,
  onSend = vi.fn(),
  onStop = vi.fn(),
}: HarnessProps) {
  const [value, setValue] = useState(initial);
  return (
    <Composer
      value={value}
      onChange={setValue}
      onSend={onSend}
      onStop={onStop}
      isStreaming={isStreaming}
    />
  );
}

describe('Composer', () => {
  it('sends the trimmed text on Enter', async () => {
    const onSend = vi.fn();
    render(<Harness onSend={onSend} />);
    await userEvent.type(screen.getByRole('textbox', { name: 'Message' }), '  why slow?  {Enter}');
    expect(onSend).toHaveBeenCalledWith('why slow?');
  });

  it('inserts a newline on Shift+Enter instead of sending', async () => {
    const onSend = vi.fn();
    render(<Harness onSend={onSend} />);
    const box = screen.getByRole('textbox', { name: 'Message' });
    await userEvent.type(box, 'line one{Shift>}{Enter}{/Shift}line two');
    expect(onSend).not.toHaveBeenCalled();
    expect(box).toHaveValue('line one\nline two');
  });

  it('disables the send button and ignores Enter when empty or whitespace-only', async () => {
    const onSend = vi.fn();
    render(<Harness onSend={onSend} />);
    const button = screen.getByRole('button', { name: 'Send message' });
    expect(button).toBeDisabled();
    await userEvent.type(screen.getByRole('textbox'), '   {Enter}');
    expect(onSend).not.toHaveBeenCalled();
    expect(button).toBeDisabled();
  });

  it('enables the send button once there is text and sends on click', async () => {
    const onSend = vi.fn();
    render(<Harness onSend={onSend} />);
    await userEvent.type(screen.getByRole('textbox'), 'hello');
    const button = screen.getByRole('button', { name: 'Send message' });
    expect(button).toBeEnabled();
    await userEvent.click(button);
    expect(onSend).toHaveBeenCalledWith('hello');
  });

  it('turns into a Stop button while streaming, and Stop calls onStop', async () => {
    const onStop = vi.fn();
    const onSend = vi.fn();
    render(<Harness initial="next question" isStreaming onStop={onStop} onSend={onSend} />);
    expect(screen.queryByRole('button', { name: 'Send message' })).toBeNull();
    const stop = screen.getByRole('button', { name: 'Stop generating' });
    expect(stop).toBeEnabled();
    await userEvent.click(stop);
    expect(onStop).toHaveBeenCalledTimes(1);
    expect(onSend).not.toHaveBeenCalled();
  });

  it('does not send on Enter while streaming', async () => {
    const onSend = vi.fn();
    render(<Harness initial="queued" isStreaming onSend={onSend} />);
    await userEvent.type(screen.getByRole('textbox'), '{Enter}');
    expect(onSend).not.toHaveBeenCalled();
  });

  it('shows a character counter near the 2000 limit and enforces it', () => {
    render(<Harness initial={'a'.repeat(1900)} />);
    expect(screen.getByText('1900 / 2000')).toBeInTheDocument();
    expect(screen.getByRole('textbox')).toHaveAttribute('maxlength', '2000');
  });

  it('hides the counter for short messages', () => {
    render(<Harness initial="short" />);
    expect(screen.queryByText(/\/ 2000/)).toBeNull();
  });

  it('does not send while an IME composition is active', () => {
    const onSend = vi.fn();
    render(<Harness initial="こんにちは" onSend={onSend} />);
    fireEvent.keyDown(screen.getByRole('textbox'), { key: 'Enter', isComposing: true });
    expect(onSend).not.toHaveBeenCalled();
  });
});
