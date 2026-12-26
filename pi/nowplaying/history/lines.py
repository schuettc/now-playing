"""Past plays as the songs a person played.

One song is often saved as several plays. ``song_lines`` joins the ones that
follow each other into one line, with what the user fixed about it.
"""
from __future__ import annotations

import re
import sqlite3

from .corrections import IDENTITY_FIELDS
from .db import _conn

JOIN_S = 15 * 60  # a play starting this long after the one before ended is another time

_CURSOR = re.compile(r"(\d+)-(\d+)")

# ``back_*`` is what an undone pick put the play back as. A later fix was
# made to that, not to what was saved under the pick. A play removed with no
# correction to undo went with such a pick, and is no line.
_PLAYS_SQL = """
    SELECT v.*, b.id AS back_id, b.release_id AS back_release_id,
           b.track_position AS back_track_position, b.artist AS back_artist,
           b.title AS back_title, b.album AS back_album
    FROM plays_fixed v
    LEFT JOIN play_fixes b ON b.removed = 0 AND b.id = (
        SELECT MAX(id) FROM play_fixes
        WHERE play_id = v.id AND correction_id IS NULL
    )
    WHERE NOT (v.removed = 1 AND v.fix_id IS NULL)
      AND (v.source = 'vinyl' OR NOT ?)
    ORDER BY v.started_at, v.id
"""


def _play(row: sqlite3.Row) -> dict:
    """The play as it stands, and as it stood before it was fixed."""
    play = dict(row)
    if play["back_id"] is not None:
        play["was_title"] = play["back_title"]
        if play["removed"]:
            play.update({f: play[f"back_{f}"] for f in IDENTITY_FIELDS})
    return play


def _song(play: dict) -> tuple:
    """What two plays must share to be the same song. With no release, the
    artist and album say which record it is."""
    record = play["release_id"]
    if record is None:
        record = (play["artist"], play["album"])
    return record, play["track_position"], play["title"], play["removed"]


def _joins(play: dict, before: dict) -> bool:
    return (
        _song(play) == _song(before)
        and play["started_at"] - before["ended_at"] < JOIN_S
    )


def _group(plays: list[dict]) -> list[list[dict]]:
    """The plays of each line, by when the line began. Only plays of one
    source follow each other."""
    groups: list[list[dict]] = []
    latest: dict[str | None, list[dict]] = {}
    for play in plays:
        group = latest.get(play["source"])
        if group is None or not _joins(play, group[-1]):
            group = latest[play["source"]] = []
            groups.append(group)
        group.append(play)
    return groups


def _named(titles: list[str]) -> str | None:
    """Each title once, in order: "A, B and C"."""
    *others, last = dict.fromkeys(titles) or [None]
    return f"{', '.join(others)} and {last}" if others else last


def _line(plays: list[dict]) -> dict:
    first, last = plays[0], plays[-1]
    fixed = [p for p in plays if p["fix_id"] is not None]
    was = _named([p["was_title"] for p in fixed if not p["removed"]])
    whole = len(fixed) == len(plays)
    return {
        "play_ids": [p["id"] for p in plays],
        **{f: first[f] for f in IDENTITY_FIELDS},
        "source": first["source"],
        "started_at": first["started_at"],
        "ended_at": last["ended_at"],
        "can_fix": first["source"] == "vinyl",
        "removed": bool(first["removed"]),
        "was": was if whole else None,
        "partly_was": None if whole else was,
        "fix_id": max((p["fix_id"] for p in fixed), default=None),
    }


def _began(plays: list[dict]) -> tuple[int, int]:
    return plays[0]["started_at"], plays[0]["id"]


def _read_cursor(before: str) -> tuple[int, int]:
    at = _CURSOR.fullmatch(before)
    if at is None:
        raise ValueError(f"no such place in the list: {before!r}")
    return int(at[1]), int(at[2])


def song_lines(
    *, records_only: bool, before: str | None = None, limit: int = 50,
) -> dict:
    """``{"lines", "next"}``, newest first. ``next`` is the ``before`` of the
    page after this one, None at the end: where the last line began, so what
    is played meanwhile moves no line to another page. Raises ValueError for
    a ``before`` that is not one."""
    until = _read_cursor(before) if before is not None else None
    with _conn() as conn:
        plays = [_play(r) for r in conn.execute(_PLAYS_SQL, (records_only,))]
    groups = [
        g for g in reversed(_group(plays)) if until is None or _began(g) < until
    ]
    page = groups[:limit]
    return {
        "lines": [_line(g) for g in page],
        "next": "{}-{}".format(*_began(page[-1])) if len(groups) > limit else None,
    }
