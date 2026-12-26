"""A pick through the real orchestrator: nothing the Pi hears takes it off
the screen except the ways a pick ends."""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

import pytest

from nowplaying import control
from nowplaying.api.broadcaster import Broadcaster
from nowplaying.main import Orchestrator, State
from nowplaying.orchestrator import _sonos_handlers
from nowplaying.orchestrator._prediction_advance import _give_lengths
from nowplaying.vinyl import promotion
from nowplaying.vinyl.fingerprint import Hit
from nowplaying.vinyl.levels import CLIP_LENGTH_S

pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("play_db")]

RID, OTHER_RID = 1, 2
MUSIC = -20.0


def _tracks(*rows) -> list[dict]:
    return [
        {"position": p, "side": side, "title": t, "duration_seconds": s}
        for p, side, t, s in rows
    ]


RECORD = {
    "id": RID, "artist": "They Might Be Giants", "title": "Factory Showroom",
    "year": 1996, "label": "Elektra", "catno": "E1",
    "tracks": _tracks(
        ("A1", "A", "S-E-X-X-Y", 231), ("A2", "A", "Till My Head Falls Off", 174),
        ("A3", "A", "How Can I Sing Like a Girl", 272),
        ("A4", "A", "Exquisite Dead Guy", 122), ("A5", "A", "Metal Detector", 220),
        ("B1", "B", "New York City", 185), ("B2", "B", "Your Own Worst Enemy", None),
        ("B3", "B", "XTC vs. Adam Ant", 211),
    ),
}
OTHER_PRESSING = {
    **RECORD, "id": OTHER_RID, "title": "Factory Showroom (CD)",
    "tracks": _tracks(("5", None, "Metal Detector", 220), ("9", None, "Other", 100)),
}
NO_SIDES = {
    **RECORD, "id": 3,
    "tracks": _tracks(*((str(n), None, f"Song {n}", None) for n in range(1, 32))),
}
RECORDS = {r["id"]: r for r in (RECORD, OTHER_PRESSING, NO_SIDES)}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _parse(iso: str) -> datetime:
    return datetime.fromisoformat(iso.replace("Z", "+00:00"))


class Pi:
    """The orchestrator, fed as the capture process and Sonos feed it."""

    def __init__(self, *, fingerprints: bool = False) -> None:
        self.state = State()
        self.bcast = Broadcaster()
        self.orch = Orchestrator(
            state=self.state, bcast=self.bcast, sonos_coord=None,
            stop=asyncio.Event(), llm=mock.AsyncMock(enabled=False),
            fingerprint_enabled=fingerprints,
        )
        self.state.sonos_source = "vinyl"
        self.state.sonos_state = "PLAYING"
        self.plays: list[dict] = []
        self.fp_db = Path("/nonexistent/fingerprint.db")

    @property
    def shown(self) -> dict:
        return self.bcast._last or {}

    @contextlib.contextmanager
    def world(self):
        async def play(payload, extend_only=False):
            self.plays.append(json.loads(json.dumps(payload)))

        def release(release_id=None, mbid=None):
            return RECORDS.get(release_id)

        with (
            mock.patch("nowplaying.catalog.get_release", side_effect=release),
            mock.patch("nowplaying.discogs.catalog.get_release",
                       side_effect=RECORDS.get),
            mock.patch("nowplaying.history.record_play", new=play),
            mock.patch("nowplaying.control._shared._safe_art_fetch",
                       new=mock.AsyncMock()),
            mock.patch.object(_sonos_handlers, "signal_capture", return_value=True),
        ):
            yield self

    async def post(self, handler, body, *, status: int = 200) -> dict:
        req = mock.MagicMock()
        req.app = {
            "state": self.state, "broadcaster": self.bcast, "fp_db_path": self.fp_db,
        }
        req.json = mock.AsyncMock(
            **({"side_effect": body} if isinstance(body, Exception) else {"return_value": body}),
        )
        resp = await handler(req)
        assert resp.status == status, resp.text
        return json.loads(resp.text)

    async def pick(self, position: str, rid: int = RID) -> int:
        said = await self.post(
            control.say_playing, {"release_id": rid, "track_position": position},
        )
        assert said == {"ok": True, "correction_id": said["correction_id"]}
        return said["correction_id"]

    async def record(self, rid: int = RID) -> int:
        return (await self.post(control.say_playing, {"release_id": rid}))["correction_id"]

    async def undo(self, correction_id: int | None = None, **kw) -> dict:
        body = {} if correction_id is None else {"correction_id": correction_id}
        return await self.post(control.undo, body, **kw)

    async def shazam(self, position: str, rid: int = RID, *, taken_ago: float | None = None) -> None:
        rel = RECORDS[rid]
        row = next(t for t in rel["tracks"] if t["position"] == position)
        await self.orch._publish_shazam_match(
            {
                "ts": "2026-12-26T11:50:00Z",
                "match_method": "shazam", "release_id": rid, "artist": rel["artist"],
                "title": row["title"], "album": rel["title"],
                "track_position": position, "track_position_s": 20.0,
                "tracklist": rel["tracks"],
            },
            "vinyl", self._clip(taken_ago), MUSIC,
        )

    def _clip(self, taken_ago: float | None = None) -> Path:
        """The clip that ended ``taken_ago`` seconds ago; by default the one
        after the last, fifteen seconds of record later."""
        if taken_ago is None:
            taken_ago = 0
            if self.state.pick is not None:
                self.state.pick.picked_at -= timedelta(seconds=15)
        return Path(f"/clips/{int(time.time() - taken_ago)}_heartbeat.wav")

    async def fingerprint(self, position: str, wav: bytes | None = b"wav") -> bool:
        hit = Hit(1, RID, position, 200, 30.0)
        with mock.patch.object(
            self.orch, "_lookup_fingerprint_hit",
            new=mock.AsyncMock(return_value=([hit], wav)),
        ):
            return await self.orch._try_fingerprint_fallback(
                self._clip(), "vinyl", MUSIC,
            )

    async def miss(self, times: int = 1) -> None:
        for _ in range(times):
            await self.orch._handle_unmatched_heartbeat("vinyl", MUSIC)

    async def quiet(self, seconds: float = 6) -> None:
        self.orch._handle_capture_silent()
        self.state.quiet_began_at = _now() - timedelta(seconds=seconds)
        await self.orch._handle_capture_audible()

    async def sonos(self, source: str, **fields) -> None:
        await self.orch.on_sonos_event({
            "ts": "2026-12-26T11:50:00Z", "state": "PLAYING", "source": source,
            **fields,
        })

    def later(self, seconds: float) -> None:
        """Let time pass: every clock the record is on moves back instead."""
        d = timedelta(seconds=seconds)
        s = self.state
        for held in (s.pick, s.aside.pick if s.aside else None):
            if held is not None:
                held.picked_at -= d
                held.started_at -= d
        for tl in (s.side_timeline, s.aside.side_timeline if s.aside else None):
            if tl is not None:
                tl.started_at -= d
        if s.aside is not None:
            s.aside.left_at -= d
        if s.song_began_at is not None:
            s.song_began_at -= d


@contextlib.contextmanager
def _pi(**kw):
    pi = Pi(**kw)
    try:
        with pi.world():
            yield pi
    finally:
        if pi.state.idle_task is not None:
            pi.state.idle_task.cancel()


def _held(pi: Pi, position: str) -> None:
    assert pi.state.pick is not None
    assert pi.state.pick.track_position == position
    assert pi.shown["track_position"] == position
    assert pi.shown["match_method"] == "user-identified"
    assert pi.state.last_vinyl["track_position"] == position


# ── The four places that publish a match ─────────────────────────────


@pytest.mark.parametrize("path", ["shazam", "confirmation", "position-change", "blind"])
async def test_a_match_on_another_track_leaves_the_pick_on_screen(path):
    with _pi(fingerprints=True) as pi:
        await pi.pick("A4")
        timeline_start = pi.state.side_timeline.started_at
        for _ in range(4):
            if path == "shazam":
                await pi.shazam("A2")
            elif path == "confirmation":
                assert await pi.fingerprint("A2") is True
            elif path == "position-change":
                pi.state.fingerprint_anchor = {
                    "release_id": RID, "track_position": "A4", "monotonic_ts": 0.0,
                }
                assert await pi.fingerprint("A2") is True
                assert pi.state.fingerprint_anchor["track_position"] == "A4"
                pi.state.fingerprint_anchor = None
            else:
                assert await pi.orch._blind_hit_publish(
                    pi.state, "vinyl", Hit(1, RID, "A2", 200, 30.0), pi._clip(),
                ) is True
            _held(pi, "A4")
        s = pi.state
        assert s.fingerprint_anchor is None
        assert (s.side_timeline.position, s.side_timeline.started_at) == ("A4", timeline_start)
        assert (s.last_shazam_match_unix_ts, s.last_shazam_match_position) == (None, None)
        assert s.predicted_position is None
        assert {p["title"] for p in pi.plays} == {"Exquisite Dead Guy"}
        assert {p["pick"]["id"] for p in pi.plays} == {s.pick.correction_id}


@pytest.mark.parametrize("path", ["shazam", "fingerprint"])
async def test_the_next_track_heard_twice_ends_the_pick(path, caplog):
    caplog.set_level(logging.INFO)
    with _pi(fingerprints=True) as pi:
        await pi.pick("A4")
        hear = pi.shazam if path == "shazam" else pi.fingerprint
        await hear("A5")
        _held(pi, "A4")
        await hear("A5")
        assert pi.state.pick is None
        assert pi.shown["track_position"] == "A5"
        assert pi.shown["match_method"] == path
        assert "pick" not in pi.plays[-1]
        assert pi.state.side_timeline.position == "A5"
        assert "pick ended: reason=next-track" in caplog.text


async def test_the_next_track_on_another_pressing_counts_too():
    with _pi() as pi:
        await pi.pick("A4")
        await pi.shazam("5", rid=OTHER_RID)
        _held(pi, "A4")
        await pi.shazam("5", rid=OTHER_RID)
        assert pi.state.pick is None
        assert pi.shown["title"] == "Metal Detector"


async def test_the_picks_of_december_26_hold():
    with _pi() as pi:
        await pi.pick("8", rid=3)
        for _ in range(3):
            await pi.shazam("5", rid=3)
        _held(pi, "8")
        await pi.pick("12", rid=3)
        for _ in range(4):
            await pi.shazam("7", rid=3)
        _held(pi, "12")


async def test_clips_from_before_the_pick_do_not_end_it():
    with _pi() as pi:
        await pi.pick("A4")
        await pi.shazam("A5", taken_ago=20)
        await pi.shazam("A5", taken_ago=10)
        _held(pi, "A4")


async def test_a_clip_that_straddles_the_pick_does_not_count_against_it():
    """A clip's name is when it ended; its first seconds are older."""
    with _pi() as pi:
        await pi.pick("A4")
        pi.state.pick.picked_at = _now() - timedelta(seconds=CLIP_LENGTH_S - 1)
        for _ in range(3):
            await pi.shazam("A5", taken_ago=0)
        _held(pi, "A4")
        assert pi.state.pick.run == 0


async def test_a_clip_that_starts_just_after_the_pick_counts():
    with _pi() as pi:
        await pi.pick("A4")
        pi.state.pick.picked_at = _now() - timedelta(seconds=CLIP_LENGTH_S + 1.5)
        await pi.shazam("A5", taken_ago=0)
        assert pi.state.pick.run == 1
        await pi.shazam("A5", taken_ago=0)
        assert pi.state.pick is None
        assert pi.shown["track_position"] == "A5"


async def test_after_a_quiet_any_track_heard_twice_ends_the_pick(caplog):
    caplog.set_level(logging.INFO)
    with _pi() as pi:
        await pi.pick("A3")  # 272 s long, so this quiet is no gap
        await pi.quiet()
        await pi.shazam("B1")
        _held(pi, "A3")
        await pi.shazam("B1")
        assert pi.state.pick is None
        assert pi.shown["track_position"] == "B1"
        assert "pick ended: reason=after-quiet" in caplog.text


# ── Nothing else moves the screen ────────────────────────────────────


@pytest.mark.parametrize("position", ["A4", "B2"])
async def test_misses_change_nothing_while_a_pick_holds(position):
    with _pi(fingerprints=True) as pi:
        await pi.pick(position)
        pi.state.last_vinyl_confidence_set_at = -1e6
        with mock.patch.object(
            pi.orch, "_lookup_fingerprint_hit",
            new=mock.AsyncMock(return_value=([], None)),
        ):
            for _ in range(12):
                await pi.orch._handle_non_shazam_heartbeat(
                    "unmatched", pi._clip(), "vinyl", MUSIC,
                )
        _held(pi, position)
        assert pi.state.pending_guess is None


async def test_a_prediction_and_needs_id_are_refused_while_a_pick_holds():
    with _pi() as pi:
        await pi.pick("A4")
        assert await pi.orch._try_advance_prediction(
            pi.state, "vinyl", pi.bcast, target_track_position="B1",
        ) is False
        await pi.orch._publish_needs_id("vinyl", MUSIC)
        _held(pi, "A4")


async def test_a_sonos_event_shows_the_pick_again():
    with _pi() as pi:
        await pi.shazam("A2")
        await pi.pick("A4")
        await pi.sonos("vinyl")
        _held(pi, "A4")


@pytest.mark.parametrize("position", ["A4", "B2"])
async def test_sound_with_no_quiet_before_it_never_ends_a_pick(position):
    """Resuming capture sends one, and so does a dip too short to report."""
    with _pi() as pi:
        await pi.pick(position)
        pi.later(70)  # where a gap would count as the end of A4
        await pi.orch._handle_capture_audible()
        _held(pi, position)
        assert pi.state.side_timeline.position == position


async def test_a_pick_made_while_a_match_is_being_published_is_not_covered_by_it():
    with _pi(fingerprints=True) as pi:
        await pi.shazam("A3")

        def tap_during_the_read(*_a, **_kw) -> bool:
            asyncio.run_coroutine_threadsafe(pi.pick("A4"), loop).result(5)
            return False

        loop = asyncio.get_running_loop()
        pi.state.fingerprint_anchor = {
            "release_id": RID, "track_position": "A3", "duration_seconds": 272,
            "monotonic_ts": loop.time(), "last_matched_ref_position_s": 30.0,
        }
        with mock.patch.object(
            promotion, "should_promote_for_coverage", side_effect=tap_during_the_read,
        ):
            await pi.fingerprint("A3")
        _held(pi, "A4")
        assert pi.state.side_timeline.position == "A4"


# ── The ways a pick ends ─────────────────────────────────────────────


async def test_a_gap_ends_the_pick_and_nothing_more_is_learned_under_it(caplog):
    caplog.set_level(logging.INFO)
    with _pi(fingerprints=True) as pi:
        await pi.pick("A4")
        pi.later(75)
        await pi.quiet()
        assert pi.state.pick is None
        assert pi.shown["track_position"] == "A5"
        assert pi.shown["match_method"] == "predicted"
        assert "pick ended: reason=gap" in caplog.text
        with (
            mock.patch.object(promotion, "should_promote_for_coverage", return_value=True),
            mock.patch.object(promotion, "maybe_promote", new=mock.AsyncMock()) as save,
        ):
            await pi.orch._schedule_coverage_promotion(b"wav", MUSIC)
            await asyncio.sleep(0)
        save.assert_not_called()


async def test_the_next_track_is_a_guess_when_the_length_is_up(caplog):
    caplog.set_level(logging.INFO)
    with _pi() as pi:
        await pi.pick("A4")
        started = pi.state.pick.started_at
        left = 122 - (_now() - started).total_seconds()
        pi.later(left - 2)
        await pi.miss()
        _held(pi, "A4")
        pi.later(3)
        await pi.miss()
        assert pi.state.pick is None
        assert pi.shown["track_position"] == "A5"
        assert pi.shown["match_method"] == "predicted"
        assert pi.shown["guess"]["position"] == "A5"
        # A5 started when A4 ended, a second ago.
        assert (_now() - _parse(pi.shown["track_started_at"])).total_seconds() < 4
        assert "pick ended: reason=length" in caplog.text


async def _feed_loop_turns(pi: Pi, turns: int = 2) -> None:
    done = 0

    async def refresh() -> bool:
        nonlocal done
        done += 1
        if done == turns:
            pi.orch.stop.set()
        return False

    with (
        mock.patch.object(pi.bcast, "refresh", new=refresh),
        mock.patch("nowplaying.orchestrator._class.FEED_REFRESH_S", 0.01),
    ):
        await asyncio.wait_for(pi.orch.feed_loop(), 2)


async def test_the_length_ends_a_pick_while_recognition_keeps_failing(caplog):
    caplog.set_level(logging.INFO)
    with _pi() as pi:
        await pi.pick("A4")
        pi.later(110)
        with mock.patch(
            "recognize_proto.recognize", new=mock.AsyncMock(side_effect=OSError("offline")),
        ):
            for _ in range(3):
                await pi.orch.on_heartbeat(pi._clip(), MUSIC)
        started = pi.state.pick.started_at
        assert (_now() - started).total_seconds() > 122
        await _feed_loop_turns(pi)
        assert pi.state.pick is None
        assert (pi.shown["track_position"], pi.shown["match_method"]) == ("A5", "predicted")
        assert _parse(pi.shown["track_started_at"]) == (
            started + timedelta(seconds=122)
        ).replace(microsecond=0)
        assert "pick ended: reason=length" in caplog.text


@pytest.mark.parametrize("by", ["clock", "heartbeat"])
@pytest.mark.parametrize("why", ["STOPPED", "PAUSED_PLAYBACK", "quiet"])
async def test_a_pick_that_ends_while_nothing_plays_moves_nothing_on(why, by):
    with _pi() as pi:
        await pi.pick("A4")
        if why == "quiet":
            pi.orch._handle_capture_silent()
        else:
            await pi.sonos("vinyl", state=why)
        on_screen = pi.shown["state"]
        assert on_screen == ("PLAYING" if why == "quiet" else why)
        pi.plays.clear()
        pi.later(130)
        if by == "clock":
            await _feed_loop_turns(pi)
        else:
            await pi.miss()
        assert pi.state.pick is None
        assert (pi.shown["state"], pi.shown["track_position"]) == (on_screen, "A4")
        assert pi.plays == []
        if why != "quiet":
            await pi.sonos("vinyl")
            await pi.miss()
            assert (pi.shown["state"], pi.shown["track_position"]) == ("PLAYING", "A5")


async def test_a_length_that_arrives_after_the_song_has_passed_it_ends_the_pick():
    with _pi() as pi:
        await pi.pick("B2")
        pi.later(200)
        await _feed_loop_turns(pi)
        _held(pi, "B2")
        pi.orch.stop.clear()
        _give_lengths(pi.state, RID, {"B2": 150})
        await _feed_loop_turns(pi)
        assert pi.state.pick is None
        assert pi.shown["track_position"] == "B3"


async def test_the_clock_and_a_heartbeat_together_move_on_one_track():
    with _pi() as pi:
        await pi.pick("A3")
        pi.later(280)
        await asyncio.gather(_feed_loop_turns(pi, 3), pi.miss(), pi.miss())
        assert pi.state.side_timeline.position == "A4"
        assert pi.shown["track_position"] == "A4"
        assert {p["track_position"] for p in pi.plays} == {"A4"}


async def test_with_no_side_to_follow_the_clock_ends_the_pick_and_the_song_stays():
    with _pi() as pi:
        await pi.pick("5", rid=OTHER_RID)
        pi.later(300)
        await _feed_loop_turns(pi)
        assert pi.state.pick is None
        assert pi.shown["track_position"] == "5"


async def test_the_last_track_of_a_side_stays_after_its_length():
    with _pi() as pi:
        await pi.pick("A5")
        pi.later(400)
        await pi.miss(4)
        assert pi.state.pick is None
        assert pi.shown["track_position"] == "A5"


async def test_a_match_after_the_length_is_shown_at_once():
    with _pi() as pi:
        await pi.pick("A4")
        pi.later(130)
        await pi.shazam("A5")
        assert pi.state.pick is None
        assert (pi.shown["track_position"], pi.shown["match_method"]) == ("A5", "shazam")


async def test_the_record_stopping_ends_the_pick(caplog):
    caplog.set_level(logging.INFO)
    with _pi() as pi:
        await pi.pick("A4")
        await pi.orch._idle_after_delay(0, "vinyl")
        assert pi.state.pick is None
        assert pi.shown["state"] == "STOPPED"
        assert "pick ended: reason=stopped" in caplog.text


async def test_picking_again_replaces_the_pick():
    with _pi() as pi:
        await pi.pick("A2")
        first = pi.state.pick.correction_id
        await pi.pick("A4")
        _held(pi, "A4")
        assert pi.state.pick.correction_id != first


# ── Another source in between ────────────────────────────────────────


@pytest.mark.parametrize("position", ["A3", "B2"])  # with a length and without
async def test_a_pick_comes_back_with_the_turntable(position):
    with _pi() as pi:
        await pi.pick(position)
        kept = pi.state.pick
        await pi.sonos("airplay", title="Something", artist="Someone")
        assert pi.shown["title"] == "Something"
        assert pi.state.pick is None
        pi.later(20)
        await pi.sonos("vinyl")
        _held(pi, position)
        assert pi.state.pick is kept
        assert pi.state.side_timeline.position == position
        # What resuming capture sends.
        await pi.orch._handle_capture_audible()
        await pi.miss(3)
        _held(pi, position)


@pytest.mark.parametrize("position", ["A3", "B2"])
async def test_a_pick_is_gone_after_two_minutes_of_another_source(position, caplog):
    caplog.set_level(logging.INFO)
    with _pi() as pi:
        await pi.pick(position)
        await pi.sonos("airplay", title="Something", artist="Someone")
        pi.later(121)
        await pi.sonos("vinyl")
        assert pi.state.pick is None
        assert pi.state.last_vinyl is None
        assert pi.shown.get("title") is None
        assert "pick ended: reason=source" in caplog.text


async def test_a_pick_whose_song_ended_meanwhile_does_not_come_back():
    with _pi() as pi:
        await pi.pick("A4")
        await pi.sonos("airplay", title="Something", artist="Someone")
        pi.later(100)
        await pi.sonos("vinyl")
        assert pi.state.pick is None
        assert pi.shown.get("title") is None


async def test_a_record_that_stopped_meanwhile_still_goes_idle():
    """Capture reported its silence while the other source played, and will
    not report it again."""
    with _pi() as pi:
        await pi.pick("B2")
        await pi.sonos("airplay", title="Something", artist="Someone")
        with mock.patch.object(_sonos_handlers, "VINYL_IDLE_DELAY_S", 0.01):
            await pi.sonos("vinyl")
        _held(pi, "B2")
        await asyncio.sleep(0.05)
        assert pi.state.pick is None
        assert pi.shown["state"] == "STOPPED"


async def test_music_after_the_return_calls_off_going_idle():
    with _pi() as pi:
        await pi.pick("B2")
        await pi.sonos("airplay", title="Something", artist="Someone")
        await pi.sonos("vinyl")
        timer = pi.state.idle_task
        pi.orch._retract_pending_idle_for_music(MUSIC)
        assert timer.cancelling()
        assert pi.state.idle_task is None


async def test_a_pick_survives_passing_through_two_sources():
    with _pi() as pi:
        await pi.pick("A3")
        await pi.sonos("airplay", title="Something", artist="Someone")
        await pi.sonos("tv")
        await pi.sonos("tv")
        pi.later(20)
        await pi.sonos("vinyl")
        _held(pi, "A3")


# ── How far in the song is ───────────────────────────────────────────


async def test_a_pick_counts_from_the_gap_that_began_its_song():
    """The gap ended nine seconds before the pick; the first miss after the
    last match was 228 seconds before it."""
    with _pi(fingerprints=True) as pi:
        await pi.shazam("A3")
        pi.state.side_timeline.started_at = _now() - timedelta(seconds=270)
        await pi.quiet()
        assert pi.shown["track_position"] == "A4"
        pi.state.last_unmatched_after_match_unix_ts = int(time.time() - 228)
        pi.later(9)
        gap_ended = pi.state.song_began_at
        with mock.patch.object(
            promotion, "schedule_backfill_promotions", new=mock.AsyncMock(),
        ) as before:
            await pi.pick("A4")
            await asyncio.sleep(0)
        assert pi.state.pick.started_at == gap_ended
        assert before.call_args.kwargs["audible_edge_unix_ts"] == int(gap_ended.timestamp())
        assert before.call_args.kwargs["correction_id"] == pi.state.pick.correction_id
        with (
            mock.patch.object(promotion, "should_promote_for_coverage", return_value=True),
            mock.patch.object(promotion, "maybe_promote", new=mock.AsyncMock()) as save,
        ):
            await pi.orch._schedule_coverage_promotion(b"wav", MUSIC)
            await asyncio.sleep(0)
        assert save.call_args.kwargs["track_position_s"] == pytest.approx(9, abs=1)
        assert save.call_args.kwargs["track_position"] == "A4"
        assert save.call_args.kwargs["correction_id"] == pi.state.pick.correction_id


async def test_the_first_sound_of_a_side_begins_a_song():
    with _pi() as pi:
        await pi.quiet()
        pi.later(100)
        await pi.shazam("A1")  # names the song that began; it isn't another
        assert pi.state.song_began_at is not None
        await pi.pick("A1")
        assert (_now() - pi.state.pick.started_at).total_seconds() == pytest.approx(100, abs=1)


async def test_sound_that_only_resumed_begins_no_song():
    with _pi() as pi:
        await pi.orch._handle_capture_audible()
        assert pi.state.song_began_at is None


async def test_a_match_on_another_track_or_a_run_out_forgets_when_the_song_began():
    with _pi() as pi:
        await pi.quiet()
        await pi.shazam("A1")
        await pi.shazam("A2")
        assert pi.state.song_began_at is None

    with _pi() as pi:
        await pi.quiet()
        await pi.shazam("A1")
        pi.later(232)
        await pi.miss()
        assert pi.shown["track_position"] == "A2"
        assert pi.state.song_began_at is None


async def test_a_start_that_belongs_to_the_song_before_is_not_used():
    """A2 is picked as it starts, before a miss has let A1 run out. Counted
    from A1's start, its time would be up at once."""
    with _pi() as pi:
        await pi.quiet()
        await pi.shazam("A1")
        pi.later(225)
        await pi.pick("A2")
        assert (_now() - pi.state.pick.started_at).total_seconds() < 60
        await pi.miss(3)
        _held(pi, "A2")


async def test_a_gap_that_belongs_to_a_boundary_already_passed_moves_the_picks_start():
    with _pi() as pi:
        await pi.shazam("A3")
        pi.state.side_timeline.started_at = _now() - timedelta(seconds=280)
        await pi.miss()  # A3 has run out: A4 is guessed, eight seconds in
        assert pi.shown["track_position"] == "A4"
        await pi.pick("A4")
        await pi.quiet()
        _held(pi, "A4")
        assert (_now() - pi.state.pick.started_at).total_seconds() < 1
        assert pi.state.song_began_at == pi.state.pick.started_at


# ── Only the record was named ────────────────────────────────────────


async def test_a_picked_record_holds_while_its_tracks_are_followed():
    with _pi() as pi:
        await pi.shazam("5", rid=OTHER_RID)
        await pi.record()
        assert pi.state.pick.track_position is None
        assert pi.shown["release_id"] == RID
        assert pi.shown["title"] == "Metal Detector"
        # The other pressing named again is still this record's track.
        await pi.shazam("5", rid=OTHER_RID)
        assert (pi.shown["release_id"], pi.shown["track_position"]) == (RID, "A5")
        assert pi.shown["album"] == "Factory Showroom"
        await pi.shazam("A2")
        assert pi.shown["track_position"] == "A2"
        for _ in range(3):
            await pi.shazam("9", rid=OTHER_RID)
        assert (pi.shown["release_id"], pi.shown["track_position"]) == (RID, "A2")
        assert pi.state.pick is not None


async def test_a_picked_record_holds_through_a_gap_and_follows_it():
    with _pi() as pi:
        await pi.shazam("A4")
        await pi.record()
        pi.later(105)
        await pi.quiet()
        assert pi.shown["track_position"] == "A5"
        assert pi.state.pick is not None
        await pi.miss(6)
        assert pi.shown["release_id"] == RID


async def test_picking_only_the_record_keeps_the_songs_start():
    with _pi() as pi:
        await pi.shazam("A4")
        shown_start = pi.shown["track_started_at"]
        await pi.record()
        assert pi.shown["track_started_at"] == shown_start
