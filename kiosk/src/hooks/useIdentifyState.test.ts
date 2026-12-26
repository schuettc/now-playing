import { describe, expect, it } from 'vitest';
import { MOTION } from '@/lib/motion';
import { nowPlaying } from '@/fixtures/nowPlaying';
import type { Guess, NowPlaying } from '@/types';
import { currentPosition, deriveIdentifyState, tapAnswered, type Tap } from './useIdentifyState';

const T = 1_000_000;
const pl = (over: Partial<NowPlaying> = {}) =>
  nowPlaying({ release_id: 100, track_position: 'A1', ...over });
const GUESS: Guess = {
  position: 'A1', title: 'Pitiful', confidence: 'high', source: 'heuristic',
  expires_in_s: null, confirmable: true,
};
/** No identifying timer running. */
const state = (over: Partial<NowPlaying>) => deriveIdentifyState(pl(over), T, null);

describe('deriveIdentifyState', () => {
  it('names how the song was recognized', () => {
    expect(state({ match_method: 'shazam' })).toBe('confirmed-shazam');
    expect(state({ match_method: 'sonos-didl' })).toBe('confirmed-shazam');
    expect(state({ match_method: 'sonos-polled' })).toBe('confirmed-shazam');
    expect(state({ match_method: 'fingerprint' })).toBe('confirmed-local');
  });

  it('is picked while a pick holds, also of only the record', () => {
    const pick = { id: 7, track_position: 'A1' };
    expect(state({ match_method: 'user-identified', certainty: 'picked', pick })).toBe('picked');
    expect(state({ match_method: 'shazam', certainty: 'heard', pick: { id: 7, track_position: null } }))
      .toBe('picked');
  });

  it('is still picked when the pick is over and nothing has named the song since', () => {
    expect(state({ match_method: 'user-identified', certainty: 'picked' })).toBe('picked');
    expect(state({ match_method: 'user-selected' })).toBe('picked');
  });

  it('is out of date before anything else is said of the song', () => {
    expect(state({ match_method: 'shazam', out_of_date: true })).toBe('out-of-date');
    expect(state({ out_of_date: true, pick: { id: 7, track_position: 'A1' } })).toBe('out-of-date');
  });

  it('awaits an answer to a guess that can be confirmed', () => {
    expect(state({ match_method: 'predicted', guess: GUESS })).toBe('awaiting-confirm');
    expect(state({ match_method: 'predicted', guess: GUESS, out_of_date: true })).toBe('awaiting-confirm');
    expect(state({ match_method: 'unmatched', guess: { ...GUESS, confirmable: false } })).toBe('needs-id');
  });

  describe('with nothing recognized', () => {
    const at = (payload: NowPlaying | null, ms: number) => deriveIdentifyState(payload, T + ms, T);

    it.each([['no payload yet', null], ['an unmatched record', pl({ match_method: 'unmatched' })]])(
      'is identifying for a while, then needs-id: %s', (_name, payload) => {
        expect(at(payload, 1_000)).toBe('identifying');
        expect(at(payload, MOTION.identifyingTimeoutMs - 1)).toBe('identifying');
        expect(at(payload, MOTION.identifyingTimeoutMs)).toBe('needs-id');
        expect(deriveIdentifyState(payload, T, null)).toBe('needs-id');
      },
    );

    it('gives way to a match or a guess at once', () => {
      expect(at(pl({ match_method: 'shazam' }), 1_000)).toBe('confirmed-shazam');
      expect(at(pl({ guess: GUESS }), 1_000)).toBe('awaiting-confirm');
    });
  });
});

describe('a tapped row', () => {
  const tap: Tap = { releaseId: 100, position: 'A2', pickBefore: null };

  it('lights at once, until the feed answers', () => {
    expect(currentPosition(pl(), tap)).toBe('A2');
    // Something else is sent before the answer: still the tapped row.
    expect(currentPosition(pl({ match_method: 'shazam' }), tap)).toBe('A2');
    expect(currentPosition(pl(), null)).toBe('A1');
  });

  it('gives way when the feed says A3 is picked: only A3 is lit', () => {
    const answered = pl({ track_position: 'A2', pick: { id: 1, track_position: 'A2' } });
    expect(tapAnswered(answered, tap)).toBe(true);
    const later = pl({ track_position: 'A3', pick: { id: 2, track_position: 'A3' } });
    expect(currentPosition(later, tap)).toBe('A3');
  });

  it('is answered by a new pick, not by the one that was there', () => {
    const second: Tap = { ...tap, pickBefore: 4 };
    expect(tapAnswered(pl({ pick: { id: 4, track_position: 'A1' } }), second)).toBe(false);
    expect(tapAnswered(pl({ pick: { id: 5, track_position: 'A2' } }), second)).toBe(true);
  });

  it('lights no row of another record', () => {
    expect(currentPosition(pl({ release_id: 7 }), tap)).toBe('A1');
  });
});
