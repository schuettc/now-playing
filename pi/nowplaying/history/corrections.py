"""What the user said was wrong, kept beside the plays it corrects.

One row per correction. ``kind`` is ``pick`` (this track is playing),
``record`` (it is this record), ``refuse`` (it is not that track), ``fix``
(a past play was really this track) or ``remove`` (a past play should not
be there). ``before`` is the identity shown before it: ``release_id``,
``track_position``, ``artist``, ``title`` and ``album``, or None when
nothing was shown. When that was itself a pick, ``pick`` is its id. A
``fix`` or a ``remove`` keeps none: the saved plays say what they were.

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


def saved_plays(play_ids: list[int]) -> list[dict]:
    """The ``id``, ``source`` and ``correction_id`` of the plays there are."""
    with _conn() as conn:
        return [dict(r) for r in conn.execute(
            "SELECT id, source, correction_id FROM plays"
            " WHERE id IN (SELECT value FROM json_each(?))",
            (json.dumps(play_ids),),
        )]


def fix_plays(play_ids: list[int], identity: dict | None) -> int:
    """Show the plays as ``identity``, or with None as removed, under one
    correction. Returns its id. Raises LookupError, with nothing written,
    when one of the plays doesn't exist."""
    shown = identity or {}
    with _conn() as conn:
        correction_id = conn.execute(
            "INSERT INTO corrections (kind, at, release_id, track_position)"
            " VALUES (?, ?, ?, ?)",
            (
                "remove" if identity is None else "fix", int(time.time()),
                shown.get("release_id"), shown.get("track_position"),
            ),
        ).lastrowid
        fixed = conn.execute(
            "INSERT INTO play_fixes"
            " (play_id, correction_id, removed, release_id, track_position,"
            "  artist, title, album)"
            " SELECT id, ?, ?, ?, ?, ?, ?, ? FROM plays"
            " WHERE id IN (SELECT value FROM json_each(?))",
            (
                correction_id, int(identity is None),
                *(shown.get(f) for f in IDENTITY_FIELDS), json.dumps(play_ids),
            ),
        ).rowcount
        if fixed != len(set(play_ids)):
            raise LookupError("a play to fix doesn't exist")
        return int(correction_id)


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
    """A fix the user made to one of the plays since still stands, on top of
    what the play is put back as: the newest row decides, so it is written
    again."""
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
        conn.execute(
            "INSERT INTO play_fixes"
            " (play_id, correction_id, removed, release_id, track_position,"
            "  artist, title, album)"
            " SELECT f.play_id, f.correction_id, f.removed, f.release_id,"
            "  f.track_position, f.artist, f.title, f.album"
            " FROM play_fixes f"
            " JOIN plays p ON p.id = f.play_id AND p.correction_id = ?"
            " JOIN corrections c ON c.id = f.correction_id AND c.undone_at IS NULL"
            " GROUP BY f.play_id, f.correction_id ORDER BY MIN(f.id)",
            (correction_id,),
        )
        return cur.rowcount
