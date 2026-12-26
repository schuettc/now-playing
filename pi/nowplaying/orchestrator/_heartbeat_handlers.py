"""HeartbeatHandlersMixin — heartbeat recognition cascade.

Contains: on_heartbeat, _handle_non_shazam_heartbeat, _publish_shazam_match,
_anchor_match,
_lookup_fingerprint_hit, _try_fingerprint_fallback,
_try_confirmation_fingerprint, _try_blind_fingerprint, _set_fingerprint_anchor,
_schedule_coverage_promotion, _classify_heartbeat_source,
_retract_pending_idle_for_music, _run_recognizer.
"""
from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import TYPE_CHECKING

import recognize_proto

# nowplaying.orchestrator._class is imported lazily (at call time) rather than
# at module level to avoid a circular import (_class imports this module).
# Tests patch `nowplaying.orchestrator._class.history` and
# `nowplaying.orchestrator._class._build_fingerprint_payload`; using
# `_oc.history` / `_oc._build_fingerprint_payload` at call time picks up
# those patches correctly.
import nowplaying.orchestrator._class as _oc  # noqa: E402 — deferred circular-safe

from nowplaying.discovery import fingerprint as discovery_fingerprint
from nowplaying.vinyl import fingerprint, promotion
from nowplaying.vinyl.levels import CLIP_LENGTH_S
from nowplaying.vinyl.runtime import to_now_playing_vinyl
from nowplaying.orchestrator.fingerprint import (
    _build_blind_fingerprint_payload,
)
from nowplaying.orchestrator._prediction_advance import (
    SAME_START_TOLERANCE_S,
    _parse_iso,
    follow_match_on_timeline,
    iso_z,
    seek_missing_lengths,
)
from nowplaying.orchestrator._publish_enrichment import _apply_clean_display_title
from nowplaying.orchestrator.io_helpers import _read_bytes
from nowplaying.orchestrator.hold import _fingerprint_anchor_ttl_expired
from nowplaying.orchestrator.pick import time_is_up
from nowplaying.orchestrator.streaming_idle import (
    MIN_FINGERPRINT_HITS_ANCHORED,
    MIN_FINGERPRINT_HITS_BLIND,
    STRONG_FINGERPRINT_ANCHOR_MULTIPLIER,
    _is_music_level,
)

if TYPE_CHECKING:
    pass

log = logging.getLogger("nowplaying.main")


# A clip older than this is not the heartbeat being handled; its name is
# not trusted as the time the audio was taken.
_CLIP_TIME_MAX_AGE_S = 120.0


def _clip_time(clip_path: Path | None) -> datetime:
    """When the clip was taken: the unix time the capture daemon puts at
    the front of its name (``<unix_ts>_heartbeat.wav``), or now when there
    is no clip, the name has no such time, or it is not a recent one."""
    now = datetime.now(timezone.utc)
    if clip_path is None:
        return now
    try:
        taken = datetime.fromtimestamp(
            int(clip_path.name.split("_", 1)[0]), timezone.utc,
        )
    except (ValueError, OverflowError, OSError):
        return now
    if not 0 <= (now - taken).total_seconds() <= _CLIP_TIME_MAX_AGE_S:
        return now
    return taken


def _clip_began(clip_path: Path | None) -> datetime:
    """When the clip's first second was recorded. Its name is written at the
    end of it."""
    return _clip_time(clip_path) - timedelta(seconds=CLIP_LENGTH_S)


def _best_other_track_hits(hits) -> int:
    """Score of the strongest hit on a different track than ``hits[0]``,
    0 when there is none. Several refs of one track overlap the same clip,
    so they are not rivals of each other."""
    top = hits[0]
    top_track = (top.release_id, top.mbid, top.track_position)
    return max(
        (
            h.hits for h in hits[1:]
            if (h.release_id, h.mbid, h.track_position) != top_track
        ),
        default=0,
    )


def _seed_track_duration(lv: dict, track_position: str) -> float | None:
    """Duration (seconds) of the confirmed track, for the MBID seed drive.
    Prefer the tracklist entry matching ``track_position``; fall back to a
    payload-level duration. Returns None when neither is known."""
    for tr in lv.get("tracklist") or []:
        pos = tr.get("position") or tr.get("track_position")
        if pos == track_position:
            d = tr.get("duration_seconds")
            return float(d) if d else None
    d = lv.get("duration_seconds")
    return float(d) if d else None


def _cascade_match_dispatch(
    wav_bytes: bytes,
    locked_rid: int | None,
    locked_mbid: str | None,
) -> list[fingerprint.Hit]:
    """Route a fingerprint match to the right store(s) based on lock shape.

    - Discogs lock (``locked_rid`` set) → scoped scan of ``fingerprint.db``.
    - MBID lock (``locked_mbid`` set, no rid) → scoped scan of
      ``discovered.sqlite``.
    - Both ``None`` (blind) → unioned scan over BOTH stores; results
      sorted by ``Hit.hits`` descending so the strongest hit across either
      store wins the runner-up margin gate.

    Runs in a thread (called via ``asyncio.to_thread``). Both DB modules
    swallow missing-file cases by returning ``[]``.
    """
    if locked_rid is not None:
        return fingerprint.match(wav_bytes, int(locked_rid))
    if locked_mbid is not None:
        return discovery_fingerprint.match(wav_bytes, locked_mbid)
    discogs_hits = fingerprint.match(wav_bytes, None)
    discovered_hits = discovery_fingerprint.match(wav_bytes, None)
    if not discovered_hits:
        return discogs_hits
    if not discogs_hits:
        return discovered_hits
    merged = [*discogs_hits, *discovered_hits]
    merged.sort(key=lambda h: h.hits, reverse=True)
    return merged


class HeartbeatHandlersMixin:
    """Heartbeat recognition cascade (Shazam → fingerprint → unmatched).

    All state is accessed via ``self.state``, ``self.bcast``,
    ``self.fingerprint_enabled``, and ``self.llm`` —
    owned by ``Orchestrator.__init__``.
    No ``__init__`` defined here.
    """

    async def on_heartbeat(self, clip_path: Path, level_db: float) -> None:
        state = self.state
        # Primary gate: only vinyl runs the cascade (Shazam, fingerprint,
        # NEEDS_ID, predictions). For every other source no rate-limit
        # budget is spent and no streak, prediction or idle state moves.
        # The publish-time guards in _publish_shazam_match /
        # _publish_needs_id / _try_fingerprint_fallback are
        # defence-in-depth.
        audio_source_label = self._classify_heartbeat_source(state.sonos_source)
        if audio_source_label is None:
            return
        # Record the heartbeat level for the dead-air suppression gate.
        # Bounded by the deque's maxlen so no manual trim is needed.
        # See docs/features/llm-track-guess-suppress-on-dead-air/.
        state.recent_heartbeat_levels.append(level_db)
        # Music-level heartbeat means audio is back — retract any pending idle
        # before recognize starts so a slow Shazam call can't lose the race.
        if _is_music_level(level_db):
            self._retract_pending_idle_for_music(level_db)
        result = await self._run_recognizer(clip_path, audio_source_label)
        if result is None:
            return
        method = result.get("match_method")
        rid = result.get("release_id")
        log.info(
            "recognize: method=%s release_id=%s artist=%s title=%s",
            method, rid, result.get("artist"), result.get("title"),
        )
        if method != "shazam":
            await self._handle_non_shazam_heartbeat(
                method, clip_path, audio_source_label, level_db,
            )
            return
        # Record every Shazam result (even if gated/rejected) as LLM context
        # for ambiguous track-change decisions. Stored before gate checks so
        # the LLM can factor in low-confidence Shazam evidence.
        self._record_shazam_for_llm(state, result)
        # LLM-assisted reverse-lookup disambiguation — when the catalog
        # surfaced alternates within ~20 points of the winner, consult
        # the LLM with recent-history context to detect record flips
        # before relevance/publish. See
        # docs/features/llm-assisted-reverse-lookup/.
        await self._maybe_llm_disambiguate_reverse_lookup(result, state)
        if await self._llm_rejects_shazam_match(result, state):
            return
        await self._publish_shazam_match(
            result, audio_source_label, clip_path, level_db,
        )

    async def _handle_non_shazam_heartbeat(
        self, method, clip_path, audio_source_label: str, level_db: float,
    ) -> None:
        """Route a non-Shazam recognize outcome. F3 fingerprint-cascade
        fallback fires on a TRUE miss (method is None or "unmatched") with
        an album lock; everything else falls through to the unmatched path.

        Note: recognize_proto.recognize() returns match_method="unmatched"
        (the string) on a Shazam miss, never None. None is preserved for
        legacy callers. Both must gate the fingerprint fallback.
        """
        if method in (None, "unmatched"):
            if await self._try_fingerprint_fallback(clip_path, audio_source_label, level_db):
                return
        await self._handle_unmatched_heartbeat(audio_source_label, level_db)

    async def _publish_shazam_match(
        self, result: dict, audio_source_label: str,
        clip_path, level_db: float,
    ) -> None:
        """Commit a confirmed Shazam recognition: ask the pick, transition
        state, and publish + record. Gated by the Shazam-only
        cross-heartbeat agreement check for results that don't resolve to
        a Discogs release.

        A Shazam hit does not promote a ref itself. Promotion happens in
        ``_schedule_coverage_promotion``, driven by a pick, a fingerprint
        anchor, or (for the discovered MBID store) a recent Shazam
        confirmation.
        """
        state = self.state
        rid = result.get("release_id")
        # Shazam matches that don't resolve to a release in the local Discogs
        # catalog gate on cross-heartbeat agreement before publishing. Gate
        # check runs BEFORE the streak/prediction resets so that a gated
        # hallucination (silence noise) doesn't prevent the system from
        # accumulating MAX_UNMATCHED_STREAK / NEEDS_ID_STREAK.
        if rid is None and not self._shazam_only_gate_passes(level_db, clip_path, result):
            if state.side_timeline is not None:
                # A dropped match is no evidence about the side being
                # followed: let the current track run out as on a miss.
                await self._check_state_decay(audio_source_label, level_db)
            return
        # Cascade-derived state must never overwrite Sonos-authoritative
        # metadata for streaming/AirPlay sources. Guard fires before any state
        # mutation so last_vinyl and streak state are preserved as-is.
        if state.sonos_source in ("airplay", "streaming"):
            log.info(
                "cascade publish suppressed: sonos_source=%s (shazam)",
                state.sonos_source,
            )
            return
        heard = (rid, result.get("track_position"), result.get("title"))
        if await self._pick_keeps_screen(
            audio_source_label, *heard, _clip_began(clip_path),
        ):
            return
        self._forget_song_start_if_another(*heard)
        # Only reset streak / prediction state once we're committed to
        # publishing — i.e. after the gates above have passed.
        # Any confirmed match resets the unmatched streak.
        state.unmatched_streak = 0
        # Shazam confirmed a track — any active prediction is silently
        # superseded by the real recognition. (Caller continues to
        # overwrite state.last_vinyl below.)
        state.predicted_position = None
        # And any stale track-guess from a prior miss is no longer valid.
        state.pending_guess = None
        payload = to_now_playing_vinyl(result)
        payload["source"] = audio_source_label
        self._as_picked_records_track(payload, result.get("title"))
        state.last_vinyl = payload
        state.last_vinyl_confidence_set_at = asyncio.get_running_loop().time()
        pos = payload.get("track_position")
        if pos:
            state.tracks_seen_since_audible_edge.add(pos)
        # Wall-clock stamp for learning from the clips before a later pick;
        # stamped only here so it represents the *last Shazam-confirmed*
        # boundary, never a predicted-advance or fingerprint refresh.
        state.last_shazam_match_unix_ts = int(time.time())
        state.last_shazam_match_offset_s = result.get("track_position_s")
        state.last_shazam_match_position = pos
        # Why: clearing the first-miss boundary here resets the gap so the
        # NEXT track's first miss restamps.
        state.last_unmatched_after_match_unix_ts = None
        if state.idle_task is not None and not state.idle_task.done():
            state.idle_task.cancel()
            state.idle_task = None
        if rid is not None:
            state.pending_shazam_only.clear()
        # Shazam's offset says when this track started.
        await self.bcast.publish(self._anchor_match(
            payload, result.get("track_position_s"), clip_path,
        ))
        await _oc.history.record_play(payload)

    def _anchor_match(
        self, payload: dict, offset_s: float | None = None,
        clip_path: Path | None = None,
    ) -> dict:
        """Settle a match's track start for publishing and make the side
        timeline follow the match. ``state.last_vinyl`` is already this
        payload.

        ``offset_s`` is how far into the song the match placed the clip
        (Shazam's offset, or a fingerprint ref's position): the track then
        started that long before the clip was taken, and that is the start
        the match supplies. With no offset the match supplies none: a start
        the payload inherited (a fingerprint payload copies the lock) is
        dropped, a new track gets the
        match method's lead, and a match on the track the timeline already
        holds is shown with the timeline's start.
        """
        state = self.state
        state.last_recognized = (
            payload.get("release_id") or payload.get("release_mbid"),
            datetime.now(timezone.utc),
        )
        if offset_s is None:
            payload.pop("track_started_at", None)
        else:
            start = iso_z(_clip_time(clip_path) - timedelta(seconds=offset_s))
            if self._is_the_published_start(payload, start):
                # The same track, placed within a second or two of where it
                # already is: keep the start so it does not jitter.
                start = state.track_started_at
            payload["track_started_at"] = start
            # Also for a re-match of the track on screen, whose published
            # identity has not changed.
            state.track_started_at = start
        published = self._anchor_and_publish(payload)
        keep = follow_match_on_timeline(
            state, started_at=published.get("track_started_at"),
            supplied_start=offset_s is not None,
        )
        if keep is not None:
            published["track_started_at"] = keep
            state.track_started_at = keep
        seek_missing_lengths(state, self.bcast)
        return published

    def _is_the_published_start(self, payload: dict, start: str) -> bool:
        """True when ``payload`` is the track last published and ``start``
        is within ``SAME_START_TOLERANCE_S`` of the start it was given."""
        state = self.state
        _apply_clean_display_title(payload)
        identity = (
            payload.get("artist"), payload.get("title"),
            payload.get("track_position"),
        )
        if identity != state.last_published_identity:
            return False
        shown, new = _parse_iso(state.track_started_at), _parse_iso(start)
        return (
            shown is not None and new is not None
            and abs((new - shown).total_seconds()) <= SAME_START_TOLERANCE_S
        )

    async def _lookup_fingerprint_hit(
        self, clip_path, locked_rid: int | None,
        locked_mbid: str | None = None,
    ) -> tuple[list[fingerprint.Hit], bytes | None]:
        """Read clip bytes and run the fingerprint match.

        ``locked_rid``:
        - ``int`` — confirmation scan against a single release (F3 path).
        - ``None`` — blind scan across all refs (F4 blind-discovery path).
          ``fingerprint.match`` dispatches to ``_fetch_ref_hash_rows_blind``
          in this case; passing ``None`` is safe and correct.

        Returns ``(hits, wav_bytes)`` where ``hits`` is the full sorted list
        of :class:`~nowplaying.vinyl.fingerprint.Hit` objects (may be empty)
        and ``wav_bytes`` is the raw WAV data (``None`` only if the file read
        itself failed).

        The caller (``_try_fingerprint_fallback``) applies the two-layer
        confidence gate (``MIN_FINGERPRINT_HITS_ANCHORED`` / ``MIN_FINGERPRINT_HITS_BLIND`` threshold + top-2 margin)
        rather than accepting the raw top hit verbatim.  Returning the full
        list lets the caller inspect the runner-up without a second DB query.

        Failure semantics (always returns a 2-tuple):
        - file read error  → ``([], None)``
        - match engine error → ``([], wav_bytes)``
        - empty result set → ``([], wav_bytes)``
        """
        try:
            wav_bytes = await asyncio.to_thread(_read_bytes, clip_path)
        except Exception as e:  # noqa: BLE001
            log.warning("fingerprint: read clip failed: %r", e)
            return [], None
        try:
            hits = await asyncio.to_thread(
                _cascade_match_dispatch, wav_bytes, locked_rid, locked_mbid,
            )
        except Exception as e:  # noqa: BLE001
            log.warning("fingerprint: match raised %r", e)
            return [], wav_bytes
        if not hits:
            if locked_rid is not None:
                log.info("fingerprint: no match for release=%s", locked_rid)
            elif locked_mbid is not None:
                log.info("fingerprint: no match for mbid=%s", locked_mbid)
            else:
                log.info("fingerprint: blind scan — no match across all refs")
            return [], wav_bytes
        return hits, wav_bytes

    def _was_corrected_since(self, times: int) -> bool:
        """True when the user corrected or undid something while a scan ran.
        What it found answers for the state before, so the caller drops it,
        as a hit or as a miss."""
        if self.state.times_corrected == times:
            return False
        log.info("fingerprint: dropped, a correction or an undo came meanwhile")
        return True

    async def _try_fingerprint_fallback(
        self, clip_path, audio_source_label: str, level_db: float = 0.0,
    ) -> bool:
        """F3/F4 fingerprint-cascade fallback. Called from the Shazam-miss
        branch before _handle_unmatched_heartbeat.

        Returns True iff a fingerprint hit was found and published, or the
        scan was dropped because the user corrected something meanwhile —
        in that case the caller should skip the unmatched path.

        Two mutually exclusive paths:

        F3 — Confirmation path (``last_vinyl`` set AND has ``release_id``
        or ``release_mbid``):
            Scoped scan against the locked release only. On confidence-gated
            hit: build payload from locked album metadata. On miss or hit:
            run coverage-driven promotion side effects
            (``_schedule_coverage_promotion``). On miss: also run
            track-guess side effects.

        F4 — Blind path (``last_vinyl`` is None OR has neither id):
            Blind scan across ALL refs in both ``fp_refs`` stores. Applies
            the same two confidence gates as F3. On hit: build payload from
            the catalog via ``_build_blind_fingerprint_payload``.
            Does NOT call ``_schedule_coverage_promotion`` (requires a
            locked anchor) or ``_compute_track_guess`` (requires a locked
            tracklist). If the catalog lookup returns None, falls through as
            a miss.

        Gate: ``fingerprint_enabled`` must be True for either path.

        ``level_db`` is forwarded to ``_try_confirmation_fingerprint`` for the
        silence-floor gate inside ``_schedule_coverage_promotion``.
        """
        if not self.fingerprint_enabled:
            return False
        state = self.state

        # ── Route: confirmation vs. blind ───────────────────────────────
        last_vinyl = state.last_vinyl or {}
        locked_rid = last_vinyl.get("release_id")
        locked_mbid = last_vinyl.get("release_mbid")
        is_blind = (
            state.last_vinyl is None
            or (locked_rid is None and not locked_mbid)
        )

        if is_blind:
            return await self._try_blind_fingerprint(clip_path, audio_source_label)
        return await self._try_confirmation_fingerprint(
            clip_path, audio_source_label, locked_rid, level_db,
            locked_mbid=locked_mbid if locked_rid is None else None,
        )

    async def _confirmation_reject_with_side_effects(
        self, state, wav_bytes, level_db: float,
    ) -> bool:
        """Shared rejection path for no-hit / below-threshold / margin failures
        in the F3 confirmation scan.

        Even on rejection, we still want to offer the clip to the
        coverage-driven promotion helper (if a picked track holds)
        and stash a heuristic track-guess for the next publish to attach. The
        next publish (NEEDS_ID, predicted advance, or predicted re-publish —
        all route through _anchor_and_publish) attaches it to the payload. The
        UI (Feature D) uses it to surface a confirmation prompt.
        """
        if wav_bytes is not None:
            await self._schedule_coverage_promotion(wav_bytes, level_db)
        guess_obj = await self._compute_track_guess(state)
        if guess_obj is not None:
            state.pending_guess = guess_obj
        return False

    async def _confirmation_position_change_publish(
        self, state, audio_source_label: str, top,
        clip_path: Path | None = None,
    ) -> bool:
        """Handle a confirmed F3 hit where the new position differs from the
        anchor position — the user physically moved the needle.

        Clears the stale anchor, builds a fresh catalog payload, and publishes.
        Returns True on successful publish, False when the release is absent
        from the local catalog (treat as miss). Must only be called when an
        anchor mismatch has already been detected by the caller.
        """
        # Cascade-derived state must never overwrite Sonos-authoritative
        # metadata for streaming/AirPlay sources.
        if state.sonos_source in ("airplay", "streaming"):
            log.info(
                "cascade publish suppressed: sonos_source=%s (fingerprint position change)",
                state.sonos_source,
            )
            return True
        if await self._pick_keeps_screen(
            audio_source_label, top.release_id, top.track_position, None,
            _clip_began(clip_path),
        ):
            return True
        # Clear the stale anchor so predicted-advance can't use it.
        state.fingerprint_anchor = None
        # Build a complete payload from the catalog (not from the stale
        # last_vinyl) so title, artist, art, and tracklist all reflect the
        # new track.  If the release isn't in the local catalog, treat as a
        # miss rather than publishing an inconsistent payload.
        payload = _build_blind_fingerprint_payload(top, audio_source_label)
        if payload is None:
            log.info(
                "fingerprint: position change to release=%s mbid=%s pos=%s but release not in catalog — falling through",
                top.release_id, top.mbid, top.track_position,
            )
            return False
        self._forget_song_start_if_another(
            top.release_id, top.track_position, payload.get("title"),
        )
        state.unmatched_streak = 0
        state.predicted_position = None
        state.pending_guess = None
        state.last_vinyl = payload
        state.last_vinyl_confidence_set_at = asyncio.get_running_loop().time()
        if state.idle_task is not None and not state.idle_task.done():
            state.idle_task.cancel()
            state.idle_task = None
        # Re-anchor on the new position if the hit is strong enough.
        self._set_fingerprint_anchor(state, top, payload)
        await self.bcast.publish(self._anchor_match(payload, top.track_position_s))
        try:
            await _oc.history.record_play(payload)
        except Exception as e:  # noqa: BLE001
            log.warning("history.record_play (fp position change) failed: %r", e)
        return True

    async def _confirmation_hit_publish(
        self, state, audio_source_label: str, top, wav_bytes, level_db: float,
        clip_path: Path | None = None,
    ) -> bool:
        """Commit a confidence-gated F3 confirmation hit: update state, refresh
        anchor, run coverage promotion, and publish.

        Called after both confidence gates pass and no anchor mismatch is
        detected. Returns True always (caller uses the return value to skip the
        unmatched path).
        """
        # ── Cascade-derived state must never overwrite Sonos-authoritative ─
        # metadata for streaming/AirPlay sources.
        if state.sonos_source in ("airplay", "streaming"):
            log.info(
                "cascade publish suppressed: sonos_source=%s (fingerprint)",
                state.sonos_source,
            )
            return True
        if await self._pick_keeps_screen(
            audio_source_label, top.release_id, top.track_position, None,
            _clip_began(clip_path),
        ):
            # The clip is the picked track's, whatever it sounded like.
            if wav_bytes is not None:
                await self._schedule_coverage_promotion(wav_bytes, level_db)
            return True
        payload = _oc._build_fingerprint_payload(
            state.last_vinyl, top, audio_source_label,
        )
        self._forget_song_start_if_another(
            payload.get("release_id"), top.track_position, payload.get("title"),
        )
        state.unmatched_streak = 0
        state.predicted_position = None
        state.pending_guess = None
        state.last_vinyl = payload
        state.last_vinyl_confidence_set_at = asyncio.get_running_loop().time()
        if state.idle_task is not None and not state.idle_task.done():
            state.idle_task.cancel()
            state.idle_task = None
        # ── Refresh the anchor on every strong confirmation hit ─────────────
        # This keeps the anchor TTL current even when the position hasn't
        # changed, preventing predicted-advance from firing during coverage
        # gaps later in the track.
        self._set_fingerprint_anchor(state, top, payload)
        await self.bcast.publish(self._anchor_match(payload, top.track_position_s))
        try:
            await _oc.history.record_play(payload)
        except Exception as e:  # noqa: BLE001
            log.warning("history.record_play (fingerprint) failed: %r", e)
        # ── Coverage-driven promotion on HIT ────────────────────────────
        # Even when fingerprint hits, run the spatial coverage check — the
        # existing ref that matched may be far from the current
        # track_position_s, and adjacent positions still need coverage:
        # promotion is coverage-driven, not outcome-driven. After the
        # publish, because it reads the database: a pick made meanwhile must
        # not be covered by the match.
        if wav_bytes is not None:
            await self._schedule_coverage_promotion(wav_bytes, level_db)
        return True

    async def _try_confirmation_fingerprint(
        self, clip_path, audio_source_label: str, locked_rid: int | None,
        level_db: float = 0.0,
        *,
        locked_mbid: str | None = None,
    ) -> bool:
        """F3 confirmation fingerprint scan — album lock is present.

        Scans only refs for ``locked_rid``. On miss OR hit: runs
        coverage-driven promotion (``_schedule_coverage_promotion``) so
        that every heartbeat where a pick holds fills coverage gaps,
        not just misses. On miss: also runs track-guess side effects.

        ``level_db`` is passed to ``_schedule_coverage_promotion`` for the
        silence-floor gate (no garbage refs from between-track gaps).
        """
        state = self.state
        corrected = state.times_corrected
        hits, wav_bytes = await self._lookup_fingerprint_hit(
            clip_path, locked_rid, locked_mbid=locked_mbid,
        )
        if self._was_corrected_since(corrected):
            return True
        # Record the top fingerprint hit (even sub-threshold) for LLM context.
        # The LLM uses recent_fp_hits to judge ambiguous track-change decisions.
        self._record_fp_hit_for_llm(state, hits)

        if not hits:
            return await self._confirmation_reject_with_side_effects(state, wav_bytes, level_db)

        top = hits[0]
        # ── Confidence gate 1: minimum-hits threshold ───────────────────
        if top.hits < MIN_FINGERPRINT_HITS_ANCHORED:
            log.info(
                "fingerprint: below threshold (hits=%d, min=%d) — treating as no match",
                top.hits, MIN_FINGERPRINT_HITS_ANCHORED,
            )
            return await self._confirmation_reject_with_side_effects(state, wav_bytes, level_db)
        # ── Confidence gate 2: top-2 margin requirement ─────────────────
        runner_up = _best_other_track_hits(hits)
        if top.hits < 2 * runner_up:
            log.info(
                "fingerprint: insufficient margin (top=%d runner_up=%d) — treating as no match",
                top.hits, runner_up,
            )
            return await self._confirmation_reject_with_side_effects(state, wav_bytes, level_db)
        log.info(
            "fingerprint: matched release=%s pos=%s hits=%d",
            top.release_id, top.track_position, top.hits,
        )
        # ── Position-change guard: detect needle-move to a different track ─
        # When an anchor is active, compare the new hit's position against the
        # anchor's position.  If they differ, the user has physically moved the
        # needle to a new track and the anchor must be released; we build a
        # FRESH payload from the catalog rather than overlaying on stale
        # last_vinyl (which would produce a "Frankenstein" payload with the old
        # title and the new track_position).
        #
        # When no anchor is set, fall through to the normal overlay path.
        # _build_fingerprint_payload looks up the new title from the locked
        # tracklist, so it is consistent even without an anchor.  For cases
        # where last_vinyl was built by the blind path (tracklist uses the
        # "position" key instead of "track_position"), _build_fingerprint_payload
        # also checks "position" so the title lookup is correct.
        #
        # Reviewer finding: also check last_vinyl.track_position to catch
        # the no-anchor case where prior hits were below the strong threshold.
        # We do this by preferring anchor_pos when set, then falling back to
        # last_vinyl.track_position — but only if last_vinyl was NOT built by the
        # overlay path itself (i.e., last_vinyl was set by the blind path, making
        # its tracklist use "position" keys, which is detectable by the key name).
        # To avoid complicating this logic, we use a conservative approach:
        # only trigger the guard on an anchor mismatch; the overlay path
        # correctly handles intra-album position advances.
        anchor = state.fingerprint_anchor
        anchor_pos = anchor.get("track_position") if isinstance(anchor, dict) else None
        if anchor_pos is not None and top.track_position != anchor_pos:
            log.info(
                "fingerprint: position changed %s → %s — releasing anchor, building fresh payload",
                anchor_pos, top.track_position,
            )
            return await self._confirmation_position_change_publish(
                state, audio_source_label, top, clip_path,
            )
        return await self._confirmation_hit_publish(
            state, audio_source_label, top, wav_bytes, level_db, clip_path,
        )

    async def _blind_hit_publish(
        self, state, audio_source_label: str, top,
        clip_path: Path | None = None,
    ) -> bool:
        """Commit a confidence-gated F4 blind hit: guard against Sonos-
        authoritative sources, build catalog payload, clear stale anchor,
        set new anchor on strong hits, and publish.

        Returns True on successful publish, False when the release is absent
        from the local catalog (treat as miss). Must only be called
        after both confidence gates have passed.
        """
        # Cascade-derived state must never overwrite Sonos-authoritative
        # metadata for streaming/AirPlay sources.
        if state.sonos_source in ("airplay", "streaming"):
            log.info(
                "cascade publish suppressed: sonos_source=%s (blind fingerprint)",
                state.sonos_source,
            )
            return True
        if await self._pick_keeps_screen(
            audio_source_label, top.release_id, top.track_position, None,
            _clip_began(clip_path),
        ):
            return True
        payload = _build_blind_fingerprint_payload(top, audio_source_label)
        if payload is None:
            # Release not in the local catalog — treat as no match.
            log.info(
                "fingerprint: blind matched release=%s mbid=%s not in catalog — falling through",
                top.release_id, top.mbid,
            )
            return False
        self._forget_song_start_if_another(
            top.release_id, top.track_position, payload.get("title"),
        )
        state.unmatched_streak = 0
        state.predicted_position = None
        state.pending_guess = None
        state.last_vinyl = payload
        state.last_vinyl_confidence_set_at = asyncio.get_running_loop().time()
        if state.idle_task is not None and not state.idle_task.done():
            state.idle_task.cancel()
            state.idle_task = None
        # ── Position-change guard: clear stale anchor before setting new one ─
        # If a fingerprint anchor is active on a different position (or release),
        # explicitly clear it so predicted-advance can't use the stale anchor
        # during the gap between this publish and the next strong hit.
        # _set_fingerprint_anchor below will re-anchor on the new position
        # if hits clear the strong threshold.
        existing_anchor = state.fingerprint_anchor
        if isinstance(existing_anchor, dict):
            if (
                existing_anchor.get("track_position") != top.track_position
                or existing_anchor.get("release_id") != top.release_id
                or existing_anchor.get("mbid") != top.mbid
            ):
                log.info(
                    "fingerprint: blind position/release changed %s/%s → %s/%s — releasing stale anchor",
                    existing_anchor.get("release_id"), existing_anchor.get("track_position"),
                    top.release_id, top.track_position,
                )
                state.fingerprint_anchor = None
        # ── Fingerprint anchor: block predicted-advance on strong hits ───
        # A blind match above the strong-confidence threshold is treated as
        # ground truth. Set (or refresh) the
        # fingerprint anchor so that _handle_unmatched_music_level won't
        # flip to predicted-advance during transient coverage-hole misses.
        # The anchor survives miss heartbeats; TTL = track duration handles
        # natural expiry. Weaker hits (MIN ≤ hits < threshold) publish
        # normally but do not set an anchor — they're sufficient to identify
        # the track but not authoritative enough to hold predicted-advance.
        self._set_fingerprint_anchor(state, top, payload)
        await self.bcast.publish(self._anchor_match(payload, top.track_position_s))
        try:
            await _oc.history.record_play(payload)
        except Exception as e:  # noqa: BLE001
            log.warning("history.record_play (blind fingerprint) failed: %r", e)
        return True

    async def _try_blind_fingerprint(
        self, clip_path, audio_source_label: str,
    ) -> bool:
        """F4 blind fingerprint scan — no album lock.

        Scans ALL refs in both ``fp_refs`` stores without a release filter.
        Applies the same two confidence gates as the confirmation path. On
        a confidence-gated hit, builds the payload via
        ``_build_blind_fingerprint_payload`` (which fetches release metadata
        from the catalog).

        Deliberately does NOT call ``_schedule_coverage_promotion`` (requires
        a locked album anchor — no lock exists here) or ``_compute_track_guess``
        (requires a locked tracklist). The blind rejection path therefore has no
        side effects beyond returning False.

        Read-only: this scan does not promote refs to ``fp_refs``.
        """
        log.info("fingerprint: blind scan — no lock, scanning all refs")
        state = self.state
        corrected = state.times_corrected
        hits, _wav_bytes = await self._lookup_fingerprint_hit(clip_path, None)
        if self._was_corrected_since(corrected):
            return True

        if not hits:
            return False

        top = hits[0]
        # ── Confidence gate 1: minimum-hits threshold ───────────────────
        if top.hits < MIN_FINGERPRINT_HITS_BLIND:
            log.info(
                "fingerprint: blind below threshold (hits=%d, min=%d) — treating as no match",
                top.hits, MIN_FINGERPRINT_HITS_BLIND,
            )
            return False
        # ── Confidence gate 2: top-2 margin requirement ─────────────────
        runner_up = _best_other_track_hits(hits)
        if top.hits < 2 * runner_up:
            log.info(
                "fingerprint: blind insufficient margin (top=%d runner_up=%d) — treating as no match",
                top.hits, runner_up,
            )
            return False
        log.info(
            "fingerprint: blind matched release=%s mbid=%s pos=%s hits=%d",
            top.release_id, top.mbid, top.track_position, top.hits,
        )
        return await self._blind_hit_publish(
            state, audio_source_label, top, clip_path,
        )

    def _set_fingerprint_anchor(self, state, top, payload: dict) -> None:
        """Set (or refresh) the fingerprint anchor when a hit clears the
        strong-confidence threshold.

        Called by both the blind path and the confirmation path (including
        the position-change transition) to keep anchor logic DRY.

        Sets ``state.fingerprint_anchor`` with the current monotonic
        timestamp so the anchor TTL resets on each strong confirmation.
        A no-op if ``top.hits`` is below the strong threshold.

        ``payload`` is used only to resolve track duration from the
        tracklist.  The tracklist may use either ``"position"`` (blind
        payload built by ``_build_blind_fingerprint_payload``) or
        ``"track_position"`` (confirmation-overlay payload) as the key,
        so both are checked.
        """
        if top.hits < MIN_FINGERPRINT_HITS_ANCHORED * STRONG_FINGERPRINT_ANCHOR_MULTIPLIER:
            return
        now_mono = asyncio.get_running_loop().time()
        duration_s: int | None = None
        for tr in (payload.get("tracklist") or []):
            # Blind payloads use "position"; confirmation-overlay payloads
            # use "track_position".  Check both so this helper works for
            # every call site.
            tr_pos = tr.get("position") or tr.get("track_position")
            if tr_pos == top.track_position:
                duration_s = tr.get("duration_seconds")
                break
        state.fingerprint_anchor = {
            "release_id": top.release_id,
            "mbid": top.mbid,
            "track_position": top.track_position,
            "monotonic_ts": now_mono,
            "hits": top.hits,
            "duration_seconds": duration_s,
            # Anchor-driven coverage promotion uses this + (now_mono -
            # monotonic_ts) to compute current track_position_s without
            # depending on the wall-clock track_started_at (which has
            # its own backdate accuracy issue tracked separately).
            "last_matched_ref_position_s": top.track_position_s,
        }
        log.info(
            "fingerprint: anchor set release=%s pos=%s hits=%d duration=%s",
            top.release_id, top.track_position, top.hits, duration_s,
        )

    def _resolve_mbid_seed(self) -> dict | None:
        """Seed drive for the discovered fingerprint store.

        Mirrors a pick's role on the Discogs path: it lets the MBID
        cascade write its first ref from a Shazam confirmation instead of
        waiting for an anchor that can never form without an existing ref.
        Returns the drive fields, or None when the current state can't be
        seeded safely.

        Declines unless last_vinyl is a genuinely off-Discogs release
        (release_id is None) carrying an mbid + track_position, a Shazam
        confirm timestamp and match offset are set for that same track,
        and the track's duration is known. The clip's position is the match offset
        plus the time since the confirm; once that passes the end of the
        track the audio belongs to the next one, so the seed declines
        rather than file it under this track.
        """
        lv = self.state.last_vinyl
        if not isinstance(lv, dict):
            return None
        if lv.get("release_id") is not None:
            return None  # Discogs release — owned by the pick/anchor path
        mbid = lv.get("release_mbid")
        track_position = lv.get("track_position")
        if not mbid or not track_position:
            return None
        ts = self.state.last_shazam_match_unix_ts
        offset_s = self.state.last_shazam_match_offset_s
        if not ts or offset_s is None:
            return None
        if self.state.last_shazam_match_position != track_position:
            return None  # the offset belongs to another track
        duration_s = _seed_track_duration(lv, track_position)
        if not duration_s:
            return None  # can't place the ref without a track length
        since_confirm = time.time() - ts
        elapsed = float(offset_s) + since_confirm
        if since_confirm < 0 or elapsed > duration_s:
            return None  # past the end of the confirmed track
        return {
            "mbid": mbid,
            "track_position": track_position,
            "duration_s": duration_s,
            "elapsed": elapsed,
        }

    async def _schedule_coverage_promotion(  # skylos: ignore SKY-Q301 SKY-C304 — Why: CC 12 / 94 lines come from two independent drive paths (pick vs anchor) each with early-return guards; splitting to sub-helpers would require threading 6+ local variables through call boundaries with no net clarity gain
        self, wav_bytes: bytes, level_db: float,
    ) -> None:
        """Coverage-driven promotion — fires on every heartbeat where
        a pick, a fingerprint anchor or (discovered releases only) a recent
        Shazam confirmation says which track is playing AND audio is above
        the silence floor, regardless of whether the fingerprint scan hit
        or missed.

        Checks spatially whether a ref already exists near the current
        ``track_position_s``. Only schedules ``maybe_promote`` when a
        coverage gap is found.

        Pick path: ``track_position_s`` is the time since the picked song
        started, and the ref carries the pick's id. Anchor path (no picked
        track): ``track_position_s``
        is the last matched ref's position_s plus monotonic elapsed
        since the anchor refresh — no wall-clock dependency. Seed path
        (no pick, no usable anchor): see ``_resolve_mbid_seed``.

        A discovered release (MBID, no release_id) goes through the same
        coverage check and ``maybe_promote`` gates as a Discogs one,
        against the discovered store.

        Never promotes at or past the track's known duration.

        Side effect only; does not change the cascade's recognition verdict.
        """
        if not self.fingerprint_enabled:
            return
        if not _is_music_level(level_db):
            # Silence floor gate: no garbage refs from between-track gaps.
            return
        now_mono = asyncio.get_running_loop().time()
        pick = self.state.picked_track
        # A picked track takes precedence over the anchor.
        drive: str
        learned_from: dict = {}
        release_id: int | None
        mbid: str | None = None
        track_position: str | None
        duration_s: float | None
        elapsed: float
        if pick is not None:
            now = datetime.now(timezone.utc)
            if time_is_up(pick, now):
                return
            release_id = pick.release_id
            track_position = pick.track_position
            duration_s = pick.duration_s
            elapsed = (now - pick.started_at).total_seconds()
            learned_from = {"correction_id": pick.correction_id}
            drive = "pick"
        else:
            anchor = self.state.fingerprint_anchor
            # An anchor is usable only if live AND carrying a matched ref
            # position (old mid-deploy anchors lack it). When it isn't, fall
            # through to the seed drive rather than bailing.
            anchor_usable = (
                anchor is not None
                and not _fingerprint_anchor_ttl_expired(anchor, now_mono)
                and anchor.get("last_matched_ref_position_s") is not None
            )
            if anchor_usable:
                release_id = anchor.get("release_id")
                mbid = anchor.get("mbid")
                track_position = anchor["track_position"]
                duration_s = anchor.get("duration_seconds")
                last_pos = anchor["last_matched_ref_position_s"]
                elapsed = float(last_pos) + (now_mono - anchor["monotonic_ts"])
                drive = "anchor"
            else:
                # Seed drive: bootstrap the discovered fingerprint store from
                # a recent Shazam confirmation, the way a pick seeds the
                # Discogs store. Without it the MBID cascade is a closed loop
                # (an MBID anchor needs a discovered ref, which needs an MBID
                # anchor), so it never gathers a first ref. See
                # _resolve_mbid_seed for the guards.
                seed = self._resolve_mbid_seed()
                if seed is None:
                    return
                release_id = None
                mbid = seed["mbid"]
                track_position = seed["track_position"]
                duration_s = seed["duration_s"]
                elapsed = seed["elapsed"]
                drive = "seed"
        if not track_position:
            return
        if release_id is None and mbid is None:
            return
        if duration_s is not None and elapsed >= float(duration_s):
            # At or past the track's known length the clip is not this
            # track's audio: a ref saved here would match the next track.
            return
        # A discovered release is keyed on its MBID in the discovered store.
        store_key: dict = {} if release_id is not None else {"mbid": mbid}
        # Spatial coverage check — off the event loop (DB read).
        gap_found = await asyncio.to_thread(
            promotion.should_promote_for_coverage,
            release_id,
            track_position,
            elapsed,
            duration_s=duration_s,
            **store_key,
        )
        if not gap_found:
            return
        log.info(
            "promotion: coverage-gap (%s) release=%s mbid=%s pos=%s track_position_s=%.1f duration=%s — scheduling",
            drive, release_id, mbid, track_position, elapsed, duration_s,
        )
        asyncio.create_task(
            promotion.maybe_promote(
                release_id=release_id,
                track_position=track_position,
                track_position_s=elapsed,
                wav_bytes=wav_bytes,
                duration_s=duration_s,
                **store_key,
                **learned_from,
            ),
        )

    def _classify_heartbeat_source(self, src: str | None) -> str | None:
        """Return the audio-source label to attach to a heartbeat recognition,
        or None when this heartbeat should be ignored. Only vinyl is
        recognized; AirPlay and streaming are never recognized from audio,
        with or without Sonos track metadata.
        """
        if src == "vinyl":
            return "vinyl"
        log.info("ignoring heartbeat; sonos source is %s", src)
        return None

    def _retract_pending_idle_for_music(self, level_db: float) -> None:
        """Cancel a pending idle timer and clear sticky-idle when capture
        observes music-level audio. Two independent actions so an in-flight
        idle is cancelled even if sticky-idle isn't set, and vice versa.
        """
        state = self.state
        if state.idle_task is not None and not state.idle_task.done():
            log.info("idle retracted: heartbeat at level_db=%.1f", level_db)
            state.idle_task.cancel()
            state.idle_task = None
            state.unmatched_streak = 0
        # Defensive: if a Sonos "back to playing" event is delayed but capture
        # already hears music, clear sticky-idle so the next publish can lift
        # the kiosk off the clock.
        if state.idled_source is not None:
            log.info(
                "streaming idle cleared: heartbeat at level_db=%.1f "
                "while idled_source=%s",
                level_db, state.idled_source,
            )
            state.idled_source = None
            state.idled_title = None

    async def _run_recognizer(
        self, clip_path: Path, audio_source_label: str,
    ) -> dict | None:
        """Run a recognition pass for this heartbeat. Returns the recognizer
        result dict or None when the recognizer raised (logged + swallowed)."""
        state = self.state
        try:
            preferred = (state.last_vinyl or {}).get("release_id")
            return await recognize_proto.recognize(
                clip_path,
                preferred_release_id=int(preferred) if preferred is not None else None,
                source=audio_source_label,
            )
        except Exception as e:
            log.exception("recognize failed: %r", e)
            return None
