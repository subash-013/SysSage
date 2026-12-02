import { type Health } from '../api/client';
import { useHealth } from '../hooks/useHealth';
import { cn } from '../lib/cn';

/** A sample older than this means the daemon has stopped recording. */
export const STALE_AFTER_S = 180;

type Tone = 'ok' | 'warn' | 'bad' | 'idle';

export interface HealthView {
  tone: Tone;
  label: string;
  detail: string;
}

export function describeHealth(data: Health | undefined, failed: boolean): HealthView {
  if (failed) {
    return {
      tone: 'bad',
      label: 'Backend unreachable',
      detail: 'Could not reach the SysSage server.',
    };
  }
  if (!data) return { tone: 'idle', label: 'Checking…', detail: 'Checking system status.' };

  // Age is measured with the server's clock, so a skewed browser clock cannot fake "idle".
  const age =
    data.last_metric_ts === null ? null : Math.max(0, data.server_time - data.last_metric_ts);
  const sample = age === null ? 'no samples yet' : `last sample ${Math.round(age)}s ago`;
  const detail = `Events database: ${data.events_db} · Model server: ${data.ollama} · ${sample}`;

  if (data.events_db !== 'ok') {
    return { tone: 'bad', label: 'No data', detail: `The events database is ${data.events_db}.` };
  }
  if (data.ollama !== 'ok') return { tone: 'warn', label: 'Model offline', detail };
  if (age === null || age > STALE_AFTER_S) return { tone: 'warn', label: 'Collector idle', detail };
  return { tone: 'ok', label: 'Monitoring live', detail };
}

const DOT: Record<Tone, string> = {
  ok: 'bg-success',
  warn: 'bg-warning',
  bad: 'bg-danger',
  idle: 'bg-muted',
};

export function HealthPill() {
  const health = useHealth();
  const view = describeHealth(health.data, health.isError);
  return (
    <div
      role="status"
      title={view.detail}
      className="flex items-center gap-2 rounded-full border border-line bg-surface px-3 py-1 text-xs font-medium text-fg"
    >
      <span className="relative flex h-2 w-2" aria-hidden="true">
        {view.tone === 'ok' ? (
          <span className="absolute inline-flex h-full w-full animate-ping rounded-full bg-success opacity-60" />
        ) : null}
        <span className={cn('relative inline-flex h-2 w-2 rounded-full', DOT[view.tone])} />
      </span>
      <span className="hidden sm:inline">{view.label}</span>
      <span className="sr-only">. {view.detail}</span>
    </div>
  );
}
