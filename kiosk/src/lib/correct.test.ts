import { afterEach, describe, expect, it, vi } from 'vitest';
import { forget, sayPlaying, undo } from './correct';

function answer(status: number, body: unknown) {
  const mock = vi.fn().mockResolvedValue(new Response(JSON.stringify(body), { status }));
  vi.stubGlobal('fetch', mock);
  return () => {
    const [url, init] = mock.mock.calls[0];
    return { url, method: init.method, type: init.headers['Content-Type'], body: JSON.parse(init.body) };
  };
}

afterEach(() => {
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

describe('what is posted', () => {
  it.each([
    ['a track', () => sayPlaying(101, 'A3'), '/api/playing', { release_id: 101, track_position: 'A3' }],
    ['only a record', () => sayPlaying(101), '/api/playing', { release_id: 101 }],
    ['undo this one', () => undo(7), '/api/undo', { correction_id: 7 }],
    ['undo the latest', () => undo(), '/api/undo', {}],
    ['forget', () => forget(101, 'A3'), '/api/forget', { release_id: 101, track_position: 'A3' }],
  ])('%s', async (_name, call, url, body) => {
    const sent = answer(200, { ok: true, correction_id: 7 });
    expect(await call()).toEqual({ ok: true });
    expect(sent()).toEqual({ url, method: 'POST', type: 'application/json', body });
  });
});

describe('what comes back', () => {
  it("is the server's word for a refusal", async () => {
    answer(409, { ok: false, reason: 'not-a-record' });
    expect(await sayPlaying(101, 'A3')).toEqual({ ok: false, reason: 'not-a-record' });
  });

  it('is unknown when an error says nothing', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response('<html>', { status: 500 })));
    expect(await undo()).toEqual({ ok: false, reason: 'unknown' });
  });

  it('is network when there is no answer', async () => {
    vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new TypeError('failed')));
    expect(await undo()).toEqual({ ok: false, reason: 'network' });
  });

  it('is timeout after five seconds', async () => {
    vi.useFakeTimers();
    vi.stubGlobal('fetch', vi.fn((_url: string, init: RequestInit) => new Promise((_, reject) => {
      init.signal!.addEventListener('abort', () => reject(new DOMException('', 'AbortError')));
    })));
    const result = undo();
    await vi.advanceTimersByTimeAsync(5_000);
    expect(await result).toEqual({ ok: false, reason: 'timeout' });
  });
});
