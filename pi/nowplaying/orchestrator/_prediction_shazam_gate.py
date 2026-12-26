"""Shazam-only gate, what a pick does with a match, and idle timer.

Contains: _shazam_only_gate_passes, _following_owned_side,
_record_pending_shazam_agreement,
_shazam_level_gate, _picked_record_tracks, _pick_keeps_screen,
_as_picked_records_track, _forget_song_start_if_another, _idle_after_delay.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING

import recognize_proto

from nowplaying.orchestrator._first_miss import clear_first_miss_after_match
from nowplaying import history
from nowplaying.discogs.catalog import _normalize
from nowplaying.orchestrator import pick as pick_rules
from nowplaying.orchestrator.streaming_idle import (
    MUSIC_DB,
    _is_music_level,
)

if TYPE_CHECKING:
    pass

log = logging.getLogger("nowplaying.main")


class _ShazamGateMixin:
    """Shazam-only gate, picks against matches, idle.  Mixed into PredictionMixin."""

    def _shazam_only_gate_passes(
        self, level_db: float, clip_path: Path, result: dict,
    ) -> bool:
        """Cross-heartbeat agreement gate for Shazam matches that don't
        resolve to a release in the local Discogs catalog. Returns True
        when the same (artist,title) has been observed MIN_AGREEMENTS times
        within PENDING_WINDOW_S, False to drop this heartbeat silently.
        Fully relaxed for ``_instant`` clips (user-triggered fresh capture):
        both the level gate and the agreement gate are bypassed so a
        user-initiated "Identify Now" scan publishes on the first attempt.
        The hit is still recorded in the agreement window so it can
        contribute to the count for the next regular heartbeat.

        While a side of a Discogs release is being followed, such a match
        is dropped without being recorded until that side's listed time is
        up; an ``_instant`` clip (the user tapped Identify) still passes.
        """
        MIN_AGREEMENTS = 2
        if not self._shazam_level_gate(level_db, clip_path):
            return False
        norm_artist = (result.get("artist") or "").strip().lower()
        norm_title = (result.get("title") or "").strip().lower()
        if not norm_artist or not norm_title:
            return False
        instant = clip_path.name.endswith("_instant.wav")
        if not instant and self._following_owned_side(result, norm_artist, norm_title):
            return False
        # Record this hit regardless of whether we're on an instant clip —
        # it contributes to the agreement window for subsequent heartbeats.
        matches = self._record_pending_shazam_agreement(norm_artist, norm_title)
        # _instant.wav clips bypass the agreement check: the user explicitly
        # triggered a scan and expects an immediate result.
        if instant:
            log.info(
                "shazam-only confirmed (instant): artist=%r title=%r",
                result.get("artist"), result.get("title"),
            )
            return True
        if matches < MIN_AGREEMENTS:
            log.info(
                "shazam-only pending: artist=%r title=%r agreements=%d/%d",
                result.get("artist"), result.get("title"),
                matches, MIN_AGREEMENTS,
            )
            return False
        log.info(
            "shazam-only confirmed: artist=%r title=%r (no Discogs match)",
            result.get("artist"), result.get("title"),
        )
        return True

    def _following_owned_side(
        self, result: dict, norm_artist: str, norm_title: str,
    ) -> bool:
        """True while the side timeline is following a Discogs release and
        that side's listed time is not yet up. Logs once per distinct title.
        """
        state = self.state
        tl = state.side_timeline
        if (
            tl is None or tl.release_id is None
            or tl.side_ended(datetime.now(timezone.utc))
        ):
            return False
        if state.offcollection_ignored != (norm_artist, norm_title):
            state.offcollection_ignored = (norm_artist, norm_title)
            log.info(
                "shazam-only ignored: following release=%s side=%s until the "
                "side ends (artist=%r title=%r)",
                tl.release_id, tl.side, result.get("artist"), result.get("title"),
            )
        return True

    def _record_pending_shazam_agreement(
        self, norm_artist: str, norm_title: str,
    ) -> int:
        """Append this normalized (artist,title) hit to pending_shazam_only,
        purge entries older than the 120s window, and return the count of
        entries currently agreeing on (norm_artist, norm_title).
        """
        PENDING_WINDOW_S = 120.0
        state = self.state
        now_mono = asyncio.get_running_loop().time()
        state.pending_shazam_only = [
            e for e in state.pending_shazam_only
            if now_mono - e[2] < PENDING_WINDOW_S
        ]
        state.pending_shazam_only.append((norm_artist, norm_title, now_mono))
        return sum(
            1 for (a, t, _) in state.pending_shazam_only
            if a == norm_artist and t == norm_title
        )

    @staticmethod
    def _shazam_level_gate(level_db: float, clip_path: Path) -> bool:
        """Pre-gate the shazam-only flow on audio level. Relaxed for
        ``_instant`` clips (user-triggered fresh capture). Returns True to
        proceed with the cross-heartbeat agreement check, False to drop.
        """
        if clip_path.name.endswith("_instant.wav"):
            log.info(
                "shazam-only gate relaxed: _instant clip (level_db=%.1f)",
                level_db,
            )
            return True
        if not _is_music_level(level_db):
            log.info(
                "shazam-only rejected: level_db=%.1f below %.1f — likely noise",
                level_db, MUSIC_DB,
            )
            return False
        return True

    def _picked_record_tracks(self) -> list[dict]:
        """The picked record's tracks in playing order: the catalog's, or
        the ones on screen when it isn't there."""
        lv = self.state.last_vinyl or {}
        return self._load_locked_tracks(self.state) or lv.get("tracklist") or []

    async def _pick_keeps_screen(
        self, audio_source_label: str, release_id: int | None,
        position: str | None, title: str | None, heard_at: datetime,
    ) -> bool:
        """Ask the pick about a match that is about to be published. Every
        place that publishes one asks first.

        True: the pick holds. The picked track has been published again and
        nothing else has moved, so the caller stops. False: there is no pick,
        the match has just ended it, or only a record was picked and this is
        a track of it. The caller publishes the match.
        """
        state = self.state
        pick = state.pick
        if pick is None or not self._pick_still_holds():
            return False
        tracks = self._picked_record_tracks()
        if pick_rules.on_match(pick, tracks, release_id, position, title, heard_at):
            state.end_pick(pick_rules.end_reason(pick, tracks))
            return False
        if pick.track_position is None:
            on, at = pick_rules.on_record(pick, tracks, release_id, position, title)
            if on == pick.release_id and at:
                return False
        log.info(
            "pick held: kept=%s heard release=%s pos=%s title=%r run=%d",
            pick.track_position, release_id, position, title, pick.run,
        )
        heard = pick_rules.on_record(pick, tracks, release_id, position, title)
        if heard == (pick.release_id, pick.track_position):
            state.last_recognized = (pick.release_id, datetime.now(timezone.utc))
        # The match says music is playing, and nothing else.
        state.unmatched_streak = 0
        state.pending_guess = None
        state.last_vinyl_confidence_set_at = asyncio.get_running_loop().time()
        if state.idle_task is not None and not state.idle_task.done():
            state.idle_task.cancel()
            state.idle_task = None
        payload = self._current_prediction_payload(state, audio_source_label)
        if payload is None:
            payload = {
                **(state.last_vinyl or {}), "ts": recognize_proto.now_iso(),
                "state": "PLAYING", "source": audio_source_label,
            }
        await self.bcast.publish(self._anchor_and_publish(payload))
        try:
            await history.record_play(payload)
        except Exception as e:  # noqa: BLE001 — a failed history write must not stop recognition
            log.warning("history.record_play (pick held) failed: %r", e)
        return True

    def _as_picked_records_track(self, payload: dict, title: str | None) -> None:
        """While only a record is picked, show a match named on another
        pressing as that track of the picked record. Changes ``payload``."""
        pick, lv = self.state.pick, self.state.last_vinyl
        if pick is None or lv is None or payload.get("release_id") == pick.release_id:
            return
        tracks = self._picked_record_tracks()
        _, at = pick_rules.on_record(
            pick, tracks, payload.get("release_id"), payload.get("track_position"),
            title,
        )
        row = next(
            (t for t in tracks if (t.get("position") or t.get("track_position")) == at),
            None,
        )
        if row is None:
            return
        for fld in (
            "release_id", "artist", "album", "year", "label", "catno",
            "art_url", "tracklist",
        ):
            payload[fld] = lv.get(fld)
        payload.pop("release_mbid", None)
        payload["track_position"] = at
        payload["side"] = row.get("side") or (at or "")[:1]
        payload["title"] = row.get("title")
        payload["duration_seconds"] = row.get("duration_seconds")

    def _forget_song_start_if_another(
        self, release_id: int | None, position: str | None, title: str | None,
    ) -> None:
        """Before a match is published: when it names another track than the
        one on screen, the song that ``song_began_at`` marks is over, and so
        is the way back through its corrections. The first match after sound
        came back, or after only a record was picked, just names the song."""
        state, lv = self.state, self.state.last_vinyl
        if lv is None or not lv.get("title"):
            return
        shown_at = (state.predicted_position or lv).get("track_position")
        if (lv.get("release_id"), shown_at) == (release_id, position):
            return
        shown_title = lv.get("title") if state.predicted_position is None else next(
            (
                t.get("title") for t in lv.get("tracklist") or []
                if (t.get("position") or t.get("track_position")) == shown_at
            ),
            None,
        )
        if _normalize(shown_title or "") != _normalize(title or ""):
            state.song_began_at = None
            state.song_is_over()

    async def _idle_after_delay(self, delay_s: float, source: str) -> None:
        """Unified idle timer for both the vinyl silence-driven path
        (45s) and the streaming / AirPlay pause-driven path (10min).
        Caller picks `delay_s` + `source`; helper sleeps, then stamps
        sticky-idle fields and publishes STOPPED.
        """
        state = self.state
        bcast = self.bcast
        try:
            await asyncio.sleep(delay_s)
        except asyncio.CancelledError:
            log.debug("idle timer cancelled before delay completed (source=%s)", source)
            return
        log.info(
            "idle timer fired: source=%s delay=%.0fs", source, delay_s,
        )
        # Stamp the sticky-idle fields BEFORE clearing last_vinyl —
        # the sticky-idle short-circuit needs idled_title to remember
        # "what was on screen when we went idle" so it can detect
        # title-changed events that should wake us. Pulling from
        # last_vinyl while it's still populated is what makes that
        # work; reversing the order would leave idled_title=None and
        # break the title comparison.
        state.idled_source = source
        state.idled_title = (state.last_vinyl or {}).get("title")
        state.last_vinyl = None
        state.last_vinyl_confidence_set_at = None
        state.last_shazam_match_unix_ts = None
        state.last_recognized = None
        clear_first_miss_after_match(state)
        state.predicted_position = None
        state.side_timeline = None
        state.quiet_began_at = None
        # Defensive: idle without a subsequent publish would leak a stale guess.
        state.pending_guess = None
        state.pending_shazam_only.clear()
        state.dismissed_guesses.clear()
        state.end_pick("stopped")
        state.song_began_at = None
        state.lengths_sought_for = None
        state.fingerprint_anchor = None
        state.recent_fp_hits.clear()
        state.last_shazam_gated = None
        state.recent_audible_edges.clear()
        state.tracks_seen_since_audible_edge.clear()
        state.audible_up_at_mono = None
        state.recent_heartbeat_levels.clear()
        # Source badge stays accurate by tagging STOPPED with the
        # source we idled from.
        await bcast.publish({
            "ts": recognize_proto.now_iso(),
            "state": "STOPPED",
            "source": source,
            "match_method": "unmatched",
        })
