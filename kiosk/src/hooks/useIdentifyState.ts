/**
 * How sure the screen is of what it shows (`IdentifyState`), and the row the
 * user has just tapped.
 *
 * The state is the feed's: who named the song, a pick, a guess, or that the
 * screen may be out of date. Only two things are this browser's own:
 *  - a tapped row lights at once, until the feed answers with the pick;
 *  - a record nothing has been recognized on is `identifying` for
 *    `MOTION.identifyingTimeoutMs`, then `needs-id`.
 */
import { useCallback, useEffect, useRef, useState } from 'react';
import { MOTION } from '@/lib/motion';
import { useStore } from '@/store/useStore';
import type { IdentifyState, MatchMethod, NowPlaying } from '@/types';

const STATE_OF_METHOD: Partial<Record<MatchMethod, IdentifyState>> = {
  shazam: 'confirmed-shazam',
  'sonos-didl': 'confirmed-shazam',
  'sonos-polled': 'confirmed-shazam',
  fingerprint: 'confirmed-local',
  'user-identified': 'picked',
  'user-selected': 'picked',
};

function stateOfMethod(payload: NowPlaying): IdentifyState | undefined {
  return payload.match_method ? STATE_OF_METHOD[payload.match_method] : undefined;
}

/** Nothing recognized: soft for a while, then loud. */
function unrecognized(identifyingStartedAtMs: number | null, nowMs: number): IdentifyState {
  const trying =
    identifyingStartedAtMs !== null &&
    nowMs - identifyingStartedAtMs < MOTION.identifyingTimeoutMs;
  return trying ? 'identifying' : 'needs-id';
}

/** Pure derivation. With no payload yet (connecting, or a reconnect) a
 *  running timer keeps the soft state. */
export function deriveIdentifyState(
  payload: NowPlaying | null,
  nowMs: number,
  identifyingStartedAtMs: number | null,
): IdentifyState {
  if (!payload) return unrecognized(identifyingStartedAtMs, nowMs);
  const named = stateOfMethod(payload);
  // The server says whether a guess is worth asking about.
  if (!named && payload.guess?.confirmable) return 'awaiting-confirm';
  if (payload.out_of_date) return 'out-of-date';
  if (payload.pick) return 'picked';
  return named ?? unrecognized(identifyingStartedAtMs, nowMs);
}

/** A row tapped here, and the pick the feed had then. */
export interface Tap {
  releaseId: number;
  position: string;
  pickBefore: number | null;
}

/** True once the feed shows a pick made since the tap: this one, or a later
 *  one made anywhere. */
export function tapAnswered(payload: NowPlaying | null, tap: Tap): boolean {
  return payload?.pick != null && payload.pick.id !== tap.pickBefore;
}

/** The position whose row is lit. */
export function currentPosition(payload: NowPlaying | null, tap: Tap | null): string | null {
  const waiting =
    tap !== null && payload?.release_id === tap.releaseId && !tapAnswered(payload, tap);
  return waiting ? tap.position : payload?.track_position ?? null;
}

export interface UseIdentifyState {
  identifyState: IdentifyState;
  /** The tapped row the feed hasn't answered yet, or null. */
  tapped: Tap | null;
  tap: (releaseId: number, position: string) => void;
  /** The tap was refused. */
  clearTap: () => void;
}

/**
 * Compute a stable album-session key for an unrecognized vinyl source.
 *
 * Returns `null` when not in an unrecognized vinyl session (non-vinyl source,
 * null payload, or recognition already arrived). The key only changes when
 * the *album* changes (release_id differs), not on every heartbeat — so
 * `prevSessionKeyRef` comparison only re-arms the identifying timer when a
 * genuinely new album session begins.
 *
 * `release_id` is the best available album discriminator:
 *  - Present from the first backend heartbeat once an album is locked
 *    (even before track recognition).
 *  - Stable across all heartbeats for the same album.
 *  - Changes when the user lifts the needle and drops a different record.
 *
 * When `release_id` is absent (album not yet locked — very early in the
 * first heartbeat for a completely new record), we use the special sentinel
 * `'no-release'`. If the album then locks (release_id becomes available)
 * while still unrecognized, the key changes and the timer re-arms — this is
 * correct because it signals a meaningfully new album context.
 */
function vinylUnrecognizedSessionKey(payload: NowPlaying | null): string | null {
  if (!payload || payload.source !== 'vinyl') return null;
  if (stateOfMethod(payload) || payload.guess) return null;
  return `${payload.release_id ?? 'no-release'}`;
}

export function useIdentifyState(payload: NowPlaying | null): UseIdentifyState {
  const [tapped, setTapped] = useState<Tap | null>(null);
  // Drives a render when the identifying timer runs out.
  const [, setTick] = useState(0);

  // `identifying` timer — useState (not a ref) so the component re-renders
  // when the timer is first set (pill flips from nothing to `identifying`).
  const [identifyingStartedAtMs, setIdentifyingStartedAtMs] = useState<number | null>(null);

  // Track the last seen vinyl session key to detect new record drops.
  const prevSessionKeyRef = useRef<string | null>(null);

  // Manage the `identifying` timer:
  //  1. When a new unrecognized vinyl album session begins (session key
  //     changes), arm the timer.
  //  2. When the timer elapses, fire a tick so derivation re-runs and
  //     falls through from `identifying` to `needs-id`.
  //  3. When recognition arrives (match or guess), `vinylUnrecognizedSessionKey`
  //     returns null → timer clears, no need to wait out the 45s.
  //  4. When source changes to non-vinyl, clear.
  //  5. When payload is null (WS gap / cold start before first heartbeat),
  //     DO NOT clear the timer — the timeout will expire naturally if
  //     the cascade never delivers a result. This lets `deriveIdentifyState`
  //     return `identifying` during the null-payload gap rather than
  //     flashing `needs-id` for one render.
  //
  // Key invariant: `vinylUnrecognizedSessionKey` is stable across heartbeats
  // for the same album (keyed on release_id, not ts), so re-running this
  // effect on every heartbeat is harmless — the session key won't change
  // until the album changes or recognition arrives.
  useEffect(() => {
    // Payload is null: WS not yet connected or briefly reconnecting.
    // Keep any existing timer running; don't clear prevSessionKeyRef.
    // `deriveIdentifyState` already handles the null-payload + active-timer
    // case via `inIdentifyingWindow`.
    if (payload === null) return;

    const sessionKey = vinylUnrecognizedSessionKey(payload);

    if (sessionKey === null) {
      // Not an unrecognized vinyl session (non-vinyl source or
      // recognition arrived) — clear the timer.
      prevSessionKeyRef.current = null;
      setIdentifyingStartedAtMs(null);
      return;
    }

    // New unrecognized vinyl album session (first time, or album changed).
    if (sessionKey !== prevSessionKeyRef.current) {
      prevSessionKeyRef.current = sessionKey;
      setIdentifyingStartedAtMs(Date.now());
    }
    // (Same session key → same album, still unrecognized. Don't touch the
    // timer; let it count down to `needs-id` naturally.)
  // Why: watching individual payload fields to avoid re-arming the timer on
  // every heartbeat. `payload` object identity changes every WS message, but
  // only the fields below affect session-key computation or recognition state.
  // The `null → object` transition is covered by `payload?.source` changing
  // from `undefined` to `'vinyl'`; adding `payload` itself would re-run the
  // effect on every heartbeat (impl-review-1 Should-fix).
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [payload?.release_id, payload?.source, payload?.match_method, payload?.guess]);

  // Schedule a one-shot tick when the 45s identifying window is about to
  // expire so derivation re-runs (flips from `identifying` to `needs-id`)
  // without waiting for the next WS payload.
  useEffect(() => {
    if (identifyingStartedAtMs === null) return;
    const remaining = MOTION.identifyingTimeoutMs - (Date.now() - identifyingStartedAtMs);
    if (remaining <= 0) return; // Already past timeout; nothing to schedule.
    const t = setTimeout(() => setTick((n) => n + 1), remaining);
    return () => clearTimeout(t);
  }, [identifyingStartedAtMs]);

  const tap = useCallback((releaseId: number, position: string) => {
    setTapped({
      releaseId,
      position,
      pickBefore: useStore.getState().payload?.pick?.id ?? null,
    });
  }, []);
  const clearTap = useCallback(() => setTapped(null), []);

  // Let go of a tap once it is answered, or if the answer never comes.
  const answered = tapped !== null && tapAnswered(payload, tapped);
  useEffect(() => {
    if (tapped === null) return;
    const t = setTimeout(clearTap, answered ? 0 : MOTION.tapUnansweredMs);
    return () => clearTimeout(t);
  }, [tapped, answered, clearTap]);

  return {
    identifyState: deriveIdentifyState(payload, Date.now(), identifyingStartedAtMs),
    tapped: answered ? null : tapped,
    tap,
    clearTap,
  };
}
