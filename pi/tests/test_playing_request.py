"""POST /api/playing: the user says what is playing."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from unittest import mock

import pytest

from nowplaying import control
from nowplaying.history import corrections
from nowplaying.vinyl import promotion
from tests.test_pick_wiring import OTHER_RID, RID, _held, _pi

pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("play_db")]


async def test_a_track_is_shown_saved_and_held():
    with _pi() as pi:
        await pi.shazam("A2")
        cid = await pi.pick("A4")
        _held(pi, "A4")
        assert pi.shown["title"] == "Exquisite Dead Guy"
        assert (pi.shown["duration_seconds"], pi.shown["side"]) == (122, "A")
        assert pi.shown["pick"] == {"id": cid, "track_position": "A4"}
        assert [t["position"] for t in pi.shown["tracklist"]][:3] == ["A1", "A2", "A3"]
        saved = corrections.get(cid)
        assert (saved["kind"], saved["release_id"], saved["track_position"]) == ("pick", RID, "A4")
        assert saved["before"] == {
            "release_id": RID, "track_position": "A2", "artist": "They Might Be Giants",
            "title": "Till My Head Falls Off", "album": "Factory Showroom",
        }


async def test_a_record_that_is_not_on_screen_can_be_picked():
    with _pi() as pi:
        await pi.shazam("A2")
        await pi.pick("7", rid=3)
        _held(pi, "7")
        assert (pi.shown["release_id"], pi.shown["title"]) == (3, "Song 7")
    with _pi() as pi:  # and with nothing on screen
        cid = await pi.pick("A2")
        _held(pi, "A2")
        assert corrections.get(cid)["before"] is None


async def test_the_position_may_be_written_loosely():
    with _pi() as pi:
        await pi.pick(" a4 ")
        _held(pi, "A4")


async def test_only_a_record_keeps_the_title_when_it_has_it():
    with _pi() as pi:
        await pi.shazam("5", rid=OTHER_RID)
        start = pi.shown["track_started_at"]
        cid = await pi.record()
        assert (pi.shown["release_id"], pi.shown["track_position"]) == (RID, "A5")
        assert pi.shown["title"] == "Metal Detector"
        assert pi.shown["track_started_at"] == start
        assert pi.state.pick.track_position is None
        assert corrections.get(cid)["kind"] == "record"


async def test_only_a_record_shows_no_track_when_it_lacks_the_title():
    with _pi() as pi:
        await pi.shazam("9", rid=OTHER_RID)
        await pi.record()
        assert (pi.shown["release_id"], pi.shown["album"]) == (RID, "Factory Showroom")
        assert (pi.shown.get("title"), pi.shown.get("track_position")) == (None, None)
        assert len(pi.shown["tracklist"]) == 8
        await pi.miss(6)
        assert pi.shown["release_id"] == RID
        await pi.shazam("A2")
        assert pi.shown["track_position"] == "A2"
        assert pi.state.pick is not None


async def test_a_guess_that_is_refused_stays_away():
    with _pi() as pi:
        await pi.shazam("A3")
        await pi.pick("A4")
        pi.later(130)
        await pi.miss()
        assert pi.shown["guess"]["position"] == "A5"
        pi.state.pending_guess = {"position": "A5"}
        said = await pi.post(
            control.say_playing, {"not": {"release_id": RID, "track_position": "A5"}},
        )
        saved = corrections.get(said["correction_id"])
        assert (saved["kind"], saved["track_position"]) == ("refuse", "A5")
        assert pi.state.pending_guess is None
        assert pi.orch._guess_is_dismissed_for(pi.state, RID, "A5")
        assert pi.state.pick is None


@pytest.mark.parametrize("body", [
    ValueError("not json"), [], "x", {}, {"release_id": "1"}, {"release_id": True},
    {"release_id": RID, "track_position": 4}, {"release_id": RID, "track_position": " "},
    {"track_position": "A4"}, {"not": {"release_id": RID}}, {"not": "A4"},
])
async def test_a_request_that_makes_no_sense_changes_nothing(body):
    with _pi() as pi:
        await pi.shazam("A2")
        shown = pi.shown
        assert await pi.post(control.say_playing, body, status=400) == {
            "ok": False, "reason": "bad-request",
        }
        assert pi.shown is shown
        assert corrections.get(1) is None


@pytest.mark.parametrize("body, reason", [
    ({"release_id": 99}, "unknown-record"),
    ({"release_id": 99, "track_position": "A1"}, "unknown-record"),
    ({"release_id": RID, "track_position": "Z9"}, "unknown-track"),
    ({"not": {"release_id": 99, "track_position": "A1"}}, "unknown-record"),
    ({"not": {"release_id": RID, "track_position": "Z9"}}, "unknown-track"),
])
async def test_a_record_or_track_not_in_the_collection_is_refused(body, reason):
    with _pi() as pi:
        await pi.shazam("A2")
        assert await pi.post(control.say_playing, body, status=404) == {
            "ok": False, "reason": reason,
        }
        assert pi.state.pick is None
        assert corrections.get(1) is None


@pytest.mark.parametrize("source", ["airplay", "tv", "unknown"])
async def test_only_a_record_can_be_corrected(source):
    with _pi() as pi:
        pi.state.sonos_source = source
        assert await pi.post(
            control.say_playing, {"release_id": RID, "track_position": "A4"}, status=409,
        ) == {"ok": False, "reason": "not-a-record"}
        assert pi.state.pick is None


@pytest.mark.parametrize("body", [
    {"release_id": RID, "track_position": "A4"}, {"release_id": RID},
])
async def test_a_source_that_changes_while_the_correction_is_saved_wins(body):
    with _pi() as pi:
        await pi.shazam("A2")
        add = corrections.add

        def slow_add(*a, **kw):
            pi.state.sonos_source = "airplay"
            return add(*a, **kw)

        with mock.patch.object(corrections, "add", new=slow_add):
            assert await pi.post(control.say_playing, body, status=409) == {
                "ok": False, "reason": "not-a-record",
            }
        assert pi.state.pick is None
        assert pi.shown["track_position"] == "A2"
        assert corrections.get(1)["undone_at"] is not None


async def test_the_clips_before_a_pick_are_learned_under_it():
    with _pi(fingerprints=True) as pi:
        await pi.quiet()
        pi.later(40)
        with mock.patch.object(
            promotion, "schedule_backfill_promotions", new=mock.AsyncMock(),
        ) as learn:
            cid = await pi.pick("A1")
            await asyncio.sleep(0)
        said = learn.call_args.kwargs
        assert (said["track_position"], said["correction_id"]) == ("A1", cid)
        assert said["pin_unix_ts"] - said["audible_edge_unix_ts"] == pytest.approx(40, abs=1)



async def test_a_fresh_sides_first_track_counts_from_the_needle_however_long_ago():
    with _pi() as pi:
        await pi.orch._handle_capture_audible()
        edge = pi.state.recent_audible_edges[0]
        needle = datetime.now(timezone.utc) - timedelta(seconds=100)
        edge.update(ts_iso=needle.strftime("%Y-%m-%dT%H:%M:%SZ"), _ts_mono=-1e6)
        await pi.pick("A1")
        started = datetime.now(timezone.utc) - pi.state.pick.started_at
        assert started.total_seconds() == pytest.approx(100, abs=2)


async def test_forget_deletes_everything_learned_for_one_track(tmp_path):
    from nowplaying.vinyl import fingerprint
    from tests.test_fingerprint_by_correction import _wav

    with _pi() as pi:
        pi.fp_db = tmp_path / "fingerprint.db"
        fingerprint.init_db(pi.fp_db)
        fingerprint.add_ref(RID, "A4", 0.0, _wav(), pi.fp_db)
        fingerprint.add_ref(RID, "A4", 15.0, _wav(), pi.fp_db, correction_id=7)
        fingerprint.add_ref(RID, "A5", 0.0, _wav(), pi.fp_db)
        body = {"release_id": RID, "track_position": "A4"}
        assert await pi.post(control.forget, body) == {"ok": True, "forgotten": 2}
        assert await pi.post(control.forget, body) == {"ok": True, "forgotten": 0}
        assert fingerprint.count_refs_for_track(RID, "A5", pi.fp_db) == 1
        for bad in ({}, {"release_id": RID}, {"release_id": "1", "track_position": "A4"}, []):
            assert await pi.post(control.forget, bad, status=400) == {
                "ok": False, "reason": "bad-request",
            }
