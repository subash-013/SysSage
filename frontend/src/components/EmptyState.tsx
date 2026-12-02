import { LogoMark } from './Logo';

interface Suggestion {
  title: string;
  prompt: string;
  hint: string;
}

const SUGGESTIONS: Suggestion[] = [
  {
    title: 'System health',
    prompt: 'Give me an overall health summary for the last hour.',
    hint: 'Metrics and warnings at a glance',
  },
  {
    title: 'Abnormal behaviour',
    prompt: 'Did you see any abnormal behaviour in the past 3 days?',
    hint: 'Grouped warning and error events',
  },
  {
    title: 'CPU trend',
    prompt: 'Show the highest CPU usage per day for the past 5 days in a table.',
    hint: 'Per-day peaks, computed from the data',
  },
  {
    title: 'Running services',
    prompt: 'What services are running as daemons?',
    hint: 'Live list from systemd',
  },
  {
    title: 'Root cause',
    prompt: 'Why was the CPU pressure high on the busiest day?',
    hint: 'Evidence-based explanation with event IDs',
  },
  {
    title: 'What can you do?',
    prompt: 'What are your capabilities?',
    hint: 'Data sources and limits',
  },
];

interface EmptyStateProps {
  onPick?: (prompt: string) => void;
}

export function EmptyState({ onPick }: EmptyStateProps) {
  return (
    <div className="mx-auto flex w-full max-w-3xl flex-col items-center px-6 pb-6 pt-4">
      <LogoMark size={48} />
      <h1 className="mt-5 text-center text-3xl font-semibold tracking-tight text-fg">
        How can I help with your system?
      </h1>
      <p className="mt-2 max-w-xl text-center text-sm leading-relaxed text-muted">
        Ask in plain language. Answers come from the metrics and events recorded on this machine,
        and nothing leaves it.
      </p>
      {onPick ? (
        <ul className="mt-8 grid w-full grid-cols-1 gap-3 sm:grid-cols-2">
          {SUGGESTIONS.map((suggestion) => (
            <li key={suggestion.title}>
              <button
                type="button"
                onClick={() => onPick(suggestion.prompt)}
                className="group h-full w-full rounded-xl border border-line bg-surface p-4 text-left shadow-sm transition hover:-translate-y-0.5 hover:border-accent/50 hover:shadow-md"
              >
                <span className="block text-sm font-semibold text-fg">{suggestion.title}</span>
                <span className="mt-1 block text-sm text-muted">{suggestion.hint}</span>
                <span className="mt-3 block truncate text-xs text-accent opacity-80 group-hover:opacity-100">
                  “{suggestion.prompt}”
                </span>
              </button>
            </li>
          ))}
        </ul>
      ) : null}
    </div>
  );
}
