"""Missing track lengths come from the MusicBrainz edition whose other
lengths agree with the record's."""
from __future__ import annotations

import asyncio
import sqlite3
import time
from unittest import mock

import pytest

from nowplaying.coverart import Unreachable
from nowplaying.discogs import catalog, lengths
from nowplaying.discovery import musicbrainz_lookup
from nowplaying.orchestrator import _prediction_advance
from tests.test_pick_wiring import RID, _pi


def _rows(*rows, prefix: str = "A") -> list[dict]:
    return [
        {"position": f"{prefix}{i}", "title": t, "duration_seconds": s}
        for i, (t, s) in enumerate(rows, start=1)
    ]


SHOWROOM = _rows(
    ("S-E-X-X-Y", 231), ("Till My Head Falls Off", 174),
    ("How Can I Sing Like a Girl?", 272), ("Exquisite Dead Guy", None),
)
RIGHT = _rows(
    ("S-E-X-X-Y", 230), ("Till My Head Falls Off", 175),
    ("How Can I Sing Like a Girl", 272), ("Exquisite Dead Guy", 122), prefix="1-",
)


def _off(edition: list[dict], *by: int) -> list[dict]:
    return [
        {**t, "duration_seconds": t["duration_seconds"] + (by[i] if i < len(by) else 0)}
        for i, t in enumerate(edition)
    ]


# ── Which edition counts ─────────────────────────────────────────────


def test_the_edition_that_agrees_gives_the_missing_length():
    assert lengths.lengths_from(SHOWROOM, [RIGHT]) == {"A4": 122}


def test_an_edition_with_other_lengths_is_refused():
    assert lengths.lengths_from(SHOWROOM, [_off(RIGHT, 40, 40, 0, 40)]) == {}


def test_a_live_edition_with_one_of_four_agreeing_is_refused():
    own = [*SHOWROOM, {"position": "A5", "title": "Metal Detector", "duration_seconds": 220}]
    live = [*_off(RIGHT, 30, 25, 0, 60),
            {"position": "5", "title": "Metal Detector", "duration_seconds": 260}]
    assert lengths.lengths_from(own, [live]) == {}


def test_three_quarters_within_five_seconds_is_enough():
    own = [*SHOWROOM, {"position": "A5", "title": "Metal Detector", "duration_seconds": 220}]
    edition = [*_off(RIGHT, 5, -5), {"position": "5", "title": "Metal Detector", "duration_seconds": 190}]
    assert lengths.lengths_from(own, [edition]) == {"A4": 122}
    assert lengths.lengths_from(own, [_off(edition, 6)]) == {}


def test_the_edition_that_agrees_most_wins_then_the_one_that_fills_most():
    own = [*SHOWROOM, {"position": "A5", "title": "Hidden", "duration_seconds": None}]
    worse = [*_off(RIGHT, 0, 0, 0, 7), {"position": "5", "title": "Hidden", "duration_seconds": 60}]
    worse.append({"position": "6", "title": "Spare", "duration_seconds": 1})
    own_and_spare = [*own, {"position": "A6", "title": "Spare", "duration_seconds": 100}]
    assert lengths.lengths_from(own_and_spare, [worse, RIGHT]) == {"A4": 122}
    fuller = [*RIGHT, {"position": "5", "title": "Hidden", "duration_seconds": 60}]
    assert lengths.lengths_from(own, [RIGHT, fuller]) == {"A4": 122, "A5": 60}


def test_an_edition_sharing_no_known_length_is_refused():
    edition = _rows(("Exquisite Dead Guy", 122), ("Another", 60))
    assert lengths.lengths_from(SHOWROOM, [edition]) == {}


def test_a_title_used_twice_is_not_guessed_at():
    own = _rows(("One", 100), ("Theme", None), ("Theme", None))
    edition = _rows(("One", 100), ("Theme", 50))
    assert lengths.lengths_from(own, [edition]) == {}
    edition = _rows(("One", 100), ("Theme", 50), ("Theme", 70))
    assert lengths.lengths_from(own, [edition]) == {"A2": 50, "A3": 70}


def test_a_record_with_no_lengths_needs_every_title_in_order():
    own = _rows(("One", None), ("Two", None), ("Three", None))
    assert lengths.lengths_from(own, [_rows(("One", 1), ("Two", 2), ("Three", 3))]) == {
        "A1": 1, "A2": 2, "A3": 3,
    }
    assert lengths.lengths_from(own, [_rows(("Two", 2), ("One", 1), ("Three", 3))]) == {}
    assert lengths.lengths_from(
        own, [_rows(("One", 1), ("Two", 2), ("Three", 3), ("Bonus", 4))],
    ) == {}


# ── Asking, and saving ───────────────────────────────────────────────


@pytest.fixture
def showroom(tmp_path, monkeypatch):
    db = tmp_path / "discogs.sqlite"
    with sqlite3.connect(db) as con:
        con.executescript("""
            CREATE TABLE releases (
                id INTEGER PRIMARY KEY, artist TEXT, title TEXT, year INTEGER, catno TEXT
            );
            CREATE TABLE tracks (
                release_id INTEGER, position TEXT, side TEXT, title TEXT,
                duration_seconds INTEGER, clean_title TEXT,
                is_suite_parent INTEGER NOT NULL DEFAULT 0
            );
            INSERT INTO releases VALUES (1, 'They Might Be Giants (2)', 'Factory Showroom', 1996, 'E1');
        """)
        con.executemany(
            "INSERT INTO tracks (release_id, position, side, title, duration_seconds)"
            " VALUES (1, ?, 'A', ?, ?)",
            [(t["position"], t["title"], t["duration_seconds"]) for t in SHOWROOM],
        )
    monkeypatch.setattr(catalog, "DB_PATH", db)
    monkeypatch.setattr(lengths, "TRY_AGAIN_AFTER_S", (0, 0))
    return db


def _saved(db) -> dict:
    with sqlite3.connect(db) as con:
        return dict(con.execute("SELECT position, duration_seconds FROM tracks"))


def _asked(db) -> list[int]:
    with sqlite3.connect(db) as con:
        if not con.execute(
            "SELECT 1 FROM sqlite_master WHERE name = 'length_lookups'"
        ).fetchone():
            return []
        return [r[0] for r in con.execute("SELECT release_id FROM length_lookups")]


def _musicbrainz(search=None, releases=None):
    async def find(artist, album, **_):
        if isinstance(search, Exception):
            raise search
        return search or []

    async def fetch(mbid, **_):
        got = (releases or {}).get(mbid)
        if isinstance(got, Exception):
            raise got
        return None if got is None else {"mbid": mbid, "tracks": got}

    return mock.patch.multiple(
        musicbrainz_lookup,
        search_release_mbids=mock.AsyncMock(side_effect=find),
        _fetch_release_full=mock.AsyncMock(side_effect=fetch),
    )


@pytest.mark.asyncio
async def test_a_found_length_is_saved_and_no_other_is_touched(showroom):
    with _musicbrainz(["a"], {"a": RIGHT}):
        assert await lengths.fill_missing_lengths(1) == 1
        musicbrainz_lookup.search_release_mbids.assert_awaited_once_with(
            "They Might Be Giants", "Factory Showroom",
        )
    assert _saved(showroom) == {"A1": 231, "A2": 174, "A3": 272, "A4": 122}
    assert _asked(showroom) == [1]


@pytest.mark.asyncio
async def test_at_most_three_editions_are_fetched(showroom):
    with _musicbrainz(list("abcd"), {"d": RIGHT}):
        assert await lengths.fill_missing_lengths(1) == 0
        assert musicbrainz_lookup._fetch_release_full.await_count == 3


@pytest.mark.asyncio
async def test_an_answer_holds_the_next_question_back_for_thirty_days(showroom):
    with _musicbrainz([]):
        await lengths.fill_missing_lengths(1)
        await lengths.fill_missing_lengths(1)
        assert musicbrainz_lookup.search_release_mbids.await_count == 1
        with sqlite3.connect(showroom) as con:
            con.execute("UPDATE length_lookups SET at = ?", (int(time.time()) - 31 * 86400,))
        await lengths.fill_missing_lengths(1)
        assert musicbrainz_lookup.search_release_mbids.await_count == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("answers", [
    {"search": Unreachable("down")},
    {"search": ["a"], "releases": {"a": Unreachable("down")}},
    {"search": RuntimeError("anything")},
])
async def test_a_failed_request_is_not_an_answer(showroom, answers):
    with _musicbrainz(**answers):
        assert await lengths.fill_missing_lengths(1) == 0
    assert _asked(showroom) == []


@pytest.mark.asyncio
async def test_a_busy_moment_is_waited_out(showroom):
    """MusicBrainz answers 503 when it is busy and asks to be tried again."""
    with _musicbrainz(["a"], {"a": RIGHT}):
        musicbrainz_lookup.search_release_mbids.side_effect = [
            Unreachable("503"), Unreachable("503"), ["a"],
        ]
        assert await lengths.fill_missing_lengths(1) == 1
    assert _asked(showroom) == [1]


@pytest.mark.asyncio
async def test_nothing_is_asked_when_nothing_is_missing(showroom):
    with sqlite3.connect(showroom) as con:
        con.execute("UPDATE tracks SET duration_seconds = 122 WHERE position = 'A4'")
    with _musicbrainz(["a"], {"a": RIGHT}):
        assert await lengths.fill_missing_lengths(1) == 0
        assert await lengths.fill_missing_lengths(99) == 0
        musicbrainz_lookup.search_release_mbids.assert_not_awaited()


@pytest.mark.asyncio
async def test_the_search_asks_for_the_record_and_keeps_the_good_matches():
    seen = []

    class Response:
        status = 200

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return False

        async def json(self):
            return {"releases": [
                {"id": "x", "score": 100}, {"id": "y", "score": 80}, {"id": "z", "score": 79},
            ]}

    def get(_self, url, **_):
        seen.append(url)
        return Response()

    with mock.patch("aiohttp.ClientSession.get", new=get):
        got = await musicbrainz_lookup.search_release_mbids('A "Quoted" Name', "T &amp; U")
    assert got == ["x", "y"]
    from urllib.parse import parse_qs, urlsplit
    query = parse_qs(urlsplit(seen[0]).query)["query"][0]
    assert query == 'release:"T & U" AND artist:"A  Quoted  Name"'
    assert "/ws/2/release/?" in seen[0]


# ── While the record plays ───────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.usefixtures("play_db")
@pytest.mark.parametrize("picked", [True, False])
async def test_lengths_that_arrive_reach_the_screen_the_timeline_and_the_pick(picked):
    from tests import test_pick_wiring as w

    found = asyncio.Event()
    asked = []

    async def fill(rid: int) -> int:
        asked.append(rid)
        await found.wait()
        w.RECORDS[RID] = {**w.RECORD, "tracks": [
            {**t, "duration_seconds": t["duration_seconds"] or 100} for t in w.RECORD["tracks"]
        ]}
        return 1

    with _pi() as pi, mock.patch.dict(w.RECORDS), mock.patch.object(
        _prediction_advance.lengths, "fill_missing_lengths", new=fill,
    ):
        if picked:
            await pi.pick("B2")
            await pi.shazam("B2")
        else:
            await pi.shazam("B2")
            await pi.shazam("B2")
        sent = []
        ws = mock.MagicMock(closed=False, send_json=mock.AsyncMock(side_effect=sent.append))
        pi.bcast._clients.add(ws)
        await asyncio.sleep(0)
        found.set()
        await asyncio.sleep(0.05)

        assert asked == [RID]  # once, however often it is heard
        shown = pi.shown
        assert (shown["track_position"], shown["duration_seconds"]) == ("B2", 100)
        assert {t["position"]: t["duration_seconds"] for t in shown["tracklist"]}["B2"] == 100
        assert len(sent) == 1
        assert pi.state.side_timeline.expected_end() is not None
        if picked:
            pick = pi.state.pick
            assert pick.duration_s == 100
            pi.later(100 - (w._now() - pick.started_at).total_seconds())
            await pi.miss()
            assert pi.state.pick is None
            assert pi.shown["track_position"] == "B3"


@pytest.mark.asyncio
@pytest.mark.usefixtures("play_db")
@pytest.mark.parametrize("rid, position, length", [(RID, "B2", 100), (3, "7", None)])
async def test_lengths_that_arrive_behind_a_pick_leave_the_pick_on_screen(rid, position, length):
    from tests import test_pick_wiring as w

    with _pi() as pi, mock.patch.dict(w.RECORDS):
        await pi.shazam("A1")
        sent, reads = [], asyncio.Event()

        async def send(msg):
            await reads.wait()
            sent.append(msg["payload"])

        pi.bcast._clients.add(mock.MagicMock(closed=False, send_json=send))
        sending = asyncio.create_task(pi.shazam("A2"))
        await asyncio.sleep(0)
        picking = asyncio.create_task(pi.pick(position, rid=rid))
        while pi.state.pick is None:
            await asyncio.sleep(0.01)
        w.RECORDS[RID] = {**w.RECORD, "tracks": [
            {**t, "duration_seconds": t["duration_seconds"] or 100} for t in w.RECORD["tracks"]
        ]}
        arriving = asyncio.create_task(
            _prediction_advance.apply_new_lengths(pi.state, pi.bcast, RID),
        )
        await asyncio.sleep(0.05)
        assert sent == []
        reads.set()
        _, cid, _ = await asyncio.gather(sending, picking, arriving)

        last = sent[-1]
        assert last == pi.shown
        assert (last["release_id"], last["track_position"]) == (rid, position)
        assert (last["match_method"], last["pick"]["id"]) == ("user-identified", cid)
        assert last.get("duration_seconds") == length
        if length:
            assert {t["position"]: t["duration_seconds"] for t in last["tracklist"]}["B2"] == 100


@pytest.mark.asyncio
@pytest.mark.usefixtures("play_db")
async def test_lengths_that_arrive_while_another_source_plays_wait_with_the_pick():
    from tests import test_pick_wiring as w

    with _pi() as pi, mock.patch.dict(w.RECORDS):
        await pi.pick("B2")
        await pi.sonos("airplay", title="Something", artist="Someone")
        w.RECORDS[RID] = {**w.RECORD, "tracks": [
            {**t, "duration_seconds": t["duration_seconds"] or 100} for t in w.RECORD["tracks"]
        ]}
        await _prediction_advance.apply_new_lengths(pi.state, pi.bcast, RID)
        assert pi.shown["title"] == "Something"
        assert pi.state.aside.pick.duration_s == 100
        assert pi.state.aside.last_vinyl["duration_seconds"] == 100




@pytest.mark.asyncio
@pytest.mark.usefixtures("play_db")
async def test_a_record_is_asked_about_when_it_comes_on_and_when_it_is_picked():
    with _pi() as pi:
        ask = _prediction_advance.lengths.fill_missing_lengths
        await pi.shazam("A1")
        await asyncio.sleep(0)
        await pi.shazam("A2")
        await asyncio.sleep(0)
        assert ask.await_count == 1
        await pi.pick("A3")
        await asyncio.sleep(0)
        assert ask.await_count == 2
