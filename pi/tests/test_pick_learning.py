"""When a picked song started, and which clips before the pick are its own."""
from __future__ import annotations

import asyncio
import time
from datetime import datetime, timedelta, timezone
from unittest import mock

import pytest

from nowplaying.control._shared import _set_pick
from nowplaying.control.identify import _apply_identify_state
from nowplaying.control.pin_track import _schedule_pin_backfill
from nowplaying.orchestrator import side_timeline
from nowplaying.orchestrator.pick import Pick
from nowplaying.orchestrator.state import State

pytestmark = pytest.mark.asyncio

TRACKS = [
    {"position": "B5", "side": "B", "title": "Pillowhead", "duration_seconds": 100},
    {"position": "B6", "side": "B", "title": "Blank", "duration_seconds": 339},
    {"position": "B7", "side": "B", "title": "Segue 2", "duration_seconds": 77},
]


@pytest.fixture(autouse=True)
def catalog():
    with mock.patch(
        "nowplaying.catalog.get_release", return_value={"id": 100, "tracks": TRACKS},
    ):
        yield


def _ago(seconds: float) -> datetime:
    return datetime.now(timezone.utc) - timedelta(seconds=seconds)


def _state(position: str = "B6", **fields) -> State:
    s = State()
    s.sonos_source = "vinyl"
    s.last_vinyl = {
        "source": "vinyl", "release_id": 100, "track_position": position,
    }
    for k, v in fields.items():
        setattr(s, k, v)
    return s


def _started_ago(state: State, position: str, duration_s: float | None) -> float:
    pick = _set_pick(state, mock.MagicMock(last=None), 7, 100, position, duration_s)
    return (datetime.now(timezone.utc) - pick.started_at).total_seconds()


# ── When the song started ────────────────────────────────────────────


async def test_with_no_cue_a_pick_is_taken_to_be_a_little_way_in():
    assert _started_ago(_state(), "B6", 339) == pytest.approx(45, abs=1)
    assert _started_ago(_state(), "B6", None) == pytest.approx(45, abs=1)
    # Never "almost over": a third of a short song.
    assert _started_ago(_state(), "B6", 48) == pytest.approx(16, abs=1)


async def test_the_start_on_screen_does_not_shorten_a_pick():
    state = _state(track_started_at="2026-01-01T00:00:00Z")
    assert _started_ago(state, "B6", 339) == pytest.approx(45, abs=1)


async def test_the_first_miss_after_the_last_match_is_a_cue():
    state = _state(last_unmatched_after_match_unix_ts=int(time.time() - 30))
    assert _started_ago(state, "B6", 339) == pytest.approx(30, abs=1.5)
    assert state.track_started_at == state.pick.started_at.strftime("%Y-%m-%dT%H:%M:%SZ")
    # Too long ago to be this song's start.
    state = _state(last_unmatched_after_match_unix_ts=int(time.time() - 600))
    assert _started_ago(state, "B6", None) == pytest.approx(45, abs=1)


async def test_a_cue_from_before_the_song_could_have_started_is_passed_over():
    state = _state(last_unmatched_after_match_unix_ts=int(time.time() - 80))
    assert _started_ago(state, "B7", 77) == pytest.approx(77 / 3, abs=1)
    state = _state(song_began_at=_ago(80))
    assert _started_ago(state, "B7", 77) == pytest.approx(77 / 3, abs=1)
    assert state.song_began_at is None


async def test_the_timeline_is_the_cue_for_the_track_it_already_follows():
    state = _state("B5")
    state.side_timeline = side_timeline.start_at(TRACKS, "B6", _ago(8), 100, None)
    assert _started_ago(state, "B6", 339) == pytest.approx(8, abs=1)
    # And follows the pick's clock from then on.
    assert state.side_timeline.started_at == state.pick.started_at


async def test_when_the_song_began_goes_before_every_other_cue():
    state = _state(
        song_began_at=_ago(9),
        last_unmatched_after_match_unix_ts=int(time.time() - 228),
    )
    state.side_timeline = side_timeline.start_at(TRACKS, "B6", _ago(30), 100, None)
    assert _started_ago(state, "B6", 339) == pytest.approx(9, abs=1)
    assert _started_ago(state, "B6", 339) == pytest.approx(9, abs=1)


async def test_a_wrong_name_for_the_song_does_not_lose_its_start():
    """The Pi took the song for B5 all along; it is B6."""
    state = _state("B5", song_began_at=_ago(20))
    state.side_timeline = side_timeline.start_at(TRACKS, "B5", _ago(20), 100, None)
    assert _started_ago(state, "B6", 339) == pytest.approx(20, abs=1)


async def test_the_start_of_the_track_before_is_not_the_picked_ones():
    for since in (80, 120):  # near its listed end, and past it
        state = _state("B5", song_began_at=_ago(since))
        state.side_timeline = side_timeline.start_at(
            TRACKS, "B5", _ago(since), 100, None,
        )
        assert _started_ago(state, "B6", 339) == pytest.approx(45, abs=1)
        assert state.song_began_at is None


# ── The clips before the pick ────────────────────────────────────────


async def _learned_since(
    state: State, position: str = "B7", prior: str | None = "B6", **kw,
) -> int | None:
    """Seconds before now from which clips are learned as the picked
    track's, or None when none are."""
    now = datetime.now(timezone.utc)
    state.pick = Pick(7, 100, position, now, now, 77.0)
    with mock.patch(
        "nowplaying.control.pin_track.promotion.schedule_backfill_promotions",
        new=mock.AsyncMock(),
    ) as learn:
        _schedule_pin_backfill(
            state, 100, position, 77.0, prior_track_position=prior, **kw,
        )
        await asyncio.sleep(0)
    if not learn.called:
        return None
    kwargs = learn.call_args.kwargs
    assert kwargs["correction_id"] == 7
    assert (kwargs["release_id"], kwargs["track_position"]) == (100, position)
    return kwargs["pin_unix_ts"] - kwargs["audible_edge_unix_ts"]


def _prior(picked_ago: float, duration_s: float | None) -> Pick:
    at = _ago(picked_ago)
    return Pick(6, 100, "B6", at, at, duration_s)


async def test_clips_count_from_the_latest_thing_that_came_before():
    now = int(time.time())
    match = {"last_shazam_match_unix_ts": now - 600}
    assert await _learned_since(_state(**match)) == pytest.approx(600, abs=1)
    assert await _learned_since(
        _state(**match), prior_pick=_prior(100, None),
    ) == pytest.approx(100, abs=1)
    assert await _learned_since(
        _state(last_shazam_match_unix_ts=now - 30), prior_pick=_prior(200, None),
    ) == pytest.approx(30, abs=1)
    assert await _learned_since(
        _state(**match), ran_out_at=_ago(50),
    ) == pytest.approx(50, abs=1)


async def test_clips_of_the_song_picked_before_are_not_this_ones():
    assert await _learned_since(
        _state(), prior_pick=_prior(300, 232),
    ) == pytest.approx(68, abs=1)


async def test_nothing_is_learned_backwards_without_a_boundary():
    assert await _learned_since(_state()) is None
    # The same track again is no new song.
    assert await _learned_since(
        _state(last_shazam_match_unix_ts=int(time.time())), prior="B7",
    ) is None


async def test_clips_count_from_when_the_song_began_when_that_is_known():
    assert await _learned_since(
        _state(song_began_at=_ago(40), last_shazam_match_unix_ts=int(time.time() - 5)),
        prior_pick=_prior(20, 339),
    ) == pytest.approx(40, abs=1)


async def test_the_first_track_of_a_fresh_side_counts_from_the_needle():
    edge = {"type": "audible", "ts_iso": _ago(72).strftime("%Y-%m-%dT%H:%M:%SZ"), "_ts_mono": 0.0}
    state = _state("B5", recent_audible_edges=[edge])
    assert await _learned_since(state, "B5", "B5") == pytest.approx(72, abs=1)

    # Identified from the search page, more than a minute in.
    state = _state("B5", recent_audible_edges=[edge])
    with mock.patch(
        "nowplaying.control.identify.promotion.schedule_backfill_promotions",
        new=mock.AsyncMock(),
    ) as learn:
        _apply_identify_state(
            state, dict(state.last_vinyl), 100, "B5", TRACKS[0], 7,
            mock.MagicMock(last=None),
        )
        await asyncio.sleep(0)
    assert learn.call_args.kwargs["correction_id"] == 7
    assert (_ago(0) - state.pick.started_at).total_seconds() == pytest.approx(72, abs=2)
