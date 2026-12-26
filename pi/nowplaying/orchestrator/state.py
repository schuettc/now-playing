"""Mutable shared state between Sonos and vinyl tasks."""
from __future__ import annotations

import asyncio
import collections
import copy
import logging
from dataclasses import dataclass, replace
from datetime import datetime
from typing import TYPE_CHECKING

from nowplaying.orchestrator.pick import Pick, time_is_up

if TYPE_CHECKING:
    from nowplaying.orchestrator.side_timeline import SideTimeline

log = logging.getLogger("nowplaying.main")


@dataclass
class Before:
    """What was playing, as far as the Pi knew, when a correction was made:
    what undoing it goes back to."""
    correction_id: int | None  # None until the correction is saved
    shown: dict | None  # the payload on screen
    pick: "Pick | None"
    last_vinyl: dict | None
    predicted_position: dict | None
    side_timeline: "SideTimeline | None"
    song_began_at: datetime | None
    track_started_at: str | None

    def shown_track(self) -> tuple:
        return _track_of(self)


def _track_of(held) -> tuple:
    lv = held.last_vinyl or {}
    at = held.predicted_position or lv
    return lv.get("release_id"), at.get("track_position"), lv.get("title")


class _Corrected:
    """What the state and a session set aside have in common: the pick, the
    screen it is on, and the way back through this song's corrections."""

    def forget_screen(self, correction_id: int) -> "Before | None":
        """Take a correction off the way back. One made after it then goes
        back to what was there before both."""
        at = next(
            (i for i, b in enumerate(self.undo_stack) if b.correction_id == correction_id),
            None,
        )
        if at is None:
            return None
        before = self.undo_stack.pop(at)
        if at < len(self.undo_stack):
            self.undo_stack[at] = replace(
                before, correction_id=self.undo_stack[at].correction_id,
            )
        return before

    def take_back(self, correction_id: int, now: datetime) -> "Before | None":
        """Undo a pick here. Returns what the screen went back to, or None
        when it was left alone: the song is over, or a later pick is on it."""
        before = self.forget_screen(correction_id)
        holds = self.pick is not None and self.pick.correction_id == correction_id
        if not holds:
            return None
        if before is None:
            self.pick = None  # only the record is still held
            return None
        earlier = before.pick
        if earlier is not None and time_is_up(earlier, now):
            earlier = None
        self.pick = earlier
        self.last_vinyl = before.last_vinyl
        self.predicted_position = before.predicted_position
        self.side_timeline = before.side_timeline
        self.song_began_at = before.song_began_at
        self.track_started_at = before.track_started_at
        return before


@dataclass
class Aside(_Corrected):
    """A pick and what was on screen with it, kept while another source
    plays, in case the turntable is back soon."""
    left_at: datetime
    pick: "Pick | None"
    last_vinyl: dict | None
    predicted_position: dict | None
    side_timeline: "SideTimeline | None"
    song_began_at: datetime | None
    track_started_at: str | None
    undo_stack: list[Before]
    last_recognized: tuple | None
    last_published_identity: tuple
    tracks_seen_since_audible_edge: set[str]


class State(_Corrected):  # skylos: ignore SKY-Q501 — State is intentionally the orchestrator's single state container. Splitting it would just scatter mutations across multiple objects passed through every method signature, which is the opposite of the design (one canonical state, mutated in one place per concern). Same rationale as the Orchestrator class's SKY-Q501 suppress.
    """Mutable shared state between Sonos and vinyl tasks."""

    def __init__(self) -> None:
        self._init_sonos()
        self._init_idle()
        self._init_vinyl()
        self._init_recognition()
        self._init_pick()
        self._init_fingerprint()
        self._init_guess()
        self._init_llm_context()

    def reset_vinyl_session(self) -> None:
        """Forget everything recognised, picked or predicted about what is
        playing: the lock, its stamps, the pick and anchor, the prediction
        and the rolling recognition context. The one place that ends a
        session, so a source change or an idle cannot leave part of it
        behind for the next source. Leaves the Sonos transport fields, the
        idle task and the sticky-idle fields to their own handlers, and what
        was set aside for a return to the turntable where it is.
        """
        self.last_vinyl = None
        self.last_vinyl_confidence_set_at = None
        self.last_shazam_match_unix_ts = None
        self.last_shazam_match_offset_s = None
        self.last_shazam_match_position = None
        self.last_recognized = None
        self.last_unmatched_after_match_unix_ts = None
        self.pending_shazam_only.clear()
        self.unmatched_streak = 0
        self.end_pick("source")
        self.song_began_at = None
        self.lengths_sought_for = None
        self.fingerprint_anchor = None
        self.recent_fp_hits.clear()
        self.predicted_position = None
        self.side_timeline = None
        self.quiet_began_at = None
        self.quiet_reported = False
        self.offcollection_ignored = None
        self.pending_guess = None
        self.dismissed_guesses.clear()
        self.last_shazam_gated = None
        self.recent_audible_edges.clear()
        self.audible_up_at_mono = None
        self.tracks_seen_since_audible_edge.clear()
        self.recent_heartbeat_levels.clear()

    @property
    def picked_track(self) -> "Pick | None":
        """The pick when it names a track. That track stays on screen: no
        prediction, guess or needs-id replaces it. A pick of only a record
        leaves its tracks to be followed as usual."""
        if self.pick is not None and self.pick.track_position is not None:
            return self.pick
        return None

    def shown_track(self) -> tuple:
        """The track on screen, to tell whether it is still the same."""
        return _track_of(self)

    def what_was_there(self, shown: dict | None) -> Before:
        """What a correction made now goes back to when it is undone.
        ``shown`` is the payload on screen."""
        return Before(
            correction_id=None, shown=shown, pick=self.pick,
            last_vinyl=copy.deepcopy(self.last_vinyl),
            predicted_position=copy.copy(self.predicted_position),
            side_timeline=copy.copy(self.side_timeline),
            song_began_at=self.song_began_at,
            track_started_at=self.track_started_at,
        )

    def remember(self, correction_id: int, before: Before) -> None:
        """A correction is about to change the screen: keep the way back."""
        self.times_corrected += 1
        self.undo_stack.append(replace(before, correction_id=correction_id))

    def song_is_over(self) -> None:
        """Another song plays now. Its corrections can still be undone, but
        no longer change the screen."""
        self.undo_stack.clear()

    def replace_pick(self, pick: "Pick") -> None:
        """The user has said something else about the same song."""
        if self.pick is not None:
            self._log_end("changed")
        self.pick = pick
        self.fingerprint_anchor = None

    def end_pick(self, reason: str) -> None:
        """The picked song is over. The anchor goes with the pick: it was
        set before it, on whatever the Pi heard then."""
        self.song_is_over()
        if self.pick is None:
            return
        self._log_end(reason)
        self.pick = None
        self.fingerprint_anchor = None

    def take_back(self, correction_id: int, now: datetime) -> Before | None:
        undone = self.pick
        before = super().take_back(correction_id, now)
        if undone is not None and self.pick is not undone:
            self._log_end("undone", undone)
            self.fingerprint_anchor = None
            self.pending_guess = None
            self.last_vinyl_confidence_set_at = asyncio.get_running_loop().time()
        return before

    def _log_end(self, reason: str, pick: "Pick | None" = None) -> None:
        pick = pick or self.pick
        log.info(
            "pick ended: reason=%s correction=%s release=%s pos=%s",
            reason, pick.correction_id, pick.release_id, pick.track_position,
        )

    def set_pick_aside(self, now: datetime) -> None:
        """Another source is taking over: keep the pick and its screen for
        ``bring_pick_back``."""
        log.info(
            "pick set aside: correction=%s pos=%s",
            self.pick.correction_id, self.pick.track_position,
        )
        self.aside = Aside(
            left_at=now, pick=self.pick, last_vinyl=self.last_vinyl,
            predicted_position=self.predicted_position,
            side_timeline=self.side_timeline, song_began_at=self.song_began_at,
            track_started_at=self.track_started_at,
            last_published_identity=self.last_published_identity,
            tracks_seen_since_audible_edge=set(self.tracks_seen_since_audible_edge),
            undo_stack=self.undo_stack, last_recognized=self.last_recognized,
        )
        self.pick, self.undo_stack = None, []

    def bring_pick_back(self, *, holds: bool, now_mono: float) -> None:
        """The turntable is back: put the pick and its screen where they
        were when it ``holds``, else let it go."""
        aside, self.aside = self.aside, None
        if aside is None:
            return
        self.pick = aside.pick
        if not holds:
            self.end_pick("source")
            return
        self.undo_stack = aside.undo_stack
        self.last_recognized = aside.last_recognized
        self.last_vinyl = aside.last_vinyl
        self.last_vinyl_confidence_set_at = now_mono
        self.predicted_position = aside.predicted_position
        self.side_timeline = aside.side_timeline
        self.song_began_at = aside.song_began_at
        self.track_started_at = aside.track_started_at
        self.last_published_identity = aside.last_published_identity
        self.tracks_seen_since_audible_edge = aside.tracks_seen_since_audible_edge
        log.info(
            "pick back: correction=%s pos=%s",
            self.pick.correction_id, self.pick.track_position,
        )

    def _init_sonos(self) -> None:
        self.sonos_source: str = "unknown"
        self.sonos_state: str = "STOPPED"
        self.sonos_has_metadata: bool = False
        # Held for the whole of on_sonos_event; see its docstring.
        self.sonos_event_lock = asyncio.Lock()

    def _init_idle(self) -> None:
        self.idle_task: asyncio.Task | None = None
        # Set to the source string ("streaming" / "airplay" / "vinyl")
        # when the idle timer has fired and STOPPED was published.
        # While set, on_sonos_event short-circuits on incoming events
        # whose (source, state, title) still match the idled scenario,
        # so Sonos's ~15s repoll cadence can't yank us out of idle.
        self.idled_source: str | None = None
        # Title that was on screen when idle fired. Used by the
        # sticky-idle short-circuit to detect "user scrubbed to a
        # different track while paused" — that should wake the kiosk
        # even though state is still PAUSED. Kept SEPARATE from
        # last_vinyl (cleared by the idle helper) so the comparison
        # doesn't always evaluate None == title.
        self.idled_title: str | None = None

    def _init_vinyl(self) -> None:
        self.last_vinyl: dict | None = None
        self.capture_emit_paused: bool = False
        # Monotonic timestamp (asyncio loop time) of the most recent confident
        # recognition that set last_vinyl. Stamped at Shazam+release hits,
        # F3/F4 fingerprint hits, and the user's picks. Used by the
        # state-decay path to clear last_vinyl after STATE_DECAY_S of silence.
        # None means last_vinyl was set by a path that did not stamp confidence
        # (e.g. Sonos airplay/streaming) — those are never decayed.
        # See docs/features/state-decay-when-stale/.
        self.last_vinyl_confidence_set_at: float | None = None

    def _init_recognition(self) -> None:
        # Recent Shazam hits that lacked a Discogs catalog match. Used for
        # cross-heartbeat agreement before publishing a degraded result.
        self.pending_shazam_only: list[tuple[str, str, float]] = []
        # Consecutive unmatched heartbeats since the last confirmed match.
        # Drives the music-level NEEDS_ID prompt and the surface-noise idle timer.
        self.unmatched_streak: int = 0
        # ISO-8601 timestamp anchored at the most recent track-identity change.
        self.track_started_at: str | None = None
        # (artist, title, track_position) of the last published identity.
        self.last_published_identity: tuple = (None, None, None)
        # Unix wall-clock timestamp of the most recent Shazam-confirmed
        # match against the currently-locked release. Stamped ONLY by
        # `_publish_shazam_match` (NOT by predicted-advance refreshes,
        # NOT by fingerprint hits, NOT by a match a pick held against) so
        # it represents a reliable track-boundary signal. Used by `_schedule_pin_backfill`'s
        # predicted-transition path to backfill the unmatched clips
        # between the last Shazam-confirmed track and a mid-side pick.
        # Cleared alongside `last_vinyl_confidence_set_at` on
        # source-flip / album-lock-change / idle.
        self.last_shazam_match_unix_ts: int | None = None
        # Seconds into the track at which that Shazam match aligned, or
        # None when Shazam gave no offset. Stamped with
        # `last_shazam_match_unix_ts` and only meaningful while it is set.
        # The discovered-store seed drive adds the time since the match to
        # place a clip in the track.
        self.last_shazam_match_offset_s: float | None = None
        # Track position that Shazam match confirmed; the offset above is
        # only valid for this track.
        self.last_shazam_match_position: str | None = None
        # The record (release_id, else MBID) a match was last accepted for,
        # and when, whichever way it was recognized. A match that a pick held
        # against is not accepted.
        self.last_recognized: tuple[int | str | None, datetime] | None = None
        # Unix wall-clock timestamp of the FIRST heartbeat that returned
        # unmatched after the most recent Shazam-confirmed match. Marks
        # the boundary where the prior track stopped being recognized —
        # i.e. real new-track-start is within a few seconds of this ts.
        # Read by a pick as when its song started, when it lands after
        # predicted-advance and nothing better says so
        # (which fires only after NEEDS_ID_STREAK * HEARTBEAT_INTERVAL_S
        # ~= 30s of misses). Cleared alongside last_shazam_match_unix_ts.
        self.last_unmatched_after_match_unix_ts: int | None = None

    def _init_pick(self) -> None:
        # Held for the whole of a correction or an undo, so that each starts
        # from what the one before it left.
        self.correcting = asyncio.Lock()
        # Goes up with every correction and undo. A scan that started at
        # another number answers for a state that is gone.
        self.times_corrected = 0
        # What the user said is playing, until it ends (see
        # orchestrator/pick.py for how). Set by the control endpoints.
        self.pick: "Pick | None" = None
        # The way back through the corrections made during this song, oldest
        # first. Emptied when the song is over.
        self.undo_stack: list[Before] = []
        # The last pick and its screen while another source plays.
        self.aside: Aside | None = None
        # When the song playing now began, when a gap or the first sound of
        # a side told us; None when nothing did. Cleared when the timeline
        # moves on without a gap or a match names another track: the song it
        # marks is then over.
        self.song_began_at: datetime | None = None
        # The release whose missing track lengths were last looked for.
        self.lengths_sought_for: int | None = None

    def _init_fingerprint(self) -> None:
        # Set when a blind (F4) fingerprint match exceeds the strong-confidence
        # threshold (MIN_FINGERPRINT_HITS * STRONG_FINGERPRINT_ANCHOR_MULTIPLIER).
        # While active and TTL not expired, _handle_unmatched_music_level
        # suppresses predicted-advance. Shape:
        #   {release_id: int, track_position: str,
        #    monotonic_ts: float, hits: int, duration_seconds: int | None}
        # See docs/features/blind-anchor-respects-predicted-advance/.
        self.fingerprint_anchor: dict | None = None
        # Rolling window of recent fingerprint hit entries for LLM context.
        # Each entry: {position: str, hits: int, ts: float (monotonic)}.
        # Capped at 10 entries; pruned by _handle_unmatched_music_level.
        # Cleared on idle and album-lock change.
        # See docs/features/llm-track-change-primary/.
        self.recent_fp_hits: list[dict] = []

    def _init_guess(self) -> None:
        # Tracklist-aware advancement state. Set when we predict the
        # current track from the locked album's tracklist on a Shazam
        # miss. Kept SEPARATE from last_vinyl so a miss never pollutes
        # the confirmed lock. Shape:
        #   {release_id: int, side: str, track_position: str, index_in_side: int}
        # See docs/features/tracklist-aware-advancement/.
        self.predicted_position: dict | None = None
        # The side being followed: current track, its start and the expected
        # boundaries. Set by a match on a release with a track list, moved by
        # the audible-edge and run-out hooks, cleared on idle or source
        # change. predicted_position stays the record of what is on screen;
        # its track_started_at comes from here.
        self.side_timeline: "SideTimeline | None" = None
        # When the quiet now in progress began (the `silent` edge minus its
        # five-second delay), or None when sound is playing.
        self.quiet_began_at: datetime | None = None
        # True from a `silent` edge until sound is back. Unlike
        # quiet_began_at it outlasts the idle timer, so the first sound after
        # a long quiet is still known to follow one.
        self.quiet_reported: bool = False
        # Normalised (artist, title) of the last match outside the
        # collection that was ignored mid-side, so it is logged once.
        self.offcollection_ignored: tuple[str, str] | None = None
        # Nested `guess` object stash. Set on a Shazam-miss + fingerprint-
        # miss heartbeat by the orchestrator's `_compute_track_guess`
        # helper; attached and cleared in `_anchor_and_publish` (single
        # canonical point of consumption). Belt-and-suspenders cleared
        # in idle transitions too. Shape per `kiosk/src/types.ts::Guess`:
        #   {position, title, confidence, source, alt?}
        # See docs/features/llm-track-guess/.
        self.pending_guess: dict | None = None
        # Guesses the user has rejected via `POST /api/playing`,
        # keyed by `(release_id, track_position) -> monotonic_ts`.
        # `_compute_track_guess` consults this set and returns None
        # for any (rid, pos) still within `DISMISSED_GUESS_TTL_S`.
        # Cleared on album-lock change so a re-played album later
        # gets fresh chances. See docs/features/identify-guess-confirm/.
        self.dismissed_guesses: dict[tuple[int, str], float] = {}
        # ((release_id, position), when) of the guess on screen, from the
        # first time it was published.
        self.guess_made: tuple[tuple[int | None, str], datetime] | None = None

    def _init_llm_context(self) -> None:
        # Most recent Shazam result seen by the orchestrator, stored even when
        # gated (low-confidence or no catalog match). Cleared on idle and
        # album-lock change. Shape: {artist, title, release_id (nullable),
        # confidence (nullable)}. Used as LLM context for track-change decisions.
        # See docs/features/llm-track-change-primary/.
        self.last_shazam_gated: dict | None = None
        # Rolling list of audible/silent edge events in the last 60s.
        # Each entry: {type: "audible"|"silent", ts_iso: str}.
        # Pruned to 60s window in _handle_capture_audible/_handle_capture_silent.
        # Cleared on idle. See docs/features/llm-track-change-primary/.
        self.recent_audible_edges: list[dict] = []
        # Monotonic timestamp of the most recent "audible" edge — i.e. the
        # last time the capture daemon saw silence→audio transition. Distinct
        # from `recent_audible_edges` (pruned to 60s) in that this holds
        # arbitrarily-old timestamps and answers "how long since the user
        # dropped the needle". Powers `_compute_elapsed_since_audible_up_s`
        # so the LLM track-guess hook can distinguish "side just started"
        # from "last confirmed track was 30s ago." Cleared on idle / source
        # change. See docs/features/llm-track-guess-elapsed-frame-confusion/.
        self.audible_up_at_mono: float | None = None
        # Track positions recognized (Shazam-confirmed or predicted-advanced)
        # since the last audible-edge fired. The fresh-side-first-track gate
        # consults this to detect when audio context already contains audio
        # from a DIFFERENT track than the pick — in which case the wide
        # needle-drop boundary would sweep in prior-track audio and mis-label
        # it. Reset to set() on audible-edge (needle drop) and cleared on
        # source-flip / idle. See
        # docs/features/first-track-gate-misses-predicted-advance/.
        self.tracks_seen_since_audible_edge: set[str] = set()
        # Rolling deque of recent heartbeat level_db readings. Pushed by
        # on_heartbeat before recognition runs. Powers the dead-air
        # suppression gate in _compute_track_guess. Cleared on idle and
        # source-flip alongside the other rolling fields above.
        # See docs/features/llm-track-guess-suppress-on-dead-air/.
        self.recent_heartbeat_levels: collections.deque[float] = collections.deque(maxlen=5)
