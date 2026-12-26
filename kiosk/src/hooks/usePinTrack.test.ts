import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { pinTrackWith } from './usePinTrack';
import { useStore } from '@/store/useStore';

const args = (track_position: string) => ({ release_id: 1, track_position, entry: 'tracklist' as const });

describe('pinTrackWith', () => {
  beforeEach(() => useStore.setState({ pinErrorReason: null }));
  afterEach(() => vi.unstubAllGlobals());

  it('says which track is playing, whatever record is on screen', async () => {
    const fetchMock = vi.fn().mockResolvedValue(new Response('{"ok":true}'));
    vi.stubGlobal('fetch', fetchMock);
    const identify = { tap: vi.fn(), clearTap: vi.fn() };
    expect(await pinTrackWith(identify, args('A2'))).toEqual({ ok: true });
    expect(identify.tap).toHaveBeenCalledWith(1, 'A2');
    expect(fetchMock.mock.calls[0][0]).toBe('/api/playing');
  });

  it('a stale failure from one row does not revert a newer tap on another', async () => {
    let failFirst: (err: unknown) => void = () => {};
    vi.stubGlobal('fetch', vi.fn()
      .mockImplementationOnce(() => new Promise((_, reject) => { failFirst = reject; }))
      .mockResolvedValueOnce(new Response('{}')));
    // Each tracklist row calls the hook itself; they share only the context.
    const identify = { tap: vi.fn(), clearTap: vi.fn() };

    const a2 = pinTrackWith(identify, args('A2'));
    const a3 = pinTrackWith(identify, args('A3'));
    expect((await a3).ok).toBe(true);
    failFirst(new TypeError('network'));
    expect((await a2).ok).toBe(false);

    expect(identify.clearTap).not.toHaveBeenCalled();
    expect(useStore.getState().pinErrorReason).toBeNull();
  });

  it('reverts the tap and says why when the latest request is refused', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(
      new Response('{"ok":false,"reason":"unknown-track"}', { status: 404 }),
    ));
    const identify = { tap: vi.fn(), clearTap: vi.fn() };
    await pinTrackWith(identify, args('A2'));
    expect(identify.clearTap).toHaveBeenCalledTimes(1);
    expect(useStore.getState().pinErrorReason).toBe('unknown-track');
  });
});
