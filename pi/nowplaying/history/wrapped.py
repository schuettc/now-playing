"""The year's vinyl recap behind /wrapped: minutes, top records, clock."""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import date, datetime, timedelta

from .queries import _is_corrupted_shazam_row, _merge_null_release_groups, _safe_query

SESSION_JOIN_S = 180  # next row starting within this of the session's end joins it
SIDE_MINUTES = 22
TOP_N = 5

_YEAR_ROWS_SQL = """
    SELECT release_id, album, artist, title, match_method, started_at, ended_at
    FROM plays_fixed
    WHERE removed = 0 AND source = 'vinyl' AND started_at >= ? AND started_at < ?
    ORDER BY started_at ASC, id ASC
"""


def _minutes(seconds: float) -> int:
    return round(seconds / 60)


def _sessions(rows) -> tuple[list[dict], list[int]]:
    """Join start-ordered rows into listening sessions and credit each row
    the time until the next row in its session starts (the last row: until
    the session ends)."""
    sessions: list[dict] = []
    for i, r in enumerate(rows):
        start, end = int(r["started_at"]), int(r["ended_at"])
        if sessions and start - sessions[-1]["end"] <= SESSION_JOIN_S:
            sessions[-1]["end"] = max(sessions[-1]["end"], end)
            sessions[-1]["rows"].append(i)
        else:
            sessions.append({"start": start, "end": end, "rows": [i]})
    credit = [0] * len(rows)
    for s in sessions:
        idx = s["rows"]
        for a, b in zip(idx, idx[1:] + [None]):
            until = s["end"] if b is None else int(rows[b]["started_at"])
            credit[a] = max(0, until - int(rows[a]["started_at"]))
    return sessions, credit


def _album_keys(rows) -> list[tuple | None]:
    """Each row's album key (release_id, or (artist, album) when it has
    none), after folding untagged rows into their Discogs release."""
    groups: dict[tuple, list] = {}
    for i, r in enumerate(rows):
        if r["album"]:
            key = (r["release_id"], r["album"], r["artist"])
            groups.setdefault(key, []).append((int(r["started_at"]), i))
    keys: list[tuple | None] = [None] * len(rows)
    for (rid, album, artist), items in _merge_null_release_groups(groups).items():
        for _, i in items:
            keys[i] = (rid, album, artist)
    return keys


def _streak(days: list[date]) -> int:
    best = run = 0
    prev: date | None = None
    for d in days:
        run = run + 1 if prev is not None and d - prev == timedelta(days=1) else 1
        best = max(best, run)
        prev = d
    return best


def _top_albums(rows, keys, credit, session_of) -> tuple[list[dict], int]:
    seconds: Counter = Counter()
    sessions: dict = defaultdict(set)
    label: dict = {}
    for i, key in enumerate(keys):
        if key is None:
            continue
        rid, album, artist = key
        ident = rid if rid is not None else (artist, album)
        seconds[ident] += credit[i]
        sessions[ident].add(session_of[i])
        label.setdefault(ident, key)
    top = [
        {
            "release_id": label[ident][0],
            "album": label[ident][1],
            "artist": label[ident][2],
            "minutes": _minutes(secs),
            "sessions": len(sessions[ident]),
        }
        for ident, secs in seconds.most_common(TOP_N)
    ]
    return top, len(seconds)


def _longest(rows, sessions, credit, keys) -> dict | None:
    if not sessions:
        return None
    s = max(sessions, key=lambda s: s["end"] - s["start"])
    by_artist: Counter = Counter()
    albums: list[str] = []
    for i in s["rows"]:
        if rows[i]["artist"]:
            by_artist[rows[i]["artist"]] += credit[i]
        if keys[i] is not None and keys[i][1] not in albums:
            albums.append(keys[i][1])
    return {
        "minutes": _minutes(s["end"] - s["start"]),
        "started_at": s["start"],
        "artist": by_artist.most_common(1)[0][0] if by_artist else None,
        "albums": albums,
    }


def wrapped_summary(year: int, *, today: date | None = None) -> dict:
    """Vinyl plays whose start falls in `year`, Pi local time, as the
    /wrapped page's numbers."""
    today = today or date.today()
    lo = int(datetime(year, 1, 1).timestamp())
    hi = int(datetime(year + 1, 1, 1).timestamp())
    rows = _safe_query(_YEAR_ROWS_SQL, (lo, hi), label="wrapped_summary()", default=[])
    rows = [r for r in rows if not _is_corrupted_shazam_row(r)]

    sessions, credit = _sessions(rows)
    session_of = [0] * len(rows)
    hours, weekdays = [0.0] * 24, [0.0] * 7
    for n, s in enumerate(sessions):
        for i in s["rows"]:
            session_of[i] = n
        when = datetime.fromtimestamp(s["start"])
        hours[when.hour] += s["end"] - s["start"]
        weekdays[when.weekday()] += s["end"] - s["start"]
    days = sorted({datetime.fromtimestamp(s["start"]).date() for s in sessions})
    total = _minutes(sum(s["end"] - s["start"] for s in sessions))

    keys = _album_keys(rows)
    top_albums, albums_count = _top_albums(rows, keys, credit, session_of)

    artist_secs: Counter = Counter()
    track_plays: Counter = Counter()
    for i, r in enumerate(rows):
        if r["artist"]:
            artist_secs[r["artist"]] += credit[i]
        if r["title"]:
            track_plays[(r["artist"], r["title"])] += 1
    top_track = None
    if track_plays:
        (artist, title), plays = track_plays.most_common(1)[0]
        top_track = {"artist": artist, "title": title, "plays": plays}

    last = today if today.year == year else date(year, 12, 31)
    return {
        "year": year,
        "first_day": date(year, 1, 1).isoformat(),
        "last_day": last.isoformat(),
        "minutes": total,
        "sides": round(total / SIDE_MINUTES),
        "days": len(days),
        "sessions": len(sessions),
        "albums_count": albums_count,
        "artists_count": len(artist_secs),
        "tracks_count": len(track_plays),
        "top_albums": top_albums,
        "top_artists": [
            {"artist": a, "minutes": _minutes(secs)} for a, secs in artist_secs.most_common(TOP_N)
        ],
        "top_track": top_track,
        "hours": [_minutes(x) for x in hours],
        "weekdays": [_minutes(x) for x in weekdays],
        "longest_session": _longest(rows, sessions, credit, keys),
        "streak_days": _streak(days),
    }
