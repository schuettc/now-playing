"""The rules for how long a pick holds, on their own."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from nowplaying.orchestrator.pick import (
    Pick, next_position, on_match, on_quiet, on_record, time_is_up,
)

T0 = datetime(2026, 12, 26, 11, 50, tzinfo=timezone.utc)

SIDES = [
    {"position": p, "side": p[0], "title": t}
    for p, t in (
        ("A3", "How Can I Sing Like a Girl"), ("A4", "Exquisite Dead Guy"),
        ("A5", "Metal Detector"), ("B1", "New York City"), ("B2", "Your Own"),
    )
]
NO_SIDES = [
    {"position": str(n), "side": None, "title": f"Song {n}"} for n in range(1, 32)
]


def _pick(position: str | None = "A4", **over) -> Pick:
    return Pick(**{
        "correction_id": 7, "release_id": 1, "track_position": position,
        "picked_at": T0, "started_at": T0, "duration_s": 122.0, **over,
    })


def _hear(pick: Pick, tracks: list[dict], *positions: str | None) -> list[bool]:
    """What on_match says of each clip in turn, 15 s apart; None is a miss."""
    said = []
    for i, pos in enumerate(positions, start=1):
        if pos is None:
            continue
        said.append(on_match(
            pick, tracks, 1, pos, None, T0 + timedelta(seconds=15 * i),
        ))
    return said


def test_an_earlier_track_never_ends_a_pick():
    assert _hear(_pick("8"), NO_SIDES, "5", "5", "5") == [False] * 3
    assert _hear(_pick("12"), NO_SIDES, "7", "7", "7", "7") == [False] * 4


def test_the_next_track_twice_in_a_row_ends_it():
    assert _hear(_pick(), SIDES, "A5", "A5") == [False, True]
    assert _hear(_pick(), SIDES, "A5", None, "A5") == [False, True]
    assert _hear(_pick(), SIDES, "A5", "A4", "A5") == [False] * 3
    assert _hear(_pick(), SIDES, "A5", "A3", "A5") == [False] * 3


def test_clips_from_before_the_pick_say_nothing():
    pick = _pick()
    for s in (-20, 0):
        assert on_match(pick, SIDES, 1, "A5", None, T0 + timedelta(seconds=s)) is False
    assert _hear(pick, SIDES, "A5") == [False]


def test_after_a_quiet_any_other_track_twice_in_a_row_ends_it():
    assert _hear(_pick(), SIDES, "B2", "B2") == [False, False]
    assert _hear(_pick(quiet_since=True), SIDES, "B2", "B2") == [False, True]


def test_a_quiet_starts_the_count_again_except_for_the_next_track():
    pick = _pick()
    _hear(pick, SIDES, "B2", "B2")
    on_quiet(pick, SIDES)
    assert pick.quiet_since is True
    assert _hear(pick, SIDES, "B2", "B2") == [False, True]

    pick = _pick()
    _hear(pick, SIDES, "A5")
    on_quiet(pick, SIDES)
    assert _hear(pick, SIDES, "A5") == [True]


def test_the_same_title_on_another_record_is_the_picked_records_track():
    pick = _pick()
    assert on_record(pick, SIDES, 2, "A6", "Metal Detector (Remastered)") == (1, "A5")
    assert on_record(pick, SIDES, 2, "A6", "Something Else") == (2, "A6")
    assert on_record(pick, SIDES, None, None, "Metal Detector") == (1, "A5")
    said = [
        on_match(pick, SIDES, 2, "A6", "Metal Detector", T0 + timedelta(seconds=s))
        for s in (15, 30)
    ]
    assert said == [False, True]


def test_a_title_the_record_has_twice_counts_as_the_picked_one():
    tracks = [
        {"position": "A1", "side": "A", "title": "Theme"},
        {"position": "A4", "side": "A", "title": "Theme (Reprise)"},
    ]
    assert on_record(_pick(), tracks, 2, "B1", "Theme") == (1, "A4")


def test_the_picked_record_with_no_track_named_says_nothing():
    pick = _pick(quiet_since=True)
    for s in (15, 30, 45):
        assert on_match(pick, SIDES, 1, None, "A Suite", T0 + timedelta(seconds=s)) is False
    assert pick.run == 0


def test_two_different_songs_the_catalog_lacks_are_not_a_run():
    pick = _pick(quiet_since=True)
    said = [
        on_match(pick, SIDES, None, None, title, T0 + timedelta(seconds=s))
        for title, s in (("One", 15), ("Two", 30), ("Two", 45))
    ]
    assert said == [False, False, True]


def test_a_picked_record_holds_whatever_track_of_it_is_heard():
    pick = _pick(None, quiet_since=True)
    assert _hear(pick, SIDES, "A3", "A3", "B2", "B2") == [False] * 4


def test_a_picked_record_gives_way_to_another_only_after_a_quiet():
    def hear(pick: Pick) -> list[bool]:
        return [
            on_match(pick, SIDES, 2, "C1", "Else", T0 + timedelta(seconds=s))
            for s in (15, 30)
        ]

    assert hear(_pick(None)) == [False, False]
    assert hear(_pick(None, quiet_since=True)) == [False, True]


def test_next_position_follows_the_side_or_the_list():
    assert next_position(NO_SIDES, "1") == "2"
    assert next_position(NO_SIDES, "9") == "10"
    assert next_position(NO_SIDES, "31") is None
    assert next_position(SIDES, "A4") == "A5"
    assert next_position(SIDES, "A5") is None
    assert next_position(SIDES, "Z9") is None


def test_time_is_up_at_the_songs_length_and_not_before():
    pick = _pick()
    assert time_is_up(pick, T0 + timedelta(seconds=121)) is False
    assert time_is_up(pick, T0 + timedelta(seconds=122)) is True
    assert time_is_up(_pick(duration_s=None), T0 + timedelta(days=1)) is False
