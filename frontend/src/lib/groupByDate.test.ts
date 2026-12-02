import { describe, expect, it } from 'vitest';
import type { Session } from '../api/types';
import { groupByDate } from './groupByDate';

// Wednesday 2026-10-28 15:00 local time.
const NOW = new Date(2026, 9, 28, 15, 0, 0).getTime();
const at = (day: number, hour = 12): number => new Date(2026, 9, day, hour, 0, 0).getTime();

const session = (id: string, lastActive: number): Session => ({
  id,
  title: id,
  created_at: lastActive,
  last_active: lastActive,
});

describe('groupByDate', () => {
  it('returns no groups for no sessions', () => {
    expect(groupByDate([], NOW)).toEqual([]);
  });

  it('buckets by local calendar day in the documented order', () => {
    const groups = groupByDate(
      [
        session('older', at(10)),
        session('week', at(22)),
        session('yesterday-late', at(27, 23)),
        session('today-early', at(28, 0)),
        session('today', at(28, 14)),
        session('week-edge', at(21, 0)),
        session('older-edge', at(20, 23)),
      ],
      NOW,
    );

    expect(groups.map((g) => g.label)).toEqual(['Today', 'Yesterday', 'Previous 7 days', 'Older']);
    expect(groups.map((g) => g.sessions.map((s) => s.id))).toEqual([
      ['today', 'today-early'],
      ['yesterday-late'],
      ['week', 'week-edge'],
      ['older-edge', 'older'],
    ]);
  });

  it('omits empty groups', () => {
    const groups = groupByDate([session('a', at(28, 9)), session('b', at(1))], NOW);
    expect(groups.map((g) => g.label)).toEqual(['Today', 'Older']);
  });

  it('does not mutate the input array', () => {
    const input = [session('a', at(1)), session('b', at(28, 9))];
    groupByDate(input, NOW);
    expect(input.map((s) => s.id)).toEqual(['a', 'b']);
  });
});
