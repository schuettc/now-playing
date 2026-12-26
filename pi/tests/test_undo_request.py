"""POST /api/undo: take a correction back, with what was learned from it."""
from __future__ import annotations

import asyncio
import time
from datetime import timedelta
from unittest import mock

import pytest

from nowplaying import control
from nowplaying.history import corrections, queries
from nowplaying.history import db as histdb
from nowplaying.vinyl import fingerprint, promotion
from nowplaying.vinyl.fingerprint import Hit
from tests.test_fingerprint_by_correction import _wav
from tests.test_pick_wiring import OTHER_RID, RID, _held, _pi

pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("play_db")]

NO_TIME = ("ts",)


def _screen(pi) -> dict:
    return {k: v for k, v in pi.shown.items() if k not in NO_TIME}


@pytest.fixture
def learned(tmp_path, monkeypatch):
    monkeypatch.setattr(fingerprint, "_undone_corrections", set())
    path = tmp_path / "fingerprint.db"
    fingerprint.init_db(path)
    return path


def _save_plays(pi) -> None:
    """Write what the orchestrator recorded into the history."""
    for payload in pi.plays:
        histdb._record_play_sync(payload)
    pi.plays.clear()


# ── The screen ───────────────────────────────────────────────────────


async def test_undo_puts_back_exactly_what_was_there():
    with _pi() as pi:
        await pi.shazam("A2")
        before, timeline = _screen(pi), pi.state.side_timeline
        kept = (timeline.position, timeline.started_at)
        cid = await pi.pick("A4")
        await pi.shazam("A2")
        assert await pi.undo() == {"ok": True, "correction_id": cid}
        assert _screen(pi) == before
        assert pi.state.pick is None
        tl = pi.state.side_timeline
        assert (tl.position, tl.started_at) == kept
        await pi.shazam("A2")
        assert pi.shown["match_method"] == "shazam"


async def test_undo_puts_a_guess_back():
    with _pi() as pi:
        await pi.shazam("A3")
        await pi.pick("A4")
        pi.later(130)
        await pi.miss()
        before = _screen(pi)
        assert before["match_method"] == "predicted"
        await pi.pick("B1")
        await pi.undo()
        assert _screen(pi) == before
        assert pi.state.predicted_position["track_position"] == "A5"


async def test_two_picks_and_two_undos_return_to_the_start():
    with _pi() as pi:
        await pi.shazam("A2")
        start = _screen(pi)
        first = await pi.pick("A3")
        after_first, clock = _screen(pi), pi.state.pick.started_at
        second = await pi.pick("B2")
        assert (await pi.undo())["correction_id"] == second
        assert _screen(pi) == after_first
        assert (pi.state.pick.correction_id, pi.state.pick.started_at) == (first, clock)
        await pi.shazam("A2")
        _held(pi, "A3")
        assert (await pi.undo())["correction_id"] == first
        assert _screen(pi) == start
        assert await pi.undo(status=409) == {"ok": False, "reason": "nothing-to-undo"}


async def test_an_earlier_pick_whose_time_is_up_does_not_come_back():
    with _pi() as pi:
        await pi.shazam("A2")
        await pi.pick("A4")
        await pi.pick("B2")
        pi.state.undo_stack[-1].pick.started_at -= timedelta(seconds=130)
        await pi.undo()
        assert pi.state.pick is None
        assert pi.shown["track_position"] == "A4"
        assert "pick" not in pi.shown


async def test_an_earlier_pick_undone_by_its_id_leaves_the_later_one():
    with _pi() as pi:
        await pi.shazam("A2")
        start = _screen(pi)
        first = await pi.pick("A3")
        second = await pi.pick("B2")
        await pi.undo(first)
        _held(pi, "B2")
        assert (await pi.undo())["correction_id"] == second
        assert _screen(pi) == start
        assert pi.state.pick is None


async def test_with_nothing_there_before_the_pi_identifies_again():
    with _pi() as pi:
        await pi.pick("A4")
        await pi.undo()
        assert (pi.shown["state"], pi.shown["source"]) == ("PLAYING", "vinyl")
        assert (pi.shown.get("title"), pi.shown["match_method"]) == (None, "unmatched")
        assert pi.state.last_vinyl is None


async def test_undoing_a_record_and_a_refusal():
    with _pi() as pi:
        await pi.shazam("5", rid=OTHER_RID)
        before = _screen(pi)
        await pi.record()
        await pi.undo()
        assert _screen(pi) == before
        assert pi.state.pick is None

        said = await pi.post(
            control.say_playing, {"not": {"release_id": RID, "track_position": "A5"}},
        )
        assert pi.orch._guess_is_dismissed_for(pi.state, RID, "A5")
        assert await pi.undo() == said
        assert not pi.orch._guess_is_dismissed_for(pi.state, RID, "A5")
        assert _screen(pi) == before


def _slowly(name: str):
    """The corrections function, taking long enough for another request to
    get in."""
    real = getattr(corrections, name)

    def slow(*a, **kw):
        time.sleep(0.1)
        return real(*a, **kw)

    return mock.patch.object(corrections, name, new=slow)


async def test_two_picks_at_once_each_keep_what_the_other_left():
    with _pi() as pi:
        await pi.shazam("A2")
        with _slowly("add"):
            first, second = await asyncio.gather(pi.pick("A3"), pi.pick("B2"))
        kept = {b.correction_id: b.shown for b in pi.state.undo_stack}
        assert list(kept) == [first, second]
        for cid, shown in kept.items():
            assert corrections.get(cid)["before"]["title"] == shown["title"]
        assert corrections.get(second)["before"]["pick"] == first


async def test_a_match_while_a_pick_is_saved_leaves_one_way_back():
    with _pi() as pi:
        await pi.shazam("A2")
        with _slowly("add"):
            picking = asyncio.create_task(pi.pick("B2"))
            await asyncio.sleep(0.05)
            await pi.shazam("A3")
            cid = await picking
        kept = pi.state.undo_stack[-1]
        assert corrections.get(cid)["before"]["title"] == kept.shown["title"]
        assert kept.last_vinyl["title"] == kept.shown["title"]


async def test_a_pick_made_during_an_undo_waits_for_it():
    with _pi() as pi:
        await pi.shazam("A2")
        await pi.pick("A3")
        with _slowly("mark_undone"):
            _, cid = await asyncio.gather(pi.undo(), pi.pick("B2"))
        assert corrections.get(cid)["before"]["title"] == "Till My Head Falls Off"
        _held(pi, "B2")


async def test_undo_goes_back_to_a_record_whose_track_is_not_known():
    with _pi() as pi:
        await pi.shazam("9", rid=OTHER_RID)
        start = _screen(pi)
        first = await pi.record()
        before = _screen(pi)
        assert (before["album"], before["title"]) == ("Factory Showroom", None)
        await pi.pick("A4")
        await pi.undo()
        assert _screen(pi) == before
        assert pi.state.pick.correction_id == first
        await pi.undo()
        assert _screen(pi) == start


async def test_a_record_can_be_undone_after_its_track_was_found():
    with _pi() as pi:
        cid = await pi.record()
        await pi.shazam("A1")
        await pi.shazam("A2")  # the next song
        await pi.undo(cid)
        assert pi.state.pick is None
        assert pi.shown["track_position"] == "A2"


@pytest.mark.parametrize("way", ["length", "gap", "next", "stopped"])
async def test_after_the_song_the_screen_is_left_alone(way):
    with _pi() as pi:
        await pi.shazam("A3")
        cid = await pi.pick("A4")
        if way == "length":
            pi.later(130)
            await pi.miss()
        elif way == "gap":
            pi.later(75)
            await pi.quiet()
        elif way == "next":
            await pi.shazam("A5")
            await pi.shazam("A5")
        else:
            await pi.orch._idle_after_delay(0, "vinyl")
        shown = pi.shown
        assert await pi.undo(status=409) == {"ok": False, "reason": "nothing-to-undo"}
        assert (await pi.undo(cid))["ok"] is True
        assert pi.shown is shown
        assert corrections.get(cid)["undone_at"] is not None


async def test_refusals():
    with _pi() as pi:
        assert await pi.undo(status=409) == {"ok": False, "reason": "nothing-to-undo"}
        assert await pi.undo(41, status=404) == {"ok": False, "reason": "unknown-correction"}
        cid = await pi.pick("A4")
        await pi.undo(cid)
        assert await pi.undo(cid, status=409) == {"ok": False, "reason": "already-undone"}
        for bad in (ValueError("not json"), [], {"correction_id": "1"}, {"correction_id": True}):
            assert await pi.post(control.undo, bad, status=400) == {
                "ok": False, "reason": "bad-request",
            }


# ── A clip being recognized meanwhile ────────────────────────────────


async def _scan(pi, position: str, meanwhile) -> bool:
    """A fingerprint scan that hits ``position``, with ``meanwhile`` done
    before it answers."""
    async def look_up(*_a, **_kw):
        await meanwhile()
        return [Hit(1, RID, position, 200, 30.0)], b"wav"

    with mock.patch.object(pi.orch, "_lookup_fingerprint_hit", new=look_up):
        return await pi.orch._try_fingerprint_fallback(pi._clip(), "vinyl", -20.0)


@pytest.mark.parametrize("before", ["A2", None])
async def test_a_scan_running_when_undo_arrives_does_not_bring_the_track_back(before):
    with _pi(fingerprints=True) as pi:
        if before:
            await pi.shazam(before)
        await pi.pick("A4")
        assert await _scan(pi, "A4", pi.undo) is True
        assert pi.shown.get("track_position") == before
        assert (pi.state.last_vinyl or {}).get("track_position") == before
        assert pi.state.unmatched_streak == 0


async def test_a_blind_scan_running_when_a_pick_comes_and_goes_is_dropped():
    async def pick_and_undo():
        await pi.pick("A4")
        await pi.undo()

    with _pi(fingerprints=True) as pi:
        assert await _scan(pi, "A4", pick_and_undo) is True
        assert pi.shown.get("title") is None
        assert pi.state.last_vinyl is None


async def test_a_clip_at_shazam_when_undo_arrives_is_shown_but_not_under_the_pick():
    with _pi() as pi:
        cid = await pi.pick("A4")

        async def recognize(*_a, **_kw):
            await pi.undo()
            return {
                "ts": "2026-12-26T11:50:00Z", "match_method": "shazam",
                "release_id": RID, "artist": "They Might Be Giants",
                "title": "Exquisite Dead Guy", "track_position": "A4",
                "track_position_s": 20.0,
            }

        with mock.patch("recognize_proto.recognize", new=recognize):
            await pi.orch.on_heartbeat(pi._clip(), -20.0)
        assert corrections.get(cid)["undone_at"] is not None
        assert (pi.shown["title"], pi.shown["match_method"]) == ("Exquisite Dead Guy", "shazam")
        _save_plays(pi)
        assert [r["match_method"] for r in queries.recent()] == ["shazam"]


# ── A pick set aside ─────────────────────────────────────────────────


@pytest.mark.parametrize("by_id", [True, False])
async def test_a_pick_set_aside_is_undone_too(by_id):
    with _pi() as pi:
        await pi.shazam("A2")
        cid = await pi.pick("A3")
        await pi.sonos("airplay", title="Something", artist="Someone")
        assert await pi.undo(cid if by_id else None) == {"ok": True, "correction_id": cid}
        assert pi.shown["title"] == "Something"
        await pi.sonos("vinyl")
        assert pi.state.pick is None
        assert pi.shown.get("title") is None


async def test_the_pick_before_one_set_aside_comes_back_with_the_turntable():
    with _pi() as pi:
        await pi.pick("A3")
        second = await pi.pick("B2")
        await pi.sonos("airplay", title="Something", artist="Someone")
        assert (await pi.undo())["correction_id"] == second
        assert pi.shown["title"] == "Something"
        await pi.sonos("vinyl")
        _held(pi, "A3")
        # And can still be undone itself.
        await pi.undo()
        assert pi.state.pick is None


# ── What was saved and learned ───────────────────────────────────────


async def test_undo_restores_the_plays_and_the_fingerprints(learned):
    with _pi() as pi:
        pi.fp_db = learned
        await pi.shazam("A2")
        cid = await pi.pick("A4")
        await pi.shazam("A2")
        _save_plays(pi)
        fingerprint.add_ref(RID, "A4", 0.0, _wav(), learned)
        fingerprint.add_ref(RID, "A4", 15.0, _wav(), learned, correction_id=cid)
        assert {r["title"] for r in queries.recent()} == {
            "Exquisite Dead Guy", "Till My Head Falls Off",
        }
        await pi.undo()
        assert [r["title"] for r in queries.recent()] == ["Till My Head Falls Off"] * 2
        assert fingerprint.count_refs_for_track(RID, "A4", learned) == 1


async def test_after_the_song_the_plays_and_fingerprints_are_still_restored(learned):
    with _pi() as pi:
        pi.fp_db = learned
        cid = await pi.pick("A4")
        await pi.shazam("A2")
        _save_plays(pi)
        fingerprint.add_ref(RID, "A4", 15.0, _wav(), learned, correction_id=cid)
        await pi.shazam("A5")
        await pi.shazam("A5")
        assert pi.state.pick is None
        await pi.undo(cid)
        assert queries.recent() == []  # nothing was shown before it
        assert fingerprint.count_refs_for_track(RID, "A4", learned) == 0


async def test_the_plays_of_two_undone_picks_go_back_to_the_start():
    for order in ((1, 0), (0, 1)):
        with _pi() as pi:
            await pi.shazam("A2")
            cids = [await pi.pick("A3")]
            await pi.shazam("A2")
            cids.append(await pi.pick("B2"))
            await pi.shazam("A2")
            _save_plays(pi)
            assert {r["title"] for r in queries.recent()} == {
                "Your Own Worst Enemy", "How Can I Sing Like a Girl",
                "Till My Head Falls Off",
            }
            for i in order:
                await pi.undo(cids[i])
            assert {r["title"] for r in queries.recent()} == {"Till My Head Falls Off"}


def _saved(pi) -> list[tuple]:
    _save_plays(pi)
    with histdb._conn() as conn:
        return [tuple(r) for r in conn.execute(
            "SELECT release_id, title FROM plays_fixed WHERE removed = 0 ORDER BY id",
        )]


async def test_undoing_a_record_leaves_later_songs_as_they_were_heard():
    with _pi() as pi:
        await pi.shazam("9", rid=OTHER_RID)
        cid = await pi.record()  # which has no such title
        await pi.shazam("A1")
        await pi.shazam("A2")
        heard = [(OTHER_RID, "Other"), (RID, "S-E-X-X-Y"), (RID, "Till My Head Falls Off")]
        assert _saved(pi) == heard
        await pi.undo(cid)
        assert _saved(pi) == heard


async def test_undoing_a_record_picked_with_nothing_named_keeps_what_was_heard():
    with _pi() as pi:
        await pi.record()
        await pi.shazam("A1")
        _save_plays(pi)
        await pi.undo()
        assert _saved(pi) == [(RID, "S-E-X-X-Y")]


async def test_undoing_a_record_puts_the_song_it_was_picked_on_back():
    with _pi() as pi:
        await pi.shazam("5", rid=OTHER_RID)
        cid = await pi.record()  # Metal Detector stays on screen, as A5
        await pi.miss()
        await pi.shazam("5", rid=OTHER_RID)
        assert _saved(pi) == [(OTHER_RID, "Metal Detector"), (RID, "Metal Detector")]
        await pi.shazam("A2")
        await pi.shazam("A5")  # played again later
        _save_plays(pi)
        await pi.undo(cid)
        assert _saved(pi) == [
            (OTHER_RID, "Metal Detector"), (OTHER_RID, "Metal Detector"),
            (RID, "Till My Head Falls Off"), (RID, "Metal Detector"),
        ]


async def test_a_clip_being_saved_when_undo_arrives_leaves_nothing(learned):
    with _pi() as pi:
        pi.fp_db = learned
        cid = await pi.pick("A4")
        reading = asyncio.Event()
        fingerprint_of = fingerprint._fingerprint
        loop = asyncio.get_running_loop()

        def slow(wav: bytes):
            got = fingerprint_of(wav)
            loop.call_soon_threadsafe(reading.set)
            # Undo runs whole while this clip waits to be written.
            asyncio.run_coroutine_threadsafe(pi.undo(), loop).result(5)
            return got

        fingerprint._fingerprint = slow
        try:
            saved = await promotion.maybe_promote(
                RID, "A4", 9.0, _wav(), db_path=learned, correction_id=cid,
            )
        finally:
            fingerprint._fingerprint = fingerprint_of
        assert reading.is_set()
        assert saved is False
        assert fingerprint.count_refs_for_track(RID, "A4", learned) == 0


async def test_a_play_still_to_be_written_when_undo_arrives_is_not_saved():
    with _pi() as pi:
        await pi.pick("A4")
        await pi.shazam("A2")
        await pi.undo()
        _save_plays(pi)
        assert queries.recent() == []
