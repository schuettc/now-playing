"""Corrections sit beside the plays they correct: the saved play is never
edited, and every list and count reads plays with the active fixes applied."""
from __future__ import annotations

import sqlite3
import time
from datetime import date, datetime

import pytest

from nowplaying.history import corrections, queries, wrapped
from nowplaying.history import db as histdb

# The schema as it was before corrections existed, with the pragma and
# indexes that came with it.
OLD_SCHEMA = """
    CREATE TABLE IF NOT EXISTS plays (
        id INTEGER PRIMARY KEY,
        release_id INTEGER,
        track_position TEXT,
        artist TEXT,
        title TEXT,
        album TEXT,
        match_method TEXT,
        source TEXT,
        started_at INTEGER NOT NULL,
        ended_at INTEGER NOT NULL
    );
    CREATE INDEX IF NOT EXISTS idx_plays_started_at ON plays(started_at DESC);
    CREATE INDEX IF NOT EXISTS idx_plays_release_id ON plays(release_id)
        WHERE release_id IS NOT NULL;
"""

RIGHT = {
    "release_id": 2, "track_position": "B1", "artist": "Right Artist",
    "title": "Right Song", "album": "Right Album",
}
# Noon on a day far enough back that no session counts as in progress.
DAY = datetime(date.today().year - 1, 6, 15, 12, 0)
AT = int(DAY.timestamp())


@pytest.fixture(autouse=True)
def temp_db(tmp_path, monkeypatch):
    monkeypatch.setattr(histdb, "DB_PATH", tmp_path / "play_history.sqlite")
    monkeypatch.setattr(histdb, "DATA_DIR", tmp_path)
    monkeypatch.setattr(histdb, "_paused_track", None)


def _insert(play_id: int, *, at: int = AT, correction_id: int | None = None) -> None:
    with histdb._conn() as c:
        c.execute(
            "INSERT INTO plays (id, release_id, track_position, artist, title,"
            " album, match_method, source, started_at, ended_at, correction_id)"
            " VALUES (?, 1, ?, 'Wrong Artist', 'Wrong Song', 'Wrong Album',"
            " 'shazam', 'vinyl', ?, ?, ?)",
            (play_id, f"A{play_id}", at, at + 180, correction_id),
        )


def _fix(play_id: int, *, removed: int = 0, **identity) -> int:
    cid = corrections.add(
        "remove" if removed else "fix", release_id=None, track_position=None,
        before=None,
    )
    ident = {k: None for k in RIGHT} if removed else {**RIGHT, **identity}
    with histdb._conn() as c:
        c.execute(
            "INSERT INTO play_fixes (play_id, correction_id, removed, release_id,"
            " track_position, artist, title, album) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (play_id, cid, removed, *(ident[k] for k in RIGHT)),
        )
    return cid


def _stats_for(release_id: int):
    return queries.get_album_stats(release_id)


def _wrapped() -> dict:
    return wrapped.wrapped_summary(DAY.year)


# ── Migration ─────────────────────────────────────────────────────────


def test_an_older_database_keeps_every_value():
    rows = [
        (1, 10, "A1", "Artist", "One", "Album", "shazam", "vinyl", 100, 200),
        (2, None, None, None, "Two", None, None, None, 300, 400),
        (3, 11, "B2", "Other", "Three", "Else", "sonos-didl", "airplay", 500, 600),
    ]
    with sqlite3.connect(histdb.DB_PATH) as c:
        c.executescript(OLD_SCHEMA)
        c.executemany("INSERT INTO plays VALUES (?,?,?,?,?,?,?,?,?,?)", rows)

    histdb.init_db()
    histdb.init_db()

    with histdb._conn() as c:
        assert [tuple(r) for r in c.execute("SELECT * FROM plays ORDER BY id")] == [
            (*r, None) for r in rows
        ]
        assert [
            (r["id"], r["title"], r["removed"], r["fix_id"], r["was_title"])
            for r in c.execute("SELECT * FROM plays_fixed ORDER BY id")
        ] == [(1, "One", 0, None, None), (2, "Two", 0, None, None), (3, "Three", 0, None, None)]


# ── Fixes, in every list and count ────────────────────────────────────


@pytest.fixture
def three_plays():
    histdb.init_db()
    for i in (1, 2, 3):
        _insert(i, at=AT + 200 * i)


def _seen() -> dict:
    top = queries.top_albums(0, 10)
    return {
        "recent": [r["title"] for r in queries.recent()],
        "top": {(a["release_id"], a["album"]) for a in top},
        "stats": {
            rid: (_stats_for(rid) or {}).get("play_count") for rid in (1, 2)
        },
        "days": queries.heatmap(0),
        "wrapped": (_wrapped()["top_track"], _wrapped()["top_albums"]),
    }


def test_a_fix_shows_everywhere_and_undoing_it_brings_the_saved_play_back(three_plays):
    saved = _seen()
    assert saved["stats"] == {1: 1, 2: None}
    # A flat day: one album session. A second release makes it two.
    assert [d["count"] for d in saved["days"]] == [1]

    cids = [_fix(i, track_position=f"B{i}") for i in (2, 3)]
    fixed = _seen()
    assert fixed["recent"] == ["Right Song", "Right Song", "Wrong Song"]
    assert fixed["top"] == {(1, "Wrong Album"), (2, "Right Album")}
    assert fixed["stats"] == {1: 0, 2: 0}
    assert [d["count"] for d in fixed["days"]] == [2]
    assert fixed["wrapped"][0]["title"] == "Right Song"
    row = queries.recent()[0]
    assert (row["match_method"], row["was_title"], row["fix_id"]) == (
        "user-identified", "Wrong Song", cids[1],
    )
    assert (row["artist"], row["release_id"], row["track_position"]) == (
        "Right Artist", 2, "B3",
    )

    cids.append(_fix(1))
    assert _seen()["stats"] == {1: None, 2: 1}

    for cid in cids:
        assert corrections.mark_undone(cid) is True
    assert _seen() == saved


def test_a_removed_play_leaves_every_list_and_count(three_plays):
    for i in (1, 2, 3):
        _fix(i, removed=1)
    seen = _seen()
    assert seen["recent"] == []
    assert seen["top"] == set()
    assert seen["stats"] == {1: None, 2: None}
    assert seen["days"] == []
    assert _wrapped()["minutes"] == 0
    assert _wrapped()["tracks_count"] == 0
    # The row itself is still there, with what it said.
    with histdb._conn() as c:
        row = c.execute("SELECT * FROM plays_fixed WHERE id = 1").fetchone()
    assert (row["removed"], row["title"]) == (1, "Wrong Song")


def test_the_newer_of_two_fixes_wins_and_undoing_it_shows_the_older(three_plays):
    _fix(1, title="First Fix")
    second = _fix(1, title="Second Fix")
    assert queries.recent()[-1]["title"] == "Second Fix"
    corrections.mark_undone(second)
    assert queries.recent()[-1]["title"] == "First Fix"


# ── The corrections themselves ────────────────────────────────────────


def test_a_correction_is_kept_with_what_was_there_before():
    histdb.init_db()
    cid = corrections.add("pick", release_id=2, track_position="B1", before=RIGHT)
    got = corrections.get(cid)
    assert (got["kind"], got["release_id"], got["track_position"]) == ("pick", 2, "B1")
    assert got["before"] == RIGHT
    assert got["undone_at"] is None
    assert abs(got["at"] - time.time()) < 5
    assert corrections.get(cid + 1) is None


def test_a_correction_is_undone_once():
    histdb.init_db()
    cid = corrections.add("pick", release_id=2, track_position="B1", before=None)
    assert corrections.mark_undone(cid) is True
    assert corrections.mark_undone(cid) is False
    assert corrections.mark_undone(cid + 1) is False
    assert corrections.get(cid)["undone_at"] is not None


def test_restoring_plays_renames_them_to_what_was_shown_before():
    histdb.init_db()
    cid = corrections.add("pick", release_id=1, track_position="A1", before=RIGHT)
    _insert(1, correction_id=cid)
    _insert(2, at=AT + 200)
    assert corrections.restore_plays(cid) == 1
    assert [r["title"] for r in queries.recent()] == ["Wrong Song", "Right Song"]


def test_restoring_plays_removes_them_when_nothing_was_shown_before():
    histdb.init_db()
    cid = corrections.add("pick", release_id=1, track_position="A1", before=None)
    _insert(1, correction_id=cid)
    _insert(2, at=AT + 200)
    assert corrections.restore_plays(cid) == 1
    assert [r["id"] for r in queries.recent()] == [2]


# ── Plays saved under a pick ──────────────────────────────────────────


def _record(monkeypatch, at: int, pick_id: int | None) -> None:
    payload = {
        "state": "PLAYING", "source": "vinyl", "title": "Song", "artist": "Artist",
        "album": "Album", "release_id": 1, "track_position": "A1",
        "match_method": "user-identified",
    }
    if pick_id is not None:
        payload["pick"] = {"id": pick_id, "track_position": "A1"}
    monkeypatch.setattr(histdb.time, "time", lambda: at)
    histdb._record_play_sync(payload)


def test_a_play_carries_its_pick_and_never_joins_one_under_another(monkeypatch):
    histdb.init_db()
    for at, pick in ((1000, None), (1015, 7), (1030, 7), (1045, 8), (1060, None)):
        _record(monkeypatch, at, pick)
    with histdb._conn() as c:
        rows = [tuple(r) for r in c.execute(
            "SELECT correction_id, started_at, ended_at FROM plays ORDER BY id"
        )]
    assert rows == [
        (None, 1000, 1000), (7, 1015, 1030), (8, 1045, 1045), (None, 1060, 1060),
    ]
