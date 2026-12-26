import { describe, expect, it } from 'vitest';
import { nowPlaying } from '@/fixtures/nowPlaying';
import { pillContent } from './StatusPill';

const NOW = Date.parse('2026-12-26T12:10:00Z');

describe('pillContent', () => {
  it.each([
    ['confirmed-shazam', 'VINYL', 'Shazam · matched', 'var(--dot-ok)', false],
    ['confirmed-local', 'VINYL', 'Fingerprint · remembered', 'var(--dot-ok)', false],
    // The card below the title says the rest.
    ['awaiting-confirm', 'VINYL · BEST GUESS', '', 'var(--dot-wait)', true],
    ['identifying', 'VINYL', 'identifying…', 'var(--dot-wait)', true],
    ['picked', 'VINYL', 'Picked by you', 'var(--dot-user)', false],
    ['needs-id', 'VINYL', 'Unknown · help identify', 'var(--dot-idle)', false],
  ] as const)('%s', (state, label, sub, dot, pulse) => {
    expect(pillContent(nowPlaying(), state, NOW)).toEqual({ label, sub, dot, pulse });
  });

  it('out-of-date says how long ago the last match was', () => {
    const at = (last_recognized_at: string | null, now = NOW) =>
      pillContent(nowPlaying({ out_of_date: true, last_recognized_at }), 'out-of-date', now);
    expect(at('2026-12-26T12:07:00Z')).toEqual({
      label: 'VINYL', sub: 'Last matched 3 min ago', dot: 'var(--dot-wait)', pulse: false,
    });
    expect(at('2026-12-26T12:09:50Z').sub).toBe('Last matched 1 min ago');
    // It keeps counting with nothing new from the server.
    expect(at('2026-12-26T12:07:00Z', NOW + 60_000).sub).toBe('Last matched 4 min ago');
    expect(at(null).sub).toBe('Nothing recognized yet');
  });

  it('says nothing about matching for a source that names its own songs', () => {
    expect(pillContent(nowPlaying({ source: 'airplay' }), 'confirmed-shazam', NOW)).toMatchObject({
      label: 'AIRPLAY', sub: '',
    });
    expect(pillContent(nowPlaying({ source: 'streaming' }), 'confirmed-shazam', NOW).sub).toBe('');
  });
});
