import type { Session } from '../api/types';

export type GroupLabel = 'Today' | 'Yesterday' | 'Previous 7 days' | 'Older';

export interface SessionGroup {
  label: GroupLabel;
  sessions: Session[];
}

const LABELS: GroupLabel[] = ['Today', 'Yesterday', 'Previous 7 days', 'Older'];

function startOfDay(date: Date, dayOffset = 0): number {
  return new Date(date.getFullYear(), date.getMonth(), date.getDate() + dayOffset).getTime();
}

/** Groups sessions by local calendar day of `last_active`; empty groups are omitted. */
export function groupByDate(
  sessions: readonly Session[],
  now: number = Date.now(),
): SessionGroup[] {
  const today = new Date(now);
  const startToday = startOfDay(today);
  const startYesterday = startOfDay(today, -1);
  const startWeek = startOfDay(today, -7);

  const buckets = new Map<GroupLabel, Session[]>(LABELS.map((label) => [label, []]));
  const sorted = [...sessions].sort((newer, older) => older.last_active - newer.last_active);

  for (const session of sorted) {
    const lastActive = session.last_active;
    const label: GroupLabel =
      lastActive >= startToday
        ? 'Today'
        : lastActive >= startYesterday
          ? 'Yesterday'
          : lastActive >= startWeek
            ? 'Previous 7 days'
            : 'Older';
    buckets.get(label)?.push(session);
  }

  return LABELS.flatMap((label) => {
    const items = buckets.get(label) ?? [];
    return items.length > 0 ? [{ label, sessions: items }] : [];
  });
}
