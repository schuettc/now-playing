/**
 * Tests for postIdentify — the pure async POST helper extracted from
 * useSubmit for testability. Verifies that onPickSuccess is called only
 * on POST success and that showToast receives the right messages.
 */
import { describe, expect, it, vi, beforeEach } from 'vitest';
import { postIdentify } from './useSubmit';

describe('postIdentify — onPickSuccess threading', () => {
  beforeEach(() => {
    vi.unstubAllGlobals();
  });

  const runWithFetch = async (
    fetchMock: ReturnType<typeof vi.fn>,
    opts: { includeOnPickSuccess?: boolean } = {},
  ) => {
    vi.stubGlobal('fetch', fetchMock);
    const showToast = vi.fn();
    const onPickSuccess = opts.includeOnPickSuccess === false ? undefined : vi.fn();
    const result = await postIdentify({
      releaseId: 10,
      trackPosition: 'A1',
      showToast,
      onPickSuccess,
    });
    return { result, showToast, onPickSuccess };
  };

  it('calls onPickSuccess and returns ok:true on POST success', async () => {
    const { result, showToast, onPickSuccess } = await runWithFetch(
      vi.fn().mockResolvedValue({ ok: true, status: 200 }),
    );

    expect(result).toEqual({ ok: true });
    expect(onPickSuccess).toHaveBeenCalledOnce();
    expect(showToast).toHaveBeenCalledWith('Set as playing · A1');
  });

  it('does NOT call onPickSuccess when the POST returns a non-ok status', async () => {
    const { result, showToast, onPickSuccess } = await runWithFetch(
      vi.fn().mockResolvedValue(
        new Response('{"ok":false,"reason":"unknown-track"}', { status: 404 }),
      ),
    );

    expect(result).toEqual({ ok: false, reason: 'unknown-track' });
    expect(onPickSuccess).not.toHaveBeenCalled();
    expect(showToast).toHaveBeenCalledWith("Not set: that track isn't on this record", true);
  });

  it('does NOT call onPickSuccess when fetch rejects (network error)', async () => {
    const { result, showToast, onPickSuccess } = await runWithFetch(
      vi.fn().mockRejectedValue(new TypeError('failed')),
    );

    expect(result).toEqual({ ok: false, reason: 'network' });
    expect(onPickSuccess).not.toHaveBeenCalled();
    expect(showToast).toHaveBeenCalledWith("Not set: couldn't reach the kiosk", true);
  });

  it('works without onPickSuccess (undefined)', async () => {
    const { result, showToast } = await runWithFetch(
      vi.fn().mockResolvedValue({ ok: true, status: 200 }),
      { includeOnPickSuccess: false },
    );

    expect(result).toEqual({ ok: true });
    expect(showToast).toHaveBeenCalledWith('Set as playing · A1');
  });
});
