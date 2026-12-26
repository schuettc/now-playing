"""POST /api/undo: take a correction back, with what was learned from it."""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from pathlib import Path

from aiohttp import web

from nowplaying import history
from nowplaying.history import corrections
from nowplaying.orchestrator.state import Before
from nowplaying.vinyl import fingerprint

from nowplaying.control._shared import (
    _now_iso,
    log,
    not_ready,
    read_body,
    refuse,
    whole_number,
)


def _newest(state) -> int | None:
    """The latest correction of the song that is playing, or of the one set
    aside while another source plays."""
    stack = state.undo_stack or (state.aside.undo_stack if state.aside else [])
    return stack[-1].correction_id if stack else None


def _put_back(state, correction: dict) -> Before | None:
    """Take the correction out of whatever holds it now. Returns what the
    screen goes back to, or None when the screen is to be left alone."""
    state.times_corrected += 1
    correction_id = correction["id"]
    if correction["kind"] == "refuse":
        state.forget_screen(correction_id)
        state.dismissed_guesses.pop(
            (correction["release_id"], correction["track_position"]), None,
        )
        return None
    now = datetime.now(timezone.utc)
    if state.aside is not None:
        state.aside.take_back(correction_id, now)
        if state.aside.pick is None:
            state.aside = None
    return state.take_back(correction_id, now)


def _still_shows(state, before: Before) -> bool:
    """False when the turntable has stopped being the source, or something
    was recognized, since ``before`` was put back."""
    return state.sonos_source == "vinyl" and state.shown_track() == before.shown_track()


def _payload_of(state, before: Before) -> dict:
    """What was on screen, also a record whose track wasn't known, or the
    identifying screen when nothing was."""
    payload = {**(before.shown or {}), "ts": _now_iso()}
    named = payload.get("title") or payload.get("release_id")
    if not named or payload.get("source") != "vinyl":
        return {
            "ts": payload["ts"], "state": "PLAYING", "source": "vinyl",
            "title": None, "match_method": "unmatched",
        }
    if state.pick is None:
        payload.pop("pick", None)
    return payload


async def undo(request: web.Request) -> web.Response:
    """``{}`` takes back the latest correction of the song that is playing,
    ``{"correction_id"}`` that one. Answers ``{"ok": true, "correction_id"}``
    or a refusal: 400 ``bad-request``, 404 ``unknown-correction``, 409
    ``already-undone`` or ``nothing-to-undo``.

    The screen goes back only while the song still plays. The plays and the
    fingerprints saved under a pick are taken back at any time, and nothing
    on its way to being saved gets in afterwards."""
    state, bcast = request.app.get("state"), request.app.get("broadcaster")
    if state is None or bcast is None:
        return not_ready()
    body = await read_body(request)
    if body is None:
        return refuse(400, "bad-request")
    correction_id = whole_number(body, "correction_id")
    if correction_id is None and "correction_id" in body:
        return refuse(400, "bad-request")
    fp_db_path = request.app.get("fp_db_path") or fingerprint.DEFAULT_DB_PATH
    async with state.correcting:
        return await _undo(state, bcast, correction_id, fp_db_path)


async def _undo(
    state, bcast, correction_id: int | None, fp_db_path: Path,
) -> web.Response:
    if correction_id is None:
        correction_id = _newest(state)
        if correction_id is None:
            return refuse(409, "nothing-to-undo")
    correction = await asyncio.to_thread(corrections.get, correction_id)
    if correction is None:
        return refuse(404, "unknown-correction")
    if not await asyncio.to_thread(corrections.mark_undone, correction_id):
        return refuse(409, "already-undone")

    before = _put_back(state, correction)
    forgotten = await asyncio.to_thread(
        fingerprint.forget_correction, correction_id, fp_db_path,
    )
    # A play being written under the pick is in before its plays are restored.
    async with history._write_lock:
        restored = await asyncio.to_thread(corrections.restore_plays, correction_id)
    log.info(
        "undo: correction=%s kind=%s fingerprints=%d plays=%d screen=%s",
        correction_id, correction["kind"], forgotten, restored,
        "back" if before is not None else "left",
    )
    if before is not None and _still_shows(state, before):
        await bcast.publish(_payload_of(state, before))
    else:
        await bcast.refresh()
    return web.json_response({"ok": True, "correction_id": correction_id})
