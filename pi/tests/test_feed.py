"""The live feed: how sure the Pi is, what can be undone, and whether the
screen may be out of date."""
from __future__ import annotations

import asyncio
import contextlib
import json
from datetime import timedelta
from pathlib import Path
from unittest import mock

import jsonschema
import pytest

from nowplaying import control
from nowplaying.api import feed
from nowplaying.api.feed import feed_view
from nowplaying.api.snapshot import now_playing_snapshot_handler
from nowplaying.main import State
from nowplaying.orchestrator.pick import Pick
from tests.test_pick_wiring import RID, _now, _parse, _pi

SCHEMA = json.loads((Path(feed.__file__).parent / "feed.schema.json").read_text())
VALID = jsonschema.Draft202012Validator(SCHEMA)
LIVE = ("certainty", "pick", "last_recognized_at", "out_of_date", "guess")


def _iso(when) -> str:
    return when.strftime("%Y-%m-%dT%H:%M:%SZ")


def _payload(**over) -> dict:
    return {
        "ts": _iso(_now()), "state": "PLAYING", "source": "vinyl", "title": "Song",
        "release_id": RID, "track_position": "A1", "match_method": "shazam",
        "track_started_at": _iso(_now() - timedelta(seconds=30)), **over,
    }


def _state(**fields) -> State:
    s = State()
    s.sonos_source = "vinyl"
    for k, v in fields.items():
        setattr(s, k, v)
    return s


def _view(payload: dict, state: State | None = None, *, later: float = 0) -> dict:
    return feed_view(payload, state or _state(), _now() + timedelta(seconds=later))


# ── The fields ───────────────────────────────────────────────────────


@pytest.mark.parametrize("method, certainty", [
    ("user-identified", "picked"), ("shazam", "heard"), ("fingerprint", "heard"),
    ("sonos-didl", "heard"), ("sonos-polled", "heard"), ("predicted", "guessed"),
    ("unmatched", None), ("user-selected", None), (None, None),
])
def test_how_sure_the_pi_is(method, certainty):
    assert _view(_payload(match_method=method))["certainty"] == certainty


def test_the_fields_are_always_there_and_the_payload_is_not_changed():
    payload = {"ts": "x", "state": "STOPPED", "source": "vinyl"}
    assert _view(payload) == {
        **payload, "certainty": None, "pick": None, "last_recognized_at": None,
        "out_of_date": False, "guess": None,
    }
    assert set(payload) == {"ts", "state", "source"}


def test_the_pick_is_the_one_that_holds_now():
    stale = _payload(pick={"id": 3, "track_position": "A1"})
    assert _view(stale)["pick"] is None
    now = _now()
    state = _state(pick=Pick(7, RID, None, now, now, None))
    assert _view(stale, state)["pick"] == {"id": 7, "track_position": None}


def test_the_last_match_is_this_records():
    at = _now() - timedelta(seconds=40)
    state = _state(last_recognized=(RID, at))
    assert _view(_payload(), state)["last_recognized_at"] == _iso(at)
    assert _view(_payload(release_id=9), state)["last_recognized_at"] is None
    assert _view(_payload(source="airplay"), state)["last_recognized_at"] is None


# ── Out of date ──────────────────────────────────────────────────────


@pytest.mark.parametrize("latest", ["match", "pick", "start"])
def test_with_no_length_it_is_two_minutes_after_the_latest_sign(latest):
    old = _now() - timedelta(seconds=500)
    fresh = _now()
    state = _state(last_recognized=(RID, fresh if latest == "match" else old))
    at = fresh if latest == "pick" else old
    state.pick = Pick(7, RID, "A1", at, old, None)
    payload = _payload(track_started_at=_iso(fresh if latest == "start" else old))
    assert _view(payload, state, later=118)["out_of_date"] is False
    assert _view(payload, state, later=121)["out_of_date"] is True


def test_the_limit_is_120_seconds():
    at = _now().replace(microsecond=0)
    payload = _payload(track_started_at=_iso(at))
    for seconds, said in ((119, False), (120, True)):
        assert feed_view(payload, _state(), at + timedelta(seconds=seconds))["out_of_date"] is said


def _past_the_end(seconds: float, *, heard: float | None = None) -> bool:
    """``out_of_date`` this long after a song's listed end, with the last
    match ``heard`` seconds after that end."""
    start = _now().replace(microsecond=0)
    end = start + timedelta(seconds=200)
    state = _state()
    if heard is not None:
        state.last_recognized = (RID, end + timedelta(seconds=heard))
    payload = _payload(duration_seconds=200, track_started_at=_iso(start))
    return feed_view(payload, state, end + timedelta(seconds=seconds))["out_of_date"]


def test_with_a_length_it_is_thirty_seconds_after_the_end():
    assert _past_the_end(29) is False
    assert _past_the_end(30) is True
    assert _past_the_end(30, heard=-20) is True


def test_a_match_within_the_thirty_seconds_keeps_it_away():
    assert _past_the_end(30, heard=10) is False
    assert _past_the_end(129, heard=10) is False
    assert _past_the_end(130, heard=10) is True


def test_a_song_still_heard_past_its_length_is_not_out_of_date():
    state = _state(last_recognized=(RID, _now() + timedelta(seconds=175)))
    payload = _payload(duration_seconds=200)
    assert _view(payload, state, later=180)["out_of_date"] is False
    assert _view(payload, state, later=300)["out_of_date"] is True


@pytest.mark.parametrize("over, fields", [
    ({}, {"quiet_began_at": _now()}),
    ({"source": "airplay"}, {}),
    ({"state": "PAUSED_PLAYBACK"}, {}),
    ({"state": "NEEDS_ID"}, {}),
    ({"title": None}, {}),
])
def test_it_is_only_said_while_a_record_plays(over, fields):
    assert _view(_payload(**over), _state(**fields), later=5000)["out_of_date"] is False


# ── The guess ────────────────────────────────────────────────────────


def _guess(**over) -> dict:
    return {
        "position": "A1", "title": "Song", "confidence": "low", "source": "heuristic",
        "expires_in_s": 20, "confirmable": True, **over,
    }


def test_a_guess_stands_until_its_time_runs_out():
    payload = _payload(guess=_guess(), match_method="predicted")
    assert _view(payload, later=17)["guess"] == _guess()
    assert _view(payload, later=22)["guess"] is None


def test_a_guess_with_no_time_stands_for_a_minute():
    made = _now()
    state = _state(guess_made=((RID, "A1"), made))
    # Sent again since: it is still the guess made then.
    payload = _payload(guess=_guess(expires_in_s=None), ts=_iso(made + timedelta(seconds=45)))
    assert _view(payload, state, later=58)["guess"] is not None
    assert _view(payload, state, later=61)["guess"] is None


@pytest.mark.asyncio
async def test_a_refused_guess_is_gone():
    now = asyncio.get_running_loop().time()
    payload = _payload(guess=_guess())
    assert _view(payload, _state(dismissed_guesses={(RID, "A1"): now}))["guess"] is None
    assert _view(payload, _state(dismissed_guesses={(RID, "A2"): now}))["guess"] is not None
    assert _view(payload, _state(dismissed_guesses={(RID, "A1"): now - 301}))["guess"] is not None


# ── What is sent ─────────────────────────────────────────────────────


@contextlib.contextmanager
def _live(**kw):
    with _pi(**kw) as pi:
        pi.bcast.view = lambda payload: feed_view(payload, pi.state, _now())
        pi.sent = []
        pi.bcast._clients.add(mock.MagicMock(
            closed=False,
            send_json=mock.AsyncMock(side_effect=lambda m: pi.sent.append(m["payload"])),
        ))
        yield pi


def _check(payload: dict) -> dict:
    errors = [f"{list(e.path)}: {e.message}" for e in VALID.iter_errors(payload)]
    assert errors == []
    assert all(f in payload for f in LIVE)
    return payload


async def _snapshot(pi) -> dict:
    req = mock.MagicMock()
    req.app = {"broadcaster": pi.bcast}
    return json.loads((await now_playing_snapshot_handler(req)).text)["payload"]


@pytest.mark.asyncio
@pytest.mark.usefixtures("play_db")
async def test_what_the_server_sends_fits_the_description():
    with _live() as pi:
        await pi.quiet()
        assert _check(pi.sent[-1])["certainty"] is None

        await pi.shazam("A3")
        seen = _check(pi.sent[-1])
        assert (seen["certainty"], seen["pick"]) == ("heard", None)
        assert seen["last_recognized_at"] is not None

        cid = await pi.pick("A4")
        seen = _check(pi.sent[-1])
        assert (seen["certainty"], seen["pick"]) == (
            "picked", {"id": cid, "track_position": "A4"},
        )
        assert await _snapshot(pi) == seen

        pi.later(130)
        await pi.miss()
        seen = _check(pi.sent[-1])
        assert (seen["certainty"], seen["pick"]) == ("guessed", None)
        assert seen["guess"]["position"] == "A5"
        await pi.post(
            control.say_playing, {"not": {"release_id": RID, "track_position": "A5"}},
        )
        seen = _check(pi.sent[-1])
        assert (seen["title"], seen["guess"]) == ("Metal Detector", None)
        await pi.undo()
        assert _check(pi.sent[-1])["guess"]["position"] == "A5"

        await pi.record()
        _check(pi.sent[-1])
        await pi.orch._idle_after_delay(0, "vinyl")
        assert _check(pi.sent[-1])["state"] == "STOPPED"

        await pi.sonos("airplay", title="Metal Detector", artist="They Might Be Giants",
                       album="Factory Showroom", track_started_at="2026-12-26T11:50:00Z",
                       duration_seconds=220, album_art="http://x/y.jpg")
        assert _check(pi.sent[-1])["certainty"] == "heard"

        pi.orch.sonos_coord = object()
        queue = [{"title": "One", "artist": "A", "album": None}, {"title": "Two", "artist": "A", "album": "B"}]
        with mock.patch(
            "nowplaying.orchestrator._publish_enrichment.poll_queue",
            new=mock.AsyncMock(return_value=queue),
        ):
            await pi.sonos("stream", title="Two", artist="A", album="B")
        seen = _check(pi.sent[-1])
        assert (seen["queue"], seen["queue_position"]) == (queue, 1)


@pytest.mark.asyncio
@pytest.mark.usefixtures("play_db")
async def test_needs_id_fits_the_description():
    with _live() as pi:
        await pi.shazam("9", rid=3)
        await pi.orch._publish_needs_id("vinyl", -20.0)
        seen = _check(pi.sent[-1])
        assert (seen["state"], seen["previous"]["title"]) == ("NEEDS_ID", "Song 9")


def test_the_description_refuses_what_it_does_not_list():
    good = _view(_payload())
    _check(good)
    for bad in (
        {**good, "surprise": 1}, {**good, "guess": {**_guess(), "surprise": 1}},
        {**good, "pick": {"id": 1}}, {k: v for k, v in good.items() if k != "out_of_date"},
    ):
        assert not VALID.is_valid(bad)
    jsonschema.Draft202012Validator.check_schema(SCHEMA)


# ── Sending again ────────────────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.usefixtures("play_db")
async def test_refresh_sends_only_what_has_changed():
    with _live() as pi:
        assert await pi.bcast.refresh() is False  # nothing on screen yet
        await pi.shazam("B2")  # no listed length
        n = len(pi.sent)
        assert await pi.bcast.refresh() is False
        assert len(pi.sent) == n

        old = _now() - timedelta(seconds=130)
        pi.state.last_recognized = (RID, old)
        pi.bcast._last["track_started_at"] = _iso(old)
        assert await pi.bcast.refresh() is True
        assert _check(pi.sent[-1])["out_of_date"] is True
        assert (await _snapshot(pi))["out_of_date"] is True
        assert await pi.bcast.refresh() is False

        await pi.shazam("B2")
        assert pi.sent[-1]["out_of_date"] is False


@pytest.mark.asyncio
@pytest.mark.usefixtures("play_db")
async def test_a_pick_clears_it():
    with _live() as pi:
        await pi.shazam("B2")
        old = _now() - timedelta(seconds=130)
        pi.state.last_recognized = (RID, old)
        pi.bcast._last["track_started_at"] = _iso(old)
        await pi.bcast.refresh()
        assert pi.sent[-1]["out_of_date"] is True
        await pi.pick("B2")
        assert pi.sent[-1]["out_of_date"] is False


@pytest.mark.asyncio
@pytest.mark.usefixtures("play_db")
async def test_an_expired_guess_leaves_without_a_publish():
    with _live() as pi:
        await pi.shazam("A3")
        pi.state.side_timeline.started_at -= timedelta(seconds=300)
        await pi.miss()
        assert pi.sent[-1]["guess"] is not None
        pi.bcast._last["guess"] = {**pi.bcast._last["guess"], "expires_in_s": -1}
        await pi.bcast.refresh()
        assert pi.sent[-1]["guess"] is None


async def _guess_the_last_of_the_side(pi) -> None:
    await pi.shazam("A4")
    pi.later(130)
    await pi.miss()
    assert pi.sent[-1]["guess"]["position"] == "A5"


def _guessed_track_plays_on(pi, seconds: float) -> None:
    pi.later(seconds)
    at = pi.state.predicted_position
    at["track_started_at"] = _iso(_parse(at["track_started_at"]) - timedelta(seconds=seconds))
    pi.state.track_started_at = at["track_started_at"]


@pytest.mark.asyncio
@pytest.mark.usefixtures("play_db")
async def test_a_guess_sent_again_counts_down_from_its_tracks_start():
    with _live() as pi:
        await _guess_the_last_of_the_side(pi)
        left = pi.sent[-1]["guess"]["expires_in_s"]
        _guessed_track_plays_on(pi, 100)
        await pi.miss(3)
        assert _check(pi.sent[-1])["guess"]["expires_in_s"] == pytest.approx(left - 100, abs=2)
        _guessed_track_plays_on(pi, 120)
        await pi.miss(3)
        assert _check(pi.sent[-1])["track_position"] == "A5"
        assert pi.sent[-1]["guess"] is None


@pytest.mark.asyncio
@pytest.mark.usefixtures("play_db")
async def test_a_guess_with_less_time_left_is_no_new_play():
    with _live() as pi:
        await _guess_the_last_of_the_side(pi)
        _guessed_track_plays_on(pi, 180)
        said = []
        publish = pi.bcast.publish

        async def spy(payload):
            said.append(await publish(payload))
            return said[-1]

        with mock.patch.object(pi.bcast, "publish", new=spy):
            await pi.sonos("vinyl", ts=_iso(_now()))
        assert pi.sent[-1]["guess"]["expires_in_s"] < 40
        assert said == [False]


@pytest.mark.asyncio
@pytest.mark.usefixtures("play_db")
async def test_the_same_track_picked_again_is_sent_but_is_no_new_play():
    with _live() as pi:
        await pi.pick("A4")
        said = []
        publish = pi.bcast.publish

        async def spy(payload):
            said.append(await publish(payload))
            return said[-1]

        with mock.patch.object(pi.bcast, "publish", new=spy):
            cid = await pi.pick("A4")
        assert pi.sent[-1]["pick"]["id"] == cid
        assert said == [False]


@pytest.mark.asyncio
@pytest.mark.usefixtures("play_db")
async def test_the_feed_loop_refreshes_and_outlives_a_failure():
    with _live() as pi:
        calls = []

        async def refresh():
            calls.append(1)
            if len(calls) == 1:
                raise RuntimeError("once")
            if len(calls) == 3:
                pi.orch.stop.set()

        with mock.patch.object(pi.bcast, "refresh", new=refresh), mock.patch(
            "nowplaying.orchestrator._class.FEED_REFRESH_S", 0.01,
        ):
            await asyncio.wait_for(pi.orch.feed_loop(), 2)
        assert len(calls) == 3


@pytest.mark.asyncio
async def test_a_client_that_connects_gets_the_view():
    from nowplaying.api.broadcaster import Broadcaster

    b = Broadcaster(view=lambda p: {**p, "seen": True})
    await b.publish({"title": "x"})
    ws = mock.MagicMock(closed=False, send_json=mock.AsyncMock())
    await b.add(ws)
    ws.send_json.assert_awaited_once_with(
        {"type": "now_playing", "payload": {"title": "x", "seen": True}},
    )


@pytest.mark.asyncio
async def test_the_app_is_built_with_the_view(monkeypatch):
    from nowplaying.orchestrator import bootstrap

    monkeypatch.setattr(bootstrap, "serve", mock.AsyncMock(
        side_effect=lambda app: (app, mock.MagicMock()),
    ))
    monkeypatch.setattr(bootstrap.history, "init_db", lambda: None)
    state = _state()
    _app, _runner, bcast = await bootstrap._build_app(state, mock.MagicMock())
    assert bcast.view(_payload())["certainty"] == "heard"
