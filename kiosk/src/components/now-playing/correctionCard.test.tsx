import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it, vi } from 'vitest';
import { nowPlaying } from '@/fixtures/nowPlaying';
import type { NowPlaying } from '@/types';
import { CorrectionCardView } from './CorrectionCard';
import { cardFor } from './correctionCardState';

const NOW = Date.parse('2026-12-26T12:10:00Z');
const minutesAgo = (n: number) => new Date(NOW - n * 60_000).toISOString();
const PICKED = { pick: { id: 7, track_position: 'A4' } };
const STALE = { out_of_date: true, last_recognized_at: minutesAgo(3) };

const card = (
  over: Partial<NowPlaying>,
  { guessShown = false, undoneId = null as number | null } = {},
) => cardFor(nowPlaying(over), { guessShown, undoneId, nowMs: NOW });

describe('which card shows', () => {
  it('none for a song the Pi heard', () => {
    expect(card({ match_method: 'shazam' })).toBeNull();
    expect(cardFor(null, { guessShown: false, undoneId: null, nowMs: NOW })).toBeNull();
  });

  it('a picked track, and a picked record', () => {
    expect(card(PICKED)).toEqual({ kind: 'picked', id: 7, what: 'track' });
    expect(card({ pick: { id: 8, track_position: null } })).toEqual({
      kind: 'picked', id: 8, what: 'record',
    });
  });

  it('out of date before a pick, and undone before both', () => {
    expect(card({ ...PICKED, ...STALE })?.kind).toBe('out-of-date');
    expect(card({ ...PICKED, ...STALE }, { undoneId: 9 })?.kind).toBe('undone');
  });

  it('a pick made after the undo, not the note about it', () => {
    expect(card(PICKED, { undoneId: 6 })?.kind).toBe('picked');
    // The pick before the undone one is back.
    expect(card(PICKED, { undoneId: 8 })?.kind).toBe('undone');
  });

  it('none while the guess card shows', () => {
    for (const over of [PICKED, STALE, {}]) {
      expect(card(over, { guessShown: true, undoneId: 9 })).toBeNull();
    }
  });

  it('counts whole minutes since the last match, one at the lowest', () => {
    const minutes = (n: number) => {
      const c = card({ out_of_date: true, last_recognized_at: minutesAgo(n) });
      return c?.kind === 'out-of-date' ? c.minutes : undefined;
    };
    expect([0, 0.5, 1.9, 2, 14.99].map(minutes)).toEqual([1, 1, 1, 2, 14]);
    expect(card({ out_of_date: true })).toMatchObject({ minutes: null });
  });
});

describe('what it says', () => {
  const text = (over: Partial<NowPlaying>, undoneId: number | null = null) =>
    renderToStaticMarkup(
      <CorrectionCardView card={card(over, { undoneId })!} busy={false} onUndo={vi.fn()} onAsk={vi.fn()} />,
    ).replace(/<\/(span|div|button)>/g, '|').replace(/<[^>]+>/g, '').replace(/\|+/g, '|');

  it('for a pick', () => {
    expect(text(PICKED)).toBe('You picked this|Undo|');
    expect(text({ pick: { id: 7, track_position: null } })).toBe('You picked this record|Undo|');
  });

  it('after an undo', () => {
    expect(text({}, 7)).toBe('Undone|The Pi also forgot what it learned from your pick.|');
  });

  it('when it may be out of date', () => {
    expect(text(STALE)).toBe(
      'May be out of date|Nothing recognized for 3 minutes. The next song may be playing.|What’s playing?|',
    );
    expect(text({ out_of_date: true, last_recognized_at: minutesAgo(1) })).toContain('for 1 minute.');
    expect(text({ out_of_date: true })).toContain('|Nothing recognized yet.|');
  });
});
