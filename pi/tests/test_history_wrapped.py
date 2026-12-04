"""wrapped_summary(): the year's vinyl recap counted from the plays table."""
from __future__ import annotations

from datetime import date, datetime

import pytest

from nowplaying.history import db as histdb
from nowplaying.history import wrapped_summary

YEAR = 2026
TODAY = date(2026, 12, 3)


@pytest.fixture(autouse=True)
def temp_db(tmp_path, monkeypatch):
    monkeypatch.setattr(histdb, "DB_PATH", tmp_path / "play_history.sqlite")
    histdb.init_db()


def _ts(month: int, day: int, hour: int, minute: int = 0, year: int = YEAR) -> int:
    return int(datetime(year, month, day, hour, minute).timestamp())


def _play(start: int, minutes: float, *, title="Blank", artist="Failure",
          album="Fantastic Planet", release_id: int | None = 1,
          match_method="fingerprint", source="vinyl") -> int:
    end = start + int(minutes * 60)
    with histdb._conn() as c:
        c.execute(
            "INSERT INTO plays (release_id, track_position, artist, title, album,"
            " match_method, source, started_at, ended_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (release_id, None, artist, title, album, match_method, source, start, end),
        )
    return end


def _summary():
    return wrapped_summary(YEAR, today=TODAY)


def test_rows_two_minutes_apart_join_and_five_minutes_apart_do_not():
    end = _play(_ts(3, 1, 13), 4)
    _play(end + 120, 4, title="Saturday Savior")
    end = _play(_ts(3, 2, 13), 4)
    _play(end + 300, 4, title="Saturday Savior")
    s = _summary()
    assert s["sessions"] == 3
    assert s["days"] == 2


def test_total_minutes_is_the_sum_of_session_lengths():
    end = _play(_ts(3, 1, 13), 4)
    _play(end + 120, 4, title="Saturday Savior")   # session of 10 min
    _play(_ts(3, 1, 18), 22)                        # session of 22 min
    s = _summary()
    assert s["minutes"] == 32
    assert s["sides"] == 1


def test_albums_and_artists_rank_by_minutes_credited_until_the_next_row():
    t = _ts(4, 1, 20)
    t = _play(t, 3, album="Short", artist="A", release_id=10)
    _play(t + 60, 10, album="Long", artist="B", release_id=20)  # gap credited to Short
    _play(_ts(4, 2, 20), 30, album="Short", artist="A", release_id=10)
    s = _summary()
    assert [a["album"] for a in s["top_albums"]] == ["Short", "Long"]
    assert s["top_albums"][0] == {
        "release_id": 10, "album": "Short", "artist": "A", "minutes": 34, "sessions": 2,
    }
    assert s["top_albums"][1]["minutes"] == 10
    assert s["top_artists"] == [{"artist": "A", "minutes": 34}, {"artist": "B", "minutes": 10}]
    assert s["albums_count"] == 2
    assert s["artists_count"] == 2


def test_corrupted_shazam_row_is_ignored_and_untagged_row_folds_into_its_release():
    _play(_ts(5, 1, 12), 10, release_id=7)
    _play(_ts(5, 2, 12), 10, release_id=None, match_method="shazam")
    _play(_ts(5, 3, 12), 10, release_id=None, match_method="shazam",
          title="Fantastic Planet")  # album == title: a leaked track title
    s = _summary()
    assert s["minutes"] == 20
    assert s["albums_count"] == 1
    assert s["top_albums"][0]["release_id"] == 7
    assert s["top_albums"][0]["minutes"] == 20


def test_top_track_is_the_one_with_the_most_rows():
    _play(_ts(6, 1, 12), 30, title="Long Song")
    _play(_ts(6, 2, 12), 4)
    _play(_ts(6, 3, 12), 4)
    s = _summary()
    assert s["top_track"] == {"artist": "Failure", "title": "Blank", "plays": 2}
    assert s["tracks_count"] == 2


def test_streak_counts_consecutive_days_across_a_gap():
    for d in (1, 2, 3, 5, 6):
        _play(_ts(7, d, 12), 10)
    s = _summary()
    assert s["streak_days"] == 3
    assert s["days"] == 5


def test_other_years_and_non_vinyl_rows_are_excluded():
    _play(_ts(8, 1, 12), 10)
    _play(_ts(8, 1, 12, year=2025), 10)
    _play(_ts(8, 2, 12), 10, source="airplay")
    s = _summary()
    assert s["minutes"] == 10
    assert s["first_day"] == "2026-01-01"
    assert s["last_day"] == "2026-12-03"


def test_clock_and_longest_session():
    t = _play(_ts(9, 25, 13, 10), 40, album="Kid A", artist="Radiohead", release_id=3)
    _play(t, 20, album="Amnesiac", artist="Radiohead", release_id=4)
    _play(_ts(9, 26, 8), 5)
    s = _summary()
    assert s["hours"][13] == 60 and s["hours"][8] == 5 and sum(s["hours"]) == 65
    assert len(s["weekdays"]) == 7
    assert s["weekdays"][date(2026, 9, 25).weekday()] == 60
    longest = s["longest_session"]
    assert longest["minutes"] == 60
    assert longest["artist"] == "Radiohead"
    assert longest["albums"] == ["Kid A", "Amnesiac"]
    assert longest["started_at"] == _ts(9, 25, 13, 10)


def test_empty_year_returns_zeros():
    s = wrapped_summary(2025, today=TODAY)
    assert s["year"] == 2025
    assert s["first_day"] == "2025-01-01" and s["last_day"] == "2025-12-31"
    assert s["minutes"] == 0 and s["sessions"] == 0 and s["days"] == 0
    assert s["top_albums"] == [] and s["top_artists"] == []
    assert s["top_track"] is None and s["longest_session"] is None
    assert s["hours"] == [0] * 24 and s["weekdays"] == [0] * 7
    assert s["streak_days"] == 0 and s["sides"] == 0
