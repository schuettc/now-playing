"""What the live connection and ``GET /api/now-playing`` say: the published
payload, with how sure the Pi is, what can be undone and whether the screen
may be out of date. ``feed.schema.json`` describes the whole of it.

These depend on the clock and on what has happened since the publish, so
they are worked out each time something is sent, never stored.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING

from nowplaying.orchestrator.guess import _guess_is_dismissed

if TYPE_CHECKING:
    from nowplaying.orchestrator.state import State

CERTAINTY = {
    "user-identified": "picked",
    "shazam": "heard",
    "fingerprint": "heard",
    "sonos-didl": "heard",
    "sonos-polled": "heard",
    "predicted": "guessed",
}
UNHEARD_LIMIT_S = 120
# How long after a song's listed end the next one may take to be recognized
# before the screen is said to be out of date.
AFTER_END_S = 30
GUESS_LIMIT_S = 60


def _time(value: str | None) -> datetime | None:
    try:
        return datetime.fromisoformat(value) if value else None
    except ValueError:
        return None


def _last_recognized(payload: dict, state: "State") -> datetime | None:
    """When a match was last accepted for the record on screen."""
    if payload.get("source") != "vinyl" or state.last_recognized is None:
        return None
    record, at = state.last_recognized
    return at if record == (payload.get("release_id") or payload.get("release_mbid")) else None


def _out_of_date(payload: dict, state: "State", now: datetime) -> bool:
    """A record plays and nothing says any more that this is its song: its
    listed end is ``AFTER_END_S`` past, or without a length it is two minutes
    since the last match, the pick and the song's start."""
    if (
        payload.get("source") != "vinyl" or payload.get("state") != "PLAYING"
        or not payload.get("title") or state.quiet_began_at is not None
    ):
        return False
    started = _time(payload.get("track_started_at"))
    signs = [
        t for t in (
            _last_recognized(payload, state), started,
            state.pick.picked_at if state.pick else None,
        ) if t is not None
    ]
    if not signs:
        return False
    length = payload.get("duration_seconds")
    if length and started:
        end = started + timedelta(seconds=length)
        if now < end + timedelta(seconds=AFTER_END_S):
            return False
        if max(signs) <= end:
            return True
        # Still heard past its listed end: the length is wrong, not the song.
    return (now - max(signs)).total_seconds() >= UNHEARD_LIMIT_S


def _standing_guess(payload: dict, state: "State", now: datetime) -> dict | None:
    """The guess, unless it was refused or its time has run out."""
    guess = payload.get("guess")
    if not guess:
        return None
    rid = payload.get("release_id") or (state.last_vinyl or {}).get("release_id")
    if state.dismissed_guesses and rid is not None and _guess_is_dismissed(
        state.dismissed_guesses, int(rid), guess["position"],
        asyncio.get_running_loop().time(),
    ):
        return None
    sent = _time(payload.get("ts"))
    limit = guess.get("expires_in_s")
    if limit is None:
        # Sent again every heartbeat; its minute runs from the first time.
        limit = GUESS_LIMIT_S
        key = (payload.get("release_id"), guess["position"])
        if state.guess_made is not None and state.guess_made[0] == key:
            sent = state.guess_made[1]
    if sent is not None and (now - sent).total_seconds() >= limit:
        return None
    return guess


def feed_view(payload: dict, state: "State", now: datetime) -> dict:
    recognized = _last_recognized(payload, state)
    return {
        **payload,
        "certainty": CERTAINTY.get(payload.get("match_method")),
        "pick": None if state.pick is None or payload.get("source") != "vinyl" else {
            "id": state.pick.correction_id,
            "track_position": state.pick.track_position,
        },
        "last_recognized_at": None if recognized is None else (
            recognized.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        ),
        "out_of_date": _out_of_date(payload, state, now),
        "guess": _standing_guess(payload, state, now),
    }
