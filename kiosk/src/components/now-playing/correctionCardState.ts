import { minutesSinceMatch } from '@/lib/lastMatch';
import type { NowPlaying } from '@/types';

export type Card =
  | { kind: 'undone' }
  /** `minutes` is null when nothing has been recognized for this record. */
  | { kind: 'out-of-date'; minutes: number | null }
  | { kind: 'picked'; id: number; what: 'track' | 'record' };

interface Shown {
  /** The guess card is in the same column and asks something itself. */
  guessShown: boolean;
  /** The correction undone on this screen in the last ten seconds. */
  undoneId: number | null;
  nowMs: number;
}

/** The one card to show, or null. */
export function cardFor(
  data: NowPlaying | null,
  { guessShown, undoneId, nowMs }: Shown,
): Card | null {
  if (!data || guessShown) return null;
  const pickedSince = data.pick !== null && undoneId !== null && data.pick.id > undoneId;
  if (undoneId !== null && !pickedSince) return { kind: 'undone' };
  if (data.out_of_date) return { kind: 'out-of-date', minutes: minutesSinceMatch(data, nowMs) };
  if (!data.pick) return null;
  return {
    kind: 'picked',
    id: data.pick.id,
    what: data.pick.track_position === null ? 'record' : 'track',
  };
}
