import { describe, expect, it } from 'vitest';
import type { Health } from '../api/client';
import { describeHealth } from './HealthPill';

const NOW = 1_800_000_000;
const health = (changes: Partial<Health> = {}): Health => ({
  status: 'ok',
  events_db: 'ok',
  ollama: 'ok',
  last_metric_ts: NOW - 90,
  server_time: NOW,
  ...changes,
});

describe('describeHealth', () => {
  it('is live when a recent sample exists, measured on the server clock', () => {
    const view = describeHealth(health(), false);
    expect(view).toMatchObject({ tone: 'ok', label: 'Monitoring live' });
    expect(view.detail).toContain('last sample 90s ago');
  });

  it('flags an idle collector when the last sample is old', () => {
    expect(describeHealth(health({ last_metric_ts: NOW - 600 }), false)).toMatchObject({
      tone: 'warn',
      label: 'Collector idle',
    });
    expect(describeHealth(health({ last_metric_ts: null }), false).label).toBe('Collector idle');
  });

  it('reports the model server and the database separately', () => {
    expect(describeHealth(health({ ollama: 'unreachable' }), false)).toMatchObject({
      tone: 'warn',
      label: 'Model offline',
    });
    expect(describeHealth(health({ events_db: 'missing' }), false)).toMatchObject({
      tone: 'bad',
      label: 'No data',
    });
  });

  it('handles loading and an unreachable backend', () => {
    expect(describeHealth(undefined, false).tone).toBe('idle');
    expect(describeHealth(undefined, true)).toMatchObject({
      tone: 'bad',
      label: 'Backend unreachable',
    });
  });
});
