"""POST /api/plays/fix: a past song was really another one, or should not be
there."""
from __future__ import annotations

import asyncio
from pathlib import Path

from aiohttp import web

from nowplaying.discogs import catalog as discogs_catalog
from nowplaying.history import corrections
from nowplaying.vinyl import fingerprint

from nowplaying.control._shared import log, read_body, refuse, whole_number, words
from nowplaying.control.playing import _build_payload, _find_track_on_release

_MAX_ID = 2 ** 63 - 1  # the largest integer SQLite holds


def _is_id(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and 0 < value <= _MAX_ID


def _read_fix(body: dict | None) -> tuple[list[int], tuple[int, str] | None] | None:
    """``(play_ids, (release_id, track_position))``, with None for the track
    of a removal, or None when the body makes no sense."""
    if body is None:
        return None
    play_ids = body.get("play_ids")
    if not isinstance(play_ids, list) or not play_ids or not all(map(_is_id, play_ids)):
        return None
    if "remove" in body:
        names_a_track = "release_id" in body or "track_position" in body
        return (play_ids, None) if body["remove"] is True and not names_a_track else None
    rid, position = whole_number(body, "release_id"), words(body, "track_position")
    if not _is_id(rid) or position is None:
        return None
    return play_ids, (rid, position)


async def _identity_of(rid: int, position: str) -> dict | web.Response:
    """The names a pick of that track shows, so the play counts with the ones
    the Pi heard itself. Else a refusal."""
    rel = await asyncio.to_thread(discogs_catalog.get_release, rid)
    if rel is None:
        return refuse(404, "unknown-record")
    track = _find_track_on_release(rel, position)
    if track is None:
        return refuse(404, "unknown-track")
    shown = _build_payload(rel, rid, track, "user-identified")
    return {f: shown[f] for f in corrections.IDENTITY_FIELDS}


async def fix_plays(request: web.Request) -> web.Response:
    """``{"play_ids", "release_id", "track_position"}`` or ``{"play_ids",
    "remove": true}``. Answers ``{"ok": true, "correction_id"}``, or a refusal
    that changes nothing: 400 ``bad-request``, 404 ``unknown-play``,
    ``unknown-record`` or ``unknown-track``, 409 ``not-a-record`` when any of
    the plays isn't from a record.

    What was learned from the picks the plays were saved under is forgotten."""
    named = _read_fix(await read_body(request))
    if named is None:
        return refuse(400, "bad-request")
    play_ids, track = named
    saved = await asyncio.to_thread(corrections.saved_plays, play_ids)
    if len(saved) != len(set(play_ids)):
        return refuse(404, "unknown-play")
    if any(play["source"] != "vinyl" for play in saved):
        return refuse(409, "not-a-record")
    identity = None
    if track is not None:
        identity = await _identity_of(*track)
        if isinstance(identity, web.Response):
            return identity

    correction_id = await asyncio.to_thread(corrections.fix_plays, play_ids, identity)
    picks = {play["correction_id"] for play in saved} - {None}
    forgotten = await _forget(
        picks, request.app.get("fp_db_path") or fingerprint.DEFAULT_DB_PATH,
    )
    log.info(
        "fix: correction=%s plays=%s to=%s fingerprints=%d",
        correction_id, play_ids, track or "removed", forgotten,
    )
    return web.json_response({"ok": True, "correction_id": correction_id})


async def _forget(picks: set[int], fp_db_path: Path) -> int:
    return sum([
        await asyncio.to_thread(fingerprint.forget_correction, pick, fp_db_path)
        for pick in sorted(picks)
    ])
