"""song_lines: the saved plays as the songs a person played, with what was
fixed about each."""
from __future__ import annotations

import time
from datetime import datetime

import pytest

from nowplaying.history import corrections, get_album_stats, heatmap, queries, top_albums
from nowplaying.history import db as histdb
from nowplaying.history.lines import JOIN_S, song_lines
from nowplaying.history.wrapped import wrapped_summary

pytestmark = pytest.mark.usefixtures("play_db")

AT = int(datetime(2025, 6, 15, 12, 0).timestamp())
MINUTE = 60

KETTLE = {
    "release_id": 102, "track_position": "A1", "artist": "Tin Orchard",
    "title": "Kettle", "album": "Short Songs",
}
DOORBELL = {**KETTLE, "track_position": "A2", "title": "Doorbell"}
STAIRS = {**KETTLE, "track_position": "A3", "title": "Stairs"}
FERRY = {
    "release_id": 101, "track_position": "A1", "artist": "The Paper Lanterns",
    "title": "Night Ferry", "album": "Harbor Lights",
}


def save(
    song: dict, start: int, seconds: int = 60, *, source: str = "vinyl",
    pick: int | None = None,
) -> int:
    """Save one play. Returns its id."""
    with histdb._conn() as c:
        return c.execute(
            "INSERT INTO plays (release_id, track_position, artist, title, album,"
            " match_method, source, started_at, ended_at, correction_id)"
            " VALUES (?, ?, ?, ?, ?, 'shazam', ?, ?, ?, ?)",
            (*(song[f] for f in corrections.IDENTITY_FIELDS), source, start,
             start + seconds, pick),
        ).lastrowid


def saved_plays() -> list[tuple]:
    with histdb._conn() as c:
        return [tuple(r) for r in c.execute("SELECT * FROM plays ORDER BY id")]


def lines(**kw) -> list[dict]:
    return song_lines(**{"records_only": True, **kw})["lines"]


def brief(**kw) -> list[tuple]:
    return [(x["title"], x["play_ids"]) for x in lines(**kw)]


# ── What joins ───────────────────────────────────────────────────────


def test_one_song_saved_as_four_plays_is_one_line():
    at, ids = AT, []
    for gap in (14, 1, 14, 0):
        ids.append(save(KETTLE, at))
        at += 60 + gap * MINUTE
    assert lines() == [{
        "play_ids": ids, **KETTLE, "source": "vinyl", "started_at": AT,
        "ended_at": AT + 3 * 60 + 29 * MINUTE + 60,
        "can_fix": True, "removed": False, "was": None, "partly_was": None,
        "fix_id": None,
    }]


def test_a_gap_of_fifteen_minutes_parts_a_song():
    a = save(KETTLE, AT)
    b = save(KETTLE, AT + 60 + JOIN_S - 1)
    c = save(KETTLE, AT + 60 + JOIN_S - 1 + 60 + JOIN_S)
    assert brief() == [("Kettle", [c]), ("Kettle", [a, b])]


def test_another_song_between_parts_a_song():
    a, b, c = (save(s, AT + i * 60) for i, s in enumerate((KETTLE, DOORBELL, KETTLE)))
    assert brief() == [("Kettle", [c]), ("Doorbell", [b]), ("Kettle", [a])]


@pytest.mark.parametrize("other", [
    {"release_id": 103}, {"track_position": "B9"}, {"title": "Kettle (Live)"},
])
def test_another_record_position_or_title_is_another_song(other):
    save(KETTLE, AT)
    save({**KETTLE, **other}, AT + 60)
    assert len(lines()) == 2


def test_songs_on_no_owned_record_are_told_apart_by_artist_and_album():
    loose = {**KETTLE, "release_id": None, "track_position": None}
    a = save(loose, AT)
    b = save(loose, AT + 60)
    c = save({**loose, "artist": "Someone Else"}, AT + 120)
    assert brief() == [("Kettle", [c]), ("Kettle", [a, b])]


def test_airplay_between_two_plays_of_a_record_does_not_part_them():
    a = save(KETTLE, AT)
    air = save({**FERRY, "release_id": None}, AT + 100, source="airplay")
    b = save(KETTLE, AT + 200)
    assert brief() == [("Kettle", [a, b])]
    everything = lines(records_only=False)
    assert [(x["title"], x["play_ids"], x["can_fix"]) for x in everything] == [
        ("Night Ferry", [air], False), ("Kettle", [a, b], True),
    ]


def test_plays_in_the_same_second_are_in_the_order_they_were_saved():
    ids = [save(s, AT) for s in (KETTLE, DOORBELL, STAIRS)]
    assert [x["play_ids"] for x in lines()] == [[i] for i in reversed(ids)]
    assert [r["id"] for r in queries.recent()] == ids[::-1]
    assert [r["id"] for r in queries.recent(since=AT)] == ids[::-1]


# ── Pages ────────────────────────────────────────────────────────────


@pytest.mark.parametrize("while_paging", [False, True])
def test_paging_gives_every_play_once_and_every_line_whole(while_paging):
    ids, at = [], AT
    for n in range(130):
        # Every third song is saved as three plays, so some meet a page edge.
        song = {**KETTLE, "title": f"Song {n - n % 3 if n % 9 < 3 else n}"}
        source = "airplay" if n % 10 == 7 else "vinyl"
        ids.append(save(song, at, source=source))
        at += 0 if n % 11 == 0 else 60
    whole = song_lines(records_only=False, limit=200)
    assert whole["next"] is None

    got, before = [], None
    while True:
        page = song_lines(records_only=False, before=before, limit=10)
        got += page["lines"]
        before = page["next"]
        if before is None:
            break
        assert len(page["lines"]) == 10
        if while_paging:
            save(STAIRS, at + len(got) * 60)
    assert got == whole["lines"]
    assert sorted(i for x in got for i in x["play_ids"]) == ids
    assert any(len(x["play_ids"]) == 3 for x in got)


def test_the_last_full_page_says_it_is_the_last():
    for n in range(4):
        save({**KETTLE, "title": f"Song {n}"}, AT + n * 60)
    first = song_lines(records_only=True, limit=2)
    second = song_lines(records_only=True, limit=2, before=first["next"])
    assert len(second["lines"]) == 2
    assert second["next"] is None


@pytest.mark.parametrize("before", ["", "yesterday", "12", "1-2-3", "1-x"])
def test_a_place_to_go_on_from_that_makes_no_sense(before):
    with pytest.raises(ValueError):
        song_lines(records_only=True, before=before)


# ── Fixes ────────────────────────────────────────────────────────────


def _everywhere() -> dict:
    return {
        "lines": lines(),
        "recent": queries.recent(),
        "top": top_albums(0, 10),
        "stats": {r: get_album_stats(r) for r in (101, 102)},
        "days": heatmap(0),
        "wrapped": wrapped_summary(2025),
    }


@pytest.fixture
def a_side():
    return [
        save(s, AT + i * 200, 180) for i, s in enumerate((KETTLE, DOORBELL, STAIRS))
    ]


def test_a_fix_is_right_everywhere_and_undoing_it_brings_each_back(a_side):
    saved, before = saved_plays(), _everywhere()
    cid = corrections.fix_plays([a_side[2]], FERRY)
    now = _everywhere()
    line = now["lines"][0]
    assert {k: line[k] for k in FERRY} == FERRY
    assert (line["was"], line["partly_was"], line["fix_id"], line["removed"]) == (
        "Stairs", None, cid, False,
    )
    assert [r["title"] for r in now["recent"]] == ["Night Ferry", "Doorbell", "Kettle"]
    assert {(a["release_id"], a["plays"]) for a in now["top"]} == {(101, 1), (102, 1)}
    # An album's own count needs three of its tracks in one sitting.
    assert [now["stats"][r]["play_count"] for r in (101, 102)] == [0, 0]
    assert before["stats"][102]["play_count"] == 1
    assert [d["count"] for d in now["days"]] == [2]
    assert now["wrapped"]["albums_count"] == 2
    assert {a["artist"] for a in now["wrapped"]["top_artists"]} == {
        "Tin Orchard", "The Paper Lanterns",
    }

    assert corrections.mark_undone(cid)
    assert _everywhere() == before
    assert saved_plays() == saved


def test_a_change_to_the_song_before_it_joins_them_and_undo_parts_them():
    a = save(KETTLE, AT)
    b = save(DOORBELL, AT + 60)
    c = save(KETTLE, AT + 120)
    cid = corrections.fix_plays([b], KETTLE)
    [line] = lines()
    assert line["play_ids"] == [a, b, c]
    assert (line["was"], line["partly_was"], line["fix_id"]) == (None, "Doorbell", cid)
    corrections.mark_undone(cid)
    assert brief() == [("Kettle", [c]), ("Doorbell", [b]), ("Kettle", [a])]


@pytest.mark.parametrize(("songs", "names"), [
    ((KETTLE, DOORBELL, KETTLE), "Kettle and Doorbell"),
    ((DOORBELL, KETTLE, FERRY), "Doorbell, Kettle and Night Ferry"),
])
def test_a_line_changed_from_several_names_says_them_all_in_order(songs, names):
    ids = [save(s, AT + i * 60) for i, s in enumerate(songs)]
    cid = corrections.fix_plays(ids, STAIRS)
    [line] = lines()
    assert (line["was"], line["partly_was"], line["fix_id"]) == (names, None, cid)
    save(STAIRS, AT + len(songs) * 60)
    [line] = lines()
    assert (line["was"], line["partly_was"], line["fix_id"]) == (None, names, cid)


def test_remove_then_undo(a_side):
    saved, before = saved_plays(), _everywhere()
    cid = corrections.fix_plays([a_side[1]], None)
    now = _everywhere()
    line = now["lines"][1]
    assert {k: line[k] for k in DOORBELL} == DOORBELL
    assert (line["removed"], line["was"], line["partly_was"], line["fix_id"]) == (
        True, None, None, cid,
    )
    assert [r["title"] for r in now["recent"]] == ["Stairs", "Kettle"]
    assert now["stats"][102]["play_count"] == 0
    assert now["wrapped"]["tracks_count"] == 2
    assert corrections.get(cid)["kind"] == "remove"

    corrections.mark_undone(cid)
    assert _everywhere() == before
    assert saved_plays() == saved


def test_a_removed_play_and_one_that_is_not_are_two_lines():
    a, b, c = (save(KETTLE, AT + i * 60) for i in range(3))
    corrections.fix_plays([b], None)
    assert [(x["play_ids"], x["removed"]) for x in lines()] == [
        ([c], False), ([b], True), ([a], False),
    ]


def test_fix_then_fix_again_then_undo_twice(a_side):
    before = _everywhere()
    first = corrections.fix_plays([a_side[0]], FERRY)
    after_first = _everywhere()
    second = corrections.fix_plays([a_side[0]], STAIRS)
    line = lines()[-1]
    assert (line["title"], line["was"], line["fix_id"]) == ("Stairs", "Kettle", second)
    corrections.mark_undone(second)
    assert _everywhere() == after_first
    assert lines()[-1]["fix_id"] == first
    corrections.mark_undone(first)
    assert _everywhere() == before


def test_a_fix_covers_all_its_plays_or_none(a_side):
    with pytest.raises(LookupError):
        corrections.fix_plays([*a_side, 999], FERRY)
    with histdb._conn() as c:
        for table in ("corrections", "play_fixes"):
            assert c.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0


# ── Plays saved under a pick ─────────────────────────────────────────


def _pick(before: dict | None) -> int:
    return corrections.add(
        "pick", release_id=102, track_position="A1", before=before,
    )


def _undo_pick(cid: int) -> None:
    corrections.mark_undone(cid)
    corrections.restore_plays(cid)


def test_a_play_an_undone_pick_put_back_shows_no_fix():
    pick = _pick(DOORBELL)
    play = save(KETTLE, AT, pick=pick)
    _undo_pick(pick)
    [line] = lines()
    assert (line["title"], line["was"], line["partly_was"], line["fix_id"]) == (
        "Doorbell", None, None, None,
    )
    # What it is changed from is what it was put back as, not the lost pick.
    cid = corrections.fix_plays([play], STAIRS)
    assert (lines()[0]["title"], lines()[0]["was"]) == ("Stairs", "Doorbell")
    corrections.mark_undone(cid)
    assert lines() == [line]
    corrections.fix_plays([play], None)
    assert (lines()[0]["title"], lines()[0]["removed"]) == ("Doorbell", True)


def test_a_play_dropped_with_an_undone_pick_is_not_a_line_and_parts_nothing():
    a = save(DOORBELL, AT)
    pick = _pick(None)
    save(KETTLE, AT + 60, pick=pick)
    b = save(DOORBELL, AT + 120)
    _undo_pick(pick)
    assert brief() == [("Doorbell", [a, b])]


@pytest.mark.parametrize("fixed_to", [STAIRS, None])
def test_undoing_a_pick_leaves_a_fix_made_since_standing(fixed_to):
    pick = _pick(DOORBELL)
    play = save(KETTLE, AT, pick=pick)
    corrections.mark_undone(corrections.fix_plays([play], FERRY))
    cid = corrections.fix_plays([play], fixed_to)
    _undo_pick(pick)
    [line] = lines()
    assert (line["fix_id"], line["removed"]) == (cid, fixed_to is None)
    assert [r["title"] for r in queries.recent()] == (["Stairs"] if fixed_to else [])
    corrections.mark_undone(cid)
    assert [r["title"] for r in queries.recent()] == ["Doorbell"]


def test_a_correction_says_when_and_what(a_side):
    got = corrections.get(corrections.fix_plays(a_side[:2], FERRY))
    assert (got["kind"], got["release_id"], got["track_position"], got["before"]) == (
        "fix", 101, "A1", None,
    )
    assert abs(got["at"] - time.time()) < 5
