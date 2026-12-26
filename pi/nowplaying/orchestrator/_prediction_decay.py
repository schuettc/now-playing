"""State-decay helpers — when to clear stale last_vinyl state.

Contains: _pick_still_holds, _end_pick_on_time, _check_state_decay, _timeline_is_held,
_record_is_playing, _tick_side_timeline.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from typing import TYPE_CHECKING

from nowplaying.orchestrator import side_timeline
from nowplaying.orchestrator._first_miss import (
    clear_first_miss_after_match,
)
from nowplaying.orchestrator._prediction_advance import iso_z
from nowplaying.orchestrator.hold import _fingerprint_anchor_ttl_expired
from nowplaying.orchestrator.pick import time_is_up
from nowplaying.orchestrator.prediction import _elapsed_in_track_s
from nowplaying.orchestrator.streaming_idle import (
    NEEDS_ID_STREAK,
    STATE_DECAY_S,
)

if TYPE_CHECKING:
    from nowplaying.orchestrator.state import State

log = logging.getLogger("nowplaying.main")


def _track_lifetime_elapsed(state: "State", age: float) -> bool:
    """True when the shown track's expected play time is up — the state-decay
    trigger. The shown track is the prediction when one is active, else the
    confirmed lock: a predicted track is judged on its own length from its own
    start, not on the track it advanced from. With a known duration + start,
    decay once we're past the track's end (track-remaining ≤ 0). Falls back to
    the flat STATE_DECAY_S confidence-stamp age when either is unknown.
    """
    shown = state.predicted_position or state.last_vinyl or {}
    duration = shown.get("duration_seconds")
    started = shown.get("track_started_at")
    if duration is not None and started:
        return float(duration) - _elapsed_in_track_s(started) <= 0
    return age >= STATE_DECAY_S


class _DecayMixin:
    """State-decay helpers.  Mixed into PredictionMixin."""

    def _pick_still_holds(self) -> bool:
        """True while a pick holds. Ends it when its song's length is up, so
        that the caller goes on to what comes next: the side timeline's next
        track, or without a timeline the usual two misses before needs-id.
        """
        state = self.state
        pick = state.pick
        if pick is None:
            return False
        if not time_is_up(pick, datetime.now(timezone.utc)):
            return True
        state.end_pick("length")
        state.last_vinyl_confidence_set_at = asyncio.get_running_loop().time()
        state.unmatched_streak = NEEDS_ID_STREAK - 1
        # What Shazam last confirmed was before the picked song. The track
        # after it is counted from here.
        state.last_shazam_match_unix_ts = None
        state.last_shazam_match_offset_s = None
        state.last_shazam_match_position = None
        state.last_unmatched_after_match_unix_ts = int(
            pick.started_at.timestamp() + (pick.duration_s or 0)
        )
        return False

    async def _end_pick_on_time(self) -> None:
        """End a pick whose time is up when no heartbeat gets through to do
        it, and while the record plays go on to the side timeline's next
        track, as a heartbeat does.
        Without a timeline the song stays, for the next heartbeat."""
        state = self.state
        if state.pick is None or self._pick_still_holds():
            return
        if state.side_timeline is not None:
            await self._tick_side_timeline("vinyl")

    async def _check_state_decay(
        self, audio_source_label: str, level_db: float,
    ) -> bool:
        """Decay stale state.last_vinyl if the last confident recognition is
        older than STATE_DECAY_S.

        Returns True if decay fired (caller should return immediately).
        Returns False if decay was skipped and normal unmatched processing
        should continue.

        Decay is suppressed when:
          - last_vinyl is None (nothing to decay)
          - a side timeline is being followed: it is asked whether the
            track's listed time has run out, and if so the next track is
            published (returns True); needs-id is never forced
          - last_vinyl_confidence_set_at is None (path that set last_vinyl
            was not a vinyl-recognition path, e.g. Sonos airplay/streaming)
          - age < STATE_DECAY_S (recognition is still fresh)
          - a pick holds: its track stays, and a picked record is only
            left when its side timeline moves on to its next track
          - fingerprint_anchor is active and TTL not expired (strong
            ground-truth match that blocks predicted-advance)
            Note: when fingerprint_anchor has duration_seconds=None the anchor
            never expires via TTL and will indefinitely suppress decay — this
            mirrors the existing _fingerprint_anchor_ttl_expired behaviour and
            is intentional (no-duration anchors are treated as permanent).
        """
        state = self.state
        if state.last_vinyl is None:
            return False
        if self._pick_still_holds() and (
            state.picked_track is not None or state.side_timeline is None
        ):
            return False
        if state.side_timeline is not None:
            # A track the timeline holds is not decayed: it ends when its
            # listed time runs out, a gap arrives or something is identified.
            return await self._tick_side_timeline(audio_source_label)
        stamped_at = state.last_vinyl_confidence_set_at
        if stamped_at is None:
            return False
        now_mono = asyncio.get_running_loop().time()
        age = now_mono - stamped_at
        # Decay when the shown track's expected play time is up — track-remaining
        # ≤ 0 when a duration is known, else the flat STATE_DECAY_S backstop.
        # This lets a predicted/guessed track persist for its real length instead
        # of a flat ~45s. See docs/features/guess-decay-on-track-remaining/.
        if not _track_lifetime_elapsed(state, age):
            return False
        # Coexistence: active fingerprint anchor suppresses decay.
        anchor = state.fingerprint_anchor
        if anchor is not None and not _fingerprint_anchor_ttl_expired(anchor, now_mono):
            log.debug(
                "state-decay: suppressed — anchor active release=%s pos=%s age=%.1fs",
                anchor.get("release_id"), anchor.get("track_position"), age,
            )
            return False
        log.info(
            "state-decay: last_vinyl=%r shown=%s past expected track end "
            "(stamp age=%.1fs) — forcing needs-id",
            (state.last_vinyl or {}).get("title"),
            (state.predicted_position or state.last_vinyl or {}).get("track_position"),
            age,
        )
        # Reset streak/stamps before publishing — the decay path bypasses
        # the normal streak machine and neither _try_advance_prediction nor
        # _publish_needs_id resets these stamps internally.
        state.unmatched_streak = 0
        state.last_vinyl_confidence_set_at = None
        state.last_shazam_match_unix_ts = None
        clear_first_miss_after_match(state)
        # _publish_needs_id internally routes through predicted-advance
        # when state.pending_guess is set — see its docstring. Both this
        # path (state-decay) and the streak path benefit from the
        # internal routing without duplicating it at call sites.
        await self._publish_needs_id(audio_source_label, level_db)
        return True

    @staticmethod
    def _timeline_is_held(state: "State", now_mono: float) -> bool:
        """True while a live fingerprint anchor holds the track on screen,
        so the timeline does not run it out."""
        anchor = state.fingerprint_anchor
        return anchor is not None and not _fingerprint_anchor_ttl_expired(
            anchor, now_mono,
        )

    def _record_is_playing(self) -> bool:
        """False once the turntable has been stopped or paused in Sonos, or
        the screen has stopped. A quiet is the side timeline's to judge."""
        return (
            self.state.sonos_source == "vinyl"
            and self.state.sonos_state == "PLAYING"
            and (self.bcast.last or {}).get("state") != "STOPPED"
        )

    async def _tick_side_timeline(self, audio_source_label: str) -> bool:
        """An unmatched heartbeat while a side timeline is followed: when the
        current track's listed time has run out, publish the next track with
        its start at that listed end. Returns True if it was published.
        Nothing moves on while the record isn't playing.
        """
        state = self.state
        tl = state.side_timeline
        if not self._record_is_playing():
            return False
        if self._timeline_is_held(state, asyncio.get_running_loop().time()):
            return False
        action = side_timeline.on_tick(
            tl, datetime.now(timezone.utc),
            quiet=state.quiet_began_at is not None,
        )
        if action is not side_timeline.Action.ADVANCE:
            return False
        state.song_began_at = None
        state.song_is_over()
        start = iso_z(tl.started_at)
        log.info(
            "timeline: advance side=%s position=%s start=%s (run-out)",
            tl.side, tl.position, start,
        )
        return await self._try_advance_prediction(
            state, audio_source_label, self.bcast,
            target_track_position=tl.position,
            track_started_at_override=start,
        )

