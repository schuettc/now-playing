"""SQLite schema + write path for play history.

Schema:
    plays(
        id INTEGER PRIMARY KEY,
        release_id INTEGER,        -- nullable for shazam-only matches
        track_position TEXT,
        artist TEXT,
        title TEXT,
        album TEXT,
        match_method TEXT,         -- shazam / fingerprint / fingerprint-anchor / predicted / sonos-didl / sonos-polled / user-identified / user-selected / unmatched
        source TEXT,               -- vinyl / streaming / airplay / ...
        started_at INTEGER,        -- unix seconds
        ended_at INTEGER,          -- unix seconds (extended on repeat heartbeats)
        correction_id INTEGER      -- the pick it was saved under, else null
    )
    corrections, play_fixes        -- what the user corrected; see corrections.py
    plays_fixed                    -- view: plays with the active fixes applied

A saved play is never edited to correct it. Lists and counts read
``plays_fixed WHERE removed = 0``; only the coalescing here reads ``plays``.

The orchestrator calls `record_play(payload)` for every recognition that has
a title. One play is ONE row; a call extends the last row's ended_at instead
of inserting when it is the same (release_id, track_position, artist, title)
and any of:
  - it arrives within COALESCE_WINDOW_S of the row's end (heartbeat cadence);
  - the caller passes ``extend_only`` (the broadcaster suppressed the publish
    as content-identical; such a call never inserts);
  - the track was paused since the row was last written and resumes within
    ALBUM_SESSION_GAP_S.
A play saved under one pick never joins a row saved under another or none.
"""
from __future__ import annotations

import asyncio
import logging
import sqlite3
import time
from pathlib import Path

log = logging.getLogger("nowplaying.history")

REPO_ROOT = Path(__file__).resolve().parents[3]
PI_DIR = REPO_ROOT / "pi"
DATA_DIR = PI_DIR / "data"
DB_PATH = DATA_DIR / "play_history.sqlite"

COALESCE_WINDOW_S = 60  # extend an existing row if heartbeats arrive within this window
ALBUM_SESSION_GAP_S = 30 * 60  # gap > this between consecutive same-release rows starts a new session

# A session only counts toward an album's play count if at least this many
# distinct tracks from the album were heard during it. Prevents streaming
# playlists that happen to include a single track from an album from
# inflating that album's "Played N times" stat. None track_positions are
# treated as a single bucket — conservative for the unknown-track case.
MIN_TRACKS_PER_SESSION = 3

# Serializes concurrent record_play calls — without this, a Sonos event and a
# Vinyl heartbeat arriving simultaneously could both SELECT the same "last" row
# and both INSERT, creating duplicate rows for the same play.
_write_lock = asyncio.Lock()

# (source, artist, title) of the track last reported PAUSED_PLAYBACK, cleared
# when a row is written. A PLAYING report for the same track is a resume of
# the play already on the last row, however long the pause outlasted
# COALESCE_WINDOW_S, up to ALBUM_SESSION_GAP_S.
_paused_track: tuple[str, str, str] | None = None


def _track_identity(payload: dict) -> tuple[str, str, str]:
    return (
        payload.get("source") or "",
        payload.get("artist") or "",
        payload.get("title") or "",
    )


def _conn() -> sqlite3.Connection:
    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    return conn


_CORRECTIONS_SCHEMA = """
    CREATE TABLE IF NOT EXISTS corrections (
        id INTEGER PRIMARY KEY,
        kind TEXT NOT NULL,
        at INTEGER NOT NULL,
        release_id INTEGER,
        track_position TEXT,
        before TEXT,
        undone_at INTEGER
    );
    CREATE TABLE IF NOT EXISTS play_fixes (
        id INTEGER PRIMARY KEY,
        play_id INTEGER NOT NULL,
        correction_id INTEGER,
        removed INTEGER NOT NULL DEFAULT 0,
        release_id INTEGER,
        track_position TEXT,
        artist TEXT,
        title TEXT,
        album TEXT
    );
    CREATE INDEX IF NOT EXISTS idx_play_fixes_play_id ON play_fixes(play_id);
"""

# The newest active fix decides a play. A fix is active while its correction
# is not undone; one with no correction was made by an undo and stays. A
# removed play keeps saying what was saved.
_PLAYS_FIXED_VIEW = """
    CREATE VIEW IF NOT EXISTS plays_fixed AS
    SELECT
        p.id,
        CASE WHEN f.removed = 0 THEN f.release_id ELSE p.release_id END AS release_id,
        CASE WHEN f.removed = 0 THEN f.track_position ELSE p.track_position END
            AS track_position,
        CASE WHEN f.removed = 0 THEN f.artist ELSE p.artist END AS artist,
        CASE WHEN f.removed = 0 THEN f.title ELSE p.title END AS title,
        CASE WHEN f.removed = 0 THEN f.album ELSE p.album END AS album,
        CASE WHEN f.removed = 0 THEN 'user-identified' ELSE p.match_method END
            AS match_method,
        p.source, p.started_at, p.ended_at, p.correction_id,
        COALESCE(f.removed, 0) AS removed,
        f.correction_id AS fix_id,
        CASE WHEN f.id IS NOT NULL THEN p.title END AS was_title
    FROM plays p
    LEFT JOIN play_fixes f ON f.id = (
        SELECT MAX(x.id) FROM play_fixes x
        LEFT JOIN corrections c ON c.id = x.correction_id
        WHERE x.play_id = p.id
          AND (x.correction_id IS NULL OR c.undone_at IS NULL)
    )
"""


def init_db() -> None:
    """Create the schema if missing. Called once at startup; subsequent
    `_conn()` calls assume the directory and file exist."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    with _conn() as conn:
        # WAL mode: orchestrator writes (~every 15s) and /history reads
        # concurrently — without WAL, readers can collide with writers and
        # raise "database is locked" on the Pi's SD card under load.
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute(
            """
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
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_plays_started_at ON plays(started_at DESC)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_plays_release_id ON plays(release_id) WHERE release_id IS NOT NULL"
        )
        columns = {r["name"] for r in conn.execute("PRAGMA table_info(plays)")}
        if "correction_id" not in columns:
            conn.execute("ALTER TABLE plays ADD COLUMN correction_id INTEGER")
        conn.executescript(_CORRECTIONS_SCHEMA)
        conn.execute(_PLAYS_FIXED_VIEW)
        conn.commit()


def _compat(a: str | None, b: str | None) -> bool:
    """Loose-equality used for coalesce — treats None on either side as a
    wildcard so the polled-enrichment case (Sonos publishes a partial payload
    first, then re-publishes the same track with enriched metadata) updates
    the existing row instead of creating a duplicate.
    """
    if a is None or b is None:
        return True
    return (a or "") == (b or "")


def _pick_id(payload: dict) -> int | None:
    """The correction this payload's play is saved under, or None."""
    return (payload.get("pick") or {}).get("id")


def _pick_was_undone(conn: sqlite3.Connection, payload: dict) -> bool:
    """True for a play still on its way when its pick was undone."""
    return conn.execute(
        "SELECT 1 FROM corrections WHERE id = ? AND undone_at IS NOT NULL",
        (_pick_id(payload),),
    ).fetchone() is not None


def _row_matches(row: sqlite3.Row, payload: dict) -> bool:
    """Coalesce-target check. Title is the strong key. release_id, artist,
    album, and track_position are wildcard-compared so None→value enrichment
    doesn't split one play into two rows. Source MUST match — playing the
    same track via vinyl and Sonos within the coalesce window should be
    two separate plays, not one. So must the pick it was saved under:
    undoing a pick takes back that pick's rows and no others.
    """
    if row["correction_id"] != _pick_id(payload):
        return False
    if (row["source"] or "") != (payload.get("source") or ""):
        return False
    return (
        _compat(row["release_id"], payload.get("release_id"))
        and _compat(row["track_position"], payload.get("track_position"))
        and _compat(row["title"], payload.get("title"))
        and _compat(row["artist"], payload.get("artist"))
        and _compat(row["album"], payload.get("album"))
    )


# Confirmed match_method values overwrite predicted/unmatched on coalesce.
# A predicted entry that Shazam later confirms should be audited as a Shazam
# play, not a prediction. See docs/features/tracklist-aware-advancement/.
_CONFIRMED_METHODS = (
    "shazam",
    "sonos-didl",
    "sonos-polled",
    "user-selected",
    "user-identified",
)


def _within_coalesce_window(
    last: sqlite3.Row | None, now: int, extend_only: bool = False,
) -> bool:
    """Clock-jump guard: if the system clock has moved backward (Pi has no
    RTC; NTP sync after long offline can jump), `now` may be less than the
    previous row's ended_at. Don't coalesce in that case — the resulting row
    would have ended_at < started_at.

    ``extend_only`` drops the COALESCE_WINDOW_S upper bound (keeping the
    clock-jump guard): the broadcaster has already ruled this publish
    content-identical to what's on screen, so it is the same continuous
    play no matter how long ago the last heartbeat was. The window only
    existed to separate distinct plays; the broadcaster now does that job.
    """
    if last is None:
        return False
    last_end = int(last["ended_at"])
    if now < last_end:
        return False
    return extend_only or (now - last_end) <= COALESCE_WINDOW_S


def _resumes_paused_play(last: sqlite3.Row, payload: dict, now: int) -> bool:
    """True when ``payload`` resumes the paused play on ``last``."""
    if _paused_track != _track_identity(payload):
        return False
    return 0 <= now - int(last["ended_at"]) <= ALBUM_SESSION_GAP_S


def _apply_coalesce_update(
    conn: sqlite3.Connection, row_id: int, payload: dict, now: int,
) -> None:
    """Run the UPDATE that extends ended_at and upgrades None fields with
    newly-arrived values. match_method: confirmed methods (shazam/sonos-*/
    user-*) overwrite predicted/unmatched; otherwise existing value is kept."""
    new_method = payload.get("match_method")
    method_overwrite = new_method if new_method in _CONFIRMED_METHODS else None
    conn.execute(
        """
        UPDATE plays SET
            ended_at = ?,
            release_id     = COALESCE(release_id, ?),
            artist         = COALESCE(artist, ?),
            title          = COALESCE(title, ?),
            album          = COALESCE(album, ?),
            track_position = COALESCE(track_position, ?),
            match_method   = CASE
                WHEN ? IS NOT NULL THEN ?
                ELSE COALESCE(match_method, ?)
            END
        WHERE id=?
        """,
        (
            now,
            payload.get("release_id"),
            payload.get("artist"),
            payload.get("title"),
            payload.get("album"),
            payload.get("track_position"),
            method_overwrite,
            method_overwrite,
            new_method,
            row_id,
        ),
    )
    conn.commit()


def _coalesce_existing_row(
    conn: sqlite3.Connection, last: sqlite3.Row, payload: dict, now: int,
) -> dict:
    """Extend an existing row's ended_at and upgrade any None fields with
    newly-arrived values (polled enrichment). Existing non-None values are
    preserved. Returns the row-info dict for the updated row.
    """
    row_id = last["id"]
    _apply_coalesce_update(conn, row_id, payload, now)
    row = conn.execute(
        "SELECT id, started_at, ended_at, artist, title, album FROM plays WHERE id = ?",
        (row_id,),
    ).fetchone()
    return {
        "id": int(row["id"]),
        "started_at": int(row["started_at"]),
        "ended_at": int(row["ended_at"]),
        "artist": row["artist"],
        "title": row["title"],
        "album": row["album"],
        "inserted": False,
    }


def _insert_new_row(
    conn: sqlite3.Connection, payload: dict, title: str, now: int,
) -> dict:
    """Insert a fresh play row and return its row-info dict."""
    cur = conn.execute(
        """
        INSERT INTO plays
            (release_id, track_position, artist, title, album,
             match_method, source, started_at, ended_at, correction_id)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            payload.get("release_id"),
            payload.get("track_position"),
            payload.get("artist"),
            title,
            payload.get("album"),
            payload.get("match_method"),
            payload.get("source"),
            now,
            now,
            _pick_id(payload),
        ),
    )
    conn.commit()
    return {
        "id": int(cur.lastrowid),
        "started_at": now,
        "ended_at": now,
        "artist": payload.get("artist"),
        "title": title,
        "album": payload.get("album"),
        "inserted": True,
    }


def _write_play_row(
    payload: dict, title: str, now: int, extend_only: bool = False,
) -> dict | None:
    """Open a connection, decide coalesce-vs-insert, and write the row.
    Returns the row-info dict, or None when ``extend_only`` had nothing to
    extend. Raises sqlite3.Error on DB failure — caller handles logging.

    ``extend_only`` marks a publish the broadcaster suppressed as
    content-identical: extend the matching row past the coalesce window,
    but NEVER insert — a suppressed publish is by definition not a new
    play, so if it doesn't match the last row (stale-cache re-emit of an
    already-ended track) it must write nothing.
    """
    global _paused_track
    with _conn() as conn:
        if _pick_was_undone(conn, payload):
            return None
        last = conn.execute(
            "SELECT * FROM plays ORDER BY started_at DESC, id DESC LIMIT 1"
        ).fetchone()
        if (
            last is not None
            and _row_matches(last, payload)
            and (
                _within_coalesce_window(last, now, extend_only)
                or _resumes_paused_play(last, payload, now)
            )
        ):
            _paused_track = None
            return _coalesce_existing_row(conn, last, payload, now)
        if extend_only:
            return None
        _paused_track = None
        return _insert_new_row(conn, payload, title, now)


def _record_play_sync(payload: dict, extend_only: bool = False) -> dict | None:
    """Synchronous body of record_play; intended to run via asyncio.to_thread.

    Writes nothing when the payload has no title (idle / unmatched /
    pre-recognition) or when state is not actively playing; a paused
    track is remembered so its resume extends the same row.

    Returns a dict describing the row that was written
    (`{id, started_at, ended_at, artist, title, album, inserted}`) so the
    async wrapper can decide whether to fire a Last.fm scrobble. Returns
    None when no row was written (idle / not playing / DB error).
    """
    title = payload.get("title")
    if not title:
        return None
    if payload.get("state") != "PLAYING":
        if payload.get("state") == "PAUSED_PLAYBACK":
            global _paused_track
            _paused_track = _track_identity(payload)
        return None
    now = int(time.time())
    try:
        return _write_play_row(payload, title, now, extend_only)
    except sqlite3.Error as e:
        log.warning("record_play failed: %r", e)
        return None


async def record_play(payload: dict, extend_only: bool = False) -> None:
    """Async wrapper — runs the SQLite write in a thread so the asyncio
    event loop is never blocked by disk I/O. Serialized via _write_lock
    so concurrent callers can't race the SELECT-then-INSERT/UPDATE.

    ``extend_only`` (set when the broadcaster suppressed the publish as
    content-identical) extends the current row without inserting; see
    _write_play_row. On a successful write, fires a fire-and-forget
    Last.fm scrobble task (no-op when env vars are unset)."""
    # Local import: scrobble module imports from db for log/constants in the
    # future, and this keeps the import graph one-directional at module load.
    from .scrobble import _safe_scrobble

    async with _write_lock:
        row_info = await asyncio.to_thread(_record_play_sync, payload, extend_only)
    if row_info is not None:
        duration = payload.get("duration_seconds")
        # Fire-and-forget; never block the caller.
        try:
            asyncio.create_task(_safe_scrobble(row_info, duration))
        except RuntimeError as e:
            # No running loop (e.g. unit test invoked record_play directly
            # without a loop) — skip scrobble dispatch.
            log.debug("scrobble task dispatch skipped (no running loop): %r", e)
