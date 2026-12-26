/**
 * What the user says is playing, and taking it back. Every correction made
 * on this screen goes through here.
 */
import { MOTION } from '@/lib/motion';

export type CorrectResult = { ok: true } | { ok: false; reason: string };

function failure(err: unknown): string {
  return err instanceof DOMException && err.name === 'AbortError' ? 'timeout' : 'network';
}

async function reasonOf(resp: Response): Promise<string> {
  try {
    return ((await resp.json()) as { reason?: string }).reason ?? 'unknown';
  } catch {
    return 'unknown';
  }
}

async function post(path: string, body: object): Promise<CorrectResult> {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), MOTION.correctTimeoutMs);
  try {
    const resp = await fetch(path, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
      signal: controller.signal,
    });
    return resp.ok ? { ok: true } : { ok: false, reason: await reasonOf(resp) };
  } catch (err) {
    return { ok: false, reason: failure(err) };
  } finally {
    clearTimeout(timer);
  }
}

/** This track is playing; without a position, this record. */
export const sayPlaying = (releaseId: number, position?: string): Promise<CorrectResult> =>
  post('/api/playing', { release_id: releaseId, track_position: position });

/** Take back this correction; without an id, the latest of this song. */
export const undo = (correctionId?: number): Promise<CorrectResult> =>
  post('/api/undo', { correction_id: correctionId });

/** Forget every fingerprint learned for the track. */
export const forget = (releaseId: number, position: string): Promise<CorrectResult> =>
  post('/api/forget', { release_id: releaseId, track_position: position });
