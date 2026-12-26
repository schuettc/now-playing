"""GET /api/plays, POST /api/plays/fix, and the undo of a fix, over HTTP on
a real catalog and a real history."""
from __future__ import annotations

import sqlite3

import pytest
import pytest_asyncio
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from nowplaying import control, history
from nowplaying.api.broadcaster import Broadcaster
from nowplaying.discogs import catalog
from nowplaying.history import corrections, queries
from nowplaying.history import db as histdb
from nowplaying.orchestrator import State
from nowplaying.vinyl import fingerprint
from scripts.discogs import _db
from tests.test_fingerprint_by_correction import _wav
from tests.test_play_lines import AT, DOORBELL, FERRY, KETTLE, save, saved_plays

pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("play_db")]

# In the order Discogs lists them.
MANY = [(str(n), f"Song {n}") for n in range(1, 12)]


@pytest.fixture
def records(tmp_path, monkeypatch):
    path = tmp_path / "discogs.sqlite"
    monkeypatch.setattr(catalog, "DB_PATH", path)
    with sqlite3.connect(path) as c:
        c.executescript(_db.DDL)
        _db._migrate_schema(c)
        c.executemany(
            "INSERT INTO releases (id, artist, title, year) VALUES (?, ?, ?, ?)",
            [
                (101, "The Paper Lanterns", "Harbor Lights", 1974),
                (102, "Tin Orchard", "Short Songs", 1981),
                (104, "Fix Test Twins", "Twins", 1990),
                (105, "Fix Test Twins", "Twins", 1995),
                (106, "Another Band", "Opus", 2004),
                (107, "Brass Band", "Marches", 1970),
            ],
        )
        c.executemany(
            "INSERT INTO tracks (release_id, position, side, title, is_suite_parent)"
            " VALUES (?, ?, ?, ?, ?)",
            [
                (106, "D1", "D", "Homecoming", 1),
                (106, "D1. I", "D", "The Return", 0),
                (106, "D1. II", "D", "East Street", 0),
                (107, "A1", "A", "Homecoming", 0),
            ],
        )
        c.executemany(
            "INSERT INTO tracks (release_id, position, side, title, clean_title)"
            " VALUES (?, ?, ?, ?, ?)",
            [
                (101, "A1", "A", "Night Ferry", None),
                (102, "A1", "A", "Kettle", None), (102, "A2", "A", "Doorbell", None),
                *((104, pos, None, title, None) for pos, title in MANY),
                (105, "A1", "A", "Penny (2017 Mix)", "Penny"),
            ],
        )


@pytest.fixture
def learned(tmp_path, monkeypatch):
    monkeypatch.setattr(fingerprint, "_undone_corrections", set())
    path = tmp_path / "fingerprint.db"
    fingerprint.init_db(path)
    return path


@pytest_asyncio.fixture
async def pi(records, learned):
    app = web.Application()
    app["state"], app["broadcaster"] = State(), Broadcaster()
    app["fp_db_path"] = learned
    control.register(app)
    history.register(app)
    async with TestClient(TestServer(app)) as client:
        yield client


async def get(pi, path: str, *, status: int = 200) -> dict:
    resp = await pi.get(path)
    assert resp.status == status, await resp.text()
    return await resp.json()


async def post(pi, path: str, body, *, status: int = 200) -> dict:
    resp = await pi.post(path, json=body)
    assert resp.status == status, await resp.text()
    return await resp.json()


async def test_the_list_over_http(pi):
    ids = [save(KETTLE, AT), save(DOORBELL, AT + 60)]
    air = save({**FERRY, "release_id": None}, AT + 120, source="airplay")
    page = await get(pi, "/api/plays?limit=1")
    assert (page["ok"], page["lines"][0]["play_ids"]) == (True, [ids[1]])
    page = await get(pi, f"/api/plays?source=records&limit=1&before={page['next']}")
    assert (page["lines"][0]["play_ids"], page["next"]) == ([ids[0]], None)
    page = await get(pi, "/api/plays?source=all")
    assert [x["play_ids"] for x in page["lines"]] == [[air], [ids[1]], [ids[0]]]


@pytest.mark.parametrize("query", ["source=airplay", "before=yesterday"])
async def test_a_list_that_makes_no_sense(pi, query):
    assert await get(pi, f"/api/plays?{query}", status=400) == {
        "ok": False, "reason": "bad-request",
    }


async def test_a_song_is_changed_and_changed_back(pi):
    saved_ids = [save(DOORBELL, AT), save(DOORBELL, AT + 60)]
    saved, before = saved_plays(), await get(pi, "/api/plays")
    said = await post(pi, "/api/plays/fix", {
        "play_ids": saved_ids, "release_id": 101, "track_position": " a1",
    })
    assert said == {"ok": True, "correction_id": said["correction_id"]}
    [line] = (await get(pi, "/api/plays"))["lines"]
    assert {k: line[k] for k in FERRY} == FERRY
    assert (line["was"], line["fix_id"]) == ("Doorbell", said["correction_id"])

    undo = {"correction_id": said["correction_id"]}
    assert await post(pi, "/api/undo", undo) == said
    assert await get(pi, "/api/plays") == before
    assert saved_plays() == saved
    assert (await post(pi, "/api/undo", undo, status=409))["reason"] == "already-undone"


async def test_a_song_is_removed_and_put_back(pi):
    play = save(DOORBELL, AT)
    saved, before = saved_plays(), await get(pi, "/api/plays")
    said = await post(pi, "/api/plays/fix", {"play_ids": [play], "remove": True})
    assert (await get(pi, "/api/plays"))["lines"][0]["removed"] is True
    assert (await get(pi, "/api/history/recent"))["plays"] == []
    await post(pi, "/api/undo", {"correction_id": said["correction_id"]})
    assert await get(pi, "/api/plays") == before
    assert saved_plays() == saved


async def test_the_names_saved_are_the_ones_a_pick_shows(pi):
    a = save(DOORBELL, AT)
    b = save({
        "release_id": 105, "track_position": "A1", "artist": "Fix Test Twins",
        "title": "Penny", "album": "Twins (1995)",
    }, AT + 60)
    await post(pi, "/api/plays/fix", {
        "play_ids": [a], "release_id": 105, "track_position": "A1",
    })
    [line] = (await get(pi, "/api/plays"))["lines"]
    assert (line["play_ids"], line["partly_was"]) == ([a, b], "Doorbell")
    assert len({(r["artist"], r["title"], r["album"]) for r in queries.recent()}) == 1


async def test_fixing_plays_forgets_what_their_picks_taught_and_nothing_else(pi, learned):
    picks = [
        corrections.add("pick", release_id=102, track_position="A1", before=DOORBELL)
        for _ in range(3)
    ]
    ids = [save(KETTLE, AT + i * 60, pick=picks[i // 2]) for i in range(4)]
    ids.append(save(KETTLE, AT + 300))
    for n, pick in enumerate((None, *picks)):
        fingerprint.add_ref(102, "A1", n * 15.0, _wav(), learned, correction_id=pick)

    said = await post(pi, "/api/plays/fix", {"play_ids": ids, "remove": True})

    def kept() -> list:
        with sqlite3.connect(learned) as c:
            return [r[0] for r in c.execute("SELECT correction_id FROM fp_refs ORDER BY id")]

    assert kept() == [None, picks[2]]
    # A clip on its way when the play was removed is not learned either.
    assert fingerprint.add_ref(
        102, "A1", 90.0, _wav(), learned, correction_id=picks[0],
    ) is None
    # The play comes back; what was learned does not.
    await post(pi, "/api/undo", {"correction_id": said["correction_id"]})
    assert [r["title"] for r in queries.recent()] == ["Kettle"] * 5
    assert kept() == [None, picks[2]]


GOOD = {"release_id": 102, "track_position": "A1"}


@pytest.mark.parametrize(("body", "status", "reason"), [
    ([], 400, "bad-request"),
    ({**GOOD}, 400, "bad-request"),
    ({**GOOD, "play_ids": []}, 400, "bad-request"),
    ({**GOOD, "play_ids": 1}, 400, "bad-request"),
    ({**GOOD, "play_ids": ["1"]}, 400, "bad-request"),
    ({**GOOD, "play_ids": [True]}, 400, "bad-request"),
    ({**GOOD, "play_ids": [2 ** 70]}, 400, "bad-request"),
    ({"play_ids": [1]}, 400, "bad-request"),
    ({"play_ids": [1], "release_id": 102}, 400, "bad-request"),
    ({"play_ids": [1], "release_id": 2 ** 70, "track_position": "A1"}, 400, "bad-request"),
    ({"play_ids": [1], "remove": False}, 400, "bad-request"),
    ({**GOOD, "play_ids": [1], "remove": True}, 400, "bad-request"),
    ({**GOOD, "play_ids": [1, 99]}, 404, "unknown-play"),
    ({"play_ids": [99], "remove": True}, 404, "unknown-play"),
    ({"play_ids": [1], "release_id": 9, "track_position": "A1"}, 404, "unknown-record"),
    ({"play_ids": [1], "release_id": 102, "track_position": "B7"}, 404, "unknown-track"),
    ({**GOOD, "play_ids": [1, 2]}, 409, "not-a-record"),
    ({"play_ids": [2], "remove": True}, 409, "not-a-record"),
])
async def test_a_refusal_says_why_and_writes_nothing(pi, learned, body, status, reason):
    pick = corrections.add("pick", release_id=102, track_position="A2", before=None)
    save(DOORBELL, AT, pick=pick)
    save({**FERRY, "release_id": None}, AT + 60, source="airplay")
    fingerprint.add_ref(102, "A2", 0.0, _wav(), learned, correction_id=pick)

    def everything() -> list:
        with histdb._conn() as c:
            return [
                [tuple(r) for r in c.execute(f"SELECT * FROM {t} ORDER BY id")]
                for t in ("plays", "corrections", "play_fixes")
            ] + [fingerprint.count_refs_for_track(102, "A2", learned)]

    before = everything()
    assert await post(pi, "/api/plays/fix", body, status=status) == {
        "ok": False, "reason": reason,
    }
    assert everything() == before


async def test_tracks_are_listed_as_discogs_lists_them(pi):
    want = [pos for pos, _ in MANY]
    tracks = (await get(pi, "/api/release/104/tracklist"))["tracks"]
    assert [t["position"] for t in tracks] == want
    [found] = [
        r for r in (await get(pi, "/api/collection/search?q=twins"))["items"]
        if r["release_id"] == 104
    ]
    assert [t["position"] for t in found["tracks"]] == want


async def test_a_suites_own_title_finds_its_record_but_is_no_track_to_pick(pi):
    movements = ["D1. I", "D1. II"]
    tracks = (await get(pi, "/api/release/106/tracklist"))["tracks"]
    assert [t["position"] for t in tracks] == movements
    # It counts for the ranking as a track's title does: equal, so by artist.
    found = (await get(pi, "/api/collection/search?q=homecoming"))["items"]
    assert [r["release_id"] for r in found] == [106, 107]
    assert [t["position"] for t in found[0]["tracks"]] == movements
