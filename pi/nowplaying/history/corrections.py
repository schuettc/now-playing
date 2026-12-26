"""What the user said was wrong, kept beside the plays it corrects.

One row per correction. ``kind`` is ``pick`` (this track is playing),
``record`` (it is this record), ``refuse`` (it is not that track), ``fix``
(a past play was really this track) or ``remove`` (a past play should not
be there). ``before`` is the identity shown before it: ``release_id``,
``track_position``, ``artist``, ``title`` and ``album``, or None when
nothing was shown. When that was itself a pick, ``pick`` is its id.

Every function blocks on SQLite; callers on the event loop use
``asyncio.to_thread``.
"""
from __future__ import annotations

import json
import time

from .db import _conn

IDENTITY_FIELDS = ("release_id", "track_position", "artist", "title", "album")


def add(
    kind: str, *, release_id: int | None, track_position: str | None,
    before: dict | None,
) -> int:
    """Save a correction and return its id."""
    kept = None
    if before is not None:
        kept = {f: before.get(f) for f in IDENTITY_FIELDS}
        if before.get("pick"):
            kept["pick"] = before["pick"]["id"]
        kept = json.dumps(kept)
    with _conn() as conn:
        cur = conn.execute(
            "INSERT INTO corrections (kind, at, release_id, track_position, before)"
            " VALUES (?, ?, ?, ?, ?)",
            (kind, int(time.time()), release_id, track_position, kept),
        )
        return int(cur.lastrowid)


def get(correction_id: int) -> dict | None:
    with _conn() as conn:
        row = conn.execute(
            "SELECT * FROM corrections WHERE id = ?", (correction_id,),
        ).fetchone()
    if row is None:
        return None
    out = dict(row)
    out["before"] = json.loads(out["before"]) if out["before"] else None
    return out


def mark_undone(correction_id: int) -> bool:
    """False when there is no such correction or it is already undone."""
    with _conn() as conn:
        cur = conn.execute(
            "UPDATE corrections SET undone_at = ? WHERE id = ? AND undone_at IS NULL",
            (int(time.time()), correction_id),
        )
        return cur.rowcount == 1


def restore_plays(correction_id: int) -> int:
    """Show the plays saved under an undone pick as what was shown before it,
    or drop them from every list when nothing was. Returns how many.

    What was shown before may be an earlier pick that is undone too: then it
    is what was before that one. So the plays of picks already undone back to
    this one are restored again."""
    correction = get(correction_id)
    if correction is None:
        return 0
    restored = _restore_to(correction_id, _standing_before(correction))
    with _conn() as conn:
        rows = conn.execute(
            "SELECT id, before FROM corrections"
            " WHERE undone_at IS NOT NULL AND id > ?", (correction_id,),
        ).fetchall()
    for row in rows:
        if row["before"] and json.loads(row["before"]).get("pick") == correction_id:
            restored += restore_plays(row["id"])
    return restored


def _standing_before(correction: dict) -> dict | None:
    """What was shown before the correction, seen past every pick that has
    been undone."""
    before = correction["before"]
    while before and before.get("pick"):
        earlier = get(before["pick"])
        if earlier is None or earlier["undone_at"] is None:
            break
        before = earlier["before"]
    return before


def _restore_to(correction_id: int, before: dict | None) -> int:
    identity = before or {}
    with _conn() as conn:
        cur = conn.execute(
            "INSERT INTO play_fixes"
            " (play_id, correction_id, removed, release_id, track_position,"
            "  artist, title, album)"
            " SELECT id, NULL, ?, ?, ?, ?, ?, ? FROM plays WHERE correction_id = ?",
            (
                int(before is None),
                *(identity.get(f) for f in IDENTITY_FIELDS),
                correction_id,
            ),
        )
        return cur.rowcount
