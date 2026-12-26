import type { NowPlaying } from '@/types';

/** Whole minutes since the last accepted match, 1 at the lowest; null when
 *  there has been none for this record. */
export function minutesSinceMatch(
  data: Pick<NowPlaying, 'last_recognized_at'>,
  nowMs: number,
): number | null {
  if (!data.last_recognized_at) return null;
  return Math.max(1, Math.floor((nowMs - Date.parse(data.last_recognized_at)) / 60_000));
}
