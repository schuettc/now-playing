"""How long a pick holds: what the user said is playing stays until its song
ends. Pure rules: times come in as arguments; nothing here reads a clock,
publishes or logs.

A pick ends when its song's length is up (``time_is_up``), or when matches
say so (``on_match``): the next track of the side twice in a row, or after a
reported quiet any other track twice in a row. The orchestrator ends it on a
gap between songs, when the record stops, when another source plays for more
than ``AWAY_LIMIT_S``, and when the user says something else.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from nowplaying.discogs.catalog import _normalize

RUN_TO_END = 2  # matches in a row
AWAY_LIMIT_S = 120.0


@dataclass
class Pick:
    correction_id: int
    release_id: int
    track_position: str | None  # None: the record is known, the track isn't
    picked_at: datetime
    started_at: datetime  # when this song started
    duration_s: float | None
    # With only the record picked: the track that stayed on screen, until
    # another one plays.
    picked_on: str | None = None
    quiet_since: bool = False  # a reported quiet came after the pick
    # The track heard last that isn't the picked one, and how many matches
    # in a row named it. A track with no position goes by its title.
    run_track: tuple[int | None, str | None] | None = None
    run: int = 0


def names_play(pick: Pick, position: str | None) -> bool:
    """True when a play of ``position`` is what the pick says it is, and is
    to be taken back with it. A picked record names only the song it was
    picked on; what the Pi hears after that is its own recognition. Called
    for each play in turn: another track is the end of that song."""
    if pick.track_position is not None:
        return True
    if position != pick.picked_on:
        pick.picked_on = None
    return pick.picked_on is not None


def _key(position: str | None) -> str:
    return (position or "").strip().upper()


def _position(track: dict) -> str | None:
    return track.get("position") or track.get("track_position")


def on_record(
    pick: Pick, tracks: list[dict], release_id: int | None,
    position: str | None, title: str | None,
) -> tuple[int | None, str | None]:
    """The release and position a match counts as. Shazam often names another
    pressing, so a match elsewhere whose title is on the picked record is
    that track of the picked record. When the record has the title more than
    once, it is the picked one if that is among them."""
    if release_id == pick.release_id and position:
        return release_id, position
    wanted = _normalize(title or "")
    found = [
        _position(t) for t in tracks
        if wanted and _normalize(t.get("title") or "") == wanted
    ]
    if not found:
        return release_id, position
    picked = _key(pick.track_position)
    return pick.release_id, next((p for p in found if _key(p) == picked), found[0])


def next_position(tracks: list[dict], position: str) -> str | None:
    """The track after ``position``: on the same side, or in the list when
    the record's tracks have no side. None after the last."""
    here = next((t for t in tracks if _key(_position(t)) == _key(position)), None)
    if here is None:
        return None
    side = here.get("side")
    run = [t for t in tracks if t.get("side") == side] if side else tracks
    after = run.index(here) + 1
    return _position(run[after]) if after < len(run) else None


def _runs_next(pick: Pick, tracks: list[dict]) -> bool:
    """True when the run so far is of the track after the picked one."""
    if pick.track_position is None or pick.run_track is None:
        return False
    following = next_position(tracks, pick.track_position)
    return following is not None and pick.run_track == (
        pick.release_id, _key(following),
    )


def on_match(
    pick: Pick, tracks: list[dict], release_id: int | None,
    position: str | None, title: str | None, heard_at: datetime,
) -> bool:
    """Count a match against the pick. True when the pick ends. ``heard_at``
    is when its clip began: sound from before the pick says nothing."""
    if heard_at <= pick.picked_at:
        return False
    release_id, position = on_record(pick, tracks, release_id, position, title)
    if release_id == pick.release_id:
        if pick.track_position is None or _key(position) == _key(pick.track_position):
            pick.run_track, pick.run = None, 0
            return False
        if not position:
            return False  # the right record, and no word on which track
    track = (release_id, _key(position) or _normalize(title or ""))
    pick.run = pick.run + 1 if track == pick.run_track else 1
    pick.run_track = track
    return pick.run >= RUN_TO_END and (pick.quiet_since or _runs_next(pick, tracks))


def on_quiet(pick: Pick, tracks: list[dict]) -> None:
    """A quiet long enough to be reported has come. Matches from before it
    don't count toward the two that end a pick after one."""
    pick.quiet_since = True
    if not _runs_next(pick, tracks):
        pick.run_track, pick.run = None, 0


def end_reason(pick: Pick, tracks: list[dict]) -> str:
    """Why ``on_match`` just ended the pick, for the log."""
    return "next-track" if _runs_next(pick, tracks) else "after-quiet"


def time_is_up(pick: Pick, now: datetime) -> bool:
    """True from the end of the song's length on; never without a length."""
    if pick.duration_s is None:
        return False
    return (now - pick.started_at).total_seconds() >= pick.duration_s
