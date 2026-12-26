import type { NowPlaying } from '@/types';

/** A payload as the server sends it, with every field that is always there. */
export function nowPlaying(over: Partial<NowPlaying> = {}): NowPlaying {
  return {
    ts: '2026-12-26T12:00:00Z',
    state: 'PLAYING',
    source: 'vinyl',
    certainty: null,
    pick: null,
    last_recognized_at: null,
    out_of_date: false,
    guess: null,
    ...over,
  };
}
