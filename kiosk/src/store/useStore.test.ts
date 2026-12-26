import { nowPlaying } from '@/fixtures/nowPlaying';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { albumContextKey, useStore } from './useStore';

describe('albumContextKey', () => {
  it('prefers release_id when provided', () => {
    expect(albumContextKey({ releaseId: 42 })).toBe('rid:42');
  });

  it('falls back to artist|album when release_id is absent', () => {
    expect(albumContextKey({ artist: 'Boards of Canada', album: 'Geogaddi' }))
      .toBe('name:Boards of Canada|Geogaddi');
  });

  it('prefers release_id even when artist/album also provided', () => {
    expect(albumContextKey({ releaseId: 7, artist: 'X', album: 'Y' })).toBe('rid:7');
  });

  it('returns null when neither release_id nor full artist+album available', () => {
    expect(albumContextKey({})).toBeNull();
    expect(albumContextKey({ artist: 'X' })).toBeNull();
    expect(albumContextKey({ album: 'Y' })).toBeNull();
  });

  it('treats releaseId 0 as a valid id (not falsy fallthrough)', () => {
    expect(albumContextKey({ releaseId: 0 })).toBe('rid:0');
  });
});

describe('pulseLearningChip', () => {
  it('starts at 0 and increments on each call', () => {
    // Reset by setting state directly — useStore is a singleton.
    useStore.setState({ learningChipPulses: 0 });
    expect(useStore.getState().learningChipPulses).toBe(0);
    useStore.getState().pulseLearningChip();
    expect(useStore.getState().learningChipPulses).toBe(1);
    useStore.getState().pulseLearningChip();
    useStore.getState().pulseLearningChip();
    expect(useStore.getState().learningChipPulses).toBe(3);
  });
});

describe('lastRecognizedAt', () => {
  it('is not stamped by a payload that identifies nothing', () => {
    useStore.setState({ payload: null, lastRecognizedAt: null });
    // What the backend sends for a Sonos source with no track metadata.
    useStore.getState().setPayload(nowPlaying({
      ts: 't', state: 'PLAYING', source: 'airplay',
      title: null, artist: null, album: null, art_url: null,
    }));
    expect(useStore.getState().lastRecognizedAt).toBeNull();
  });

  it('is stamped when a title first appears', () => {
    useStore.setState({ payload: null, lastRecognizedAt: null });
    useStore.getState().setPayload(nowPlaying({ source: 'airplay', title: 'X' }));
    expect(useStore.getState().lastRecognizedAt).not.toBeNull();
  });
});

describe('showUndone', () => {
  afterEach(() => vi.useRealTimers());

  it('lasts ten seconds from the latest undo', () => {
    vi.useFakeTimers();
    const undone = () => useStore.getState().undoneId;
    useStore.getState().showUndone(7);
    vi.advanceTimersByTime(6_000);
    useStore.getState().showUndone(8);
    vi.advanceTimersByTime(9_999);
    expect(undone()).toBe(8);
    vi.advanceTimersByTime(1);
    expect(undone()).toBeNull();
  });
});
