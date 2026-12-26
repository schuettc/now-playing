import type { NowPlaying } from './feed.gen';

export type { AlternateRelease, Guess, NowPlaying, QueueItem, Track as TracklistItem } from './feed.gen';

export type Source = NowPlaying['source'];
export type MatchMethod = NonNullable<NowPlaying['match_method']>;

/**
 * How sure the screen is of what it shows, for the pill and what follows
 * from it. Worked out from the feed by `useIdentifyState`.
 *
 * - `confirmed-shazam`: recognized by Shazam, or named by Sonos.
 * - `confirmed-local`: recognized by a fingerprint.
 * - `picked`: the user said so.
 * - `out-of-date`: the song should be over and nothing is being recognized.
 * - `awaiting-confirm`: a guess to answer.
 * - `identifying`: nothing recognized yet, for the first 45 seconds of a
 *   record. Keeps the loud `needs-id` screen away while the Pi is trying.
 * - `needs-id`: nothing recognized.
 */
export type IdentifyState =
  | 'confirmed-shazam'
  | 'confirmed-local'
  | 'picked'
  | 'out-of-date'
  | 'awaiting-confirm'
  | 'identifying'
  | 'needs-id';

export interface AlbumStats {
  release_id: number;
  play_count: number;
  last_played_at: number | null;
  first_played_at: number | null;
}

export type WireMessage = { type: 'now_playing'; payload: NowPlaying };
