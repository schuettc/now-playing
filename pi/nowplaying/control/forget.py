"""POST /api/forget: delete every fingerprint learned for one track."""
from __future__ import annotations

import asyncio

from aiohttp import web

from nowplaying.vinyl import fingerprint

from nowplaying.control._shared import log, read_body, refuse, whole_number, words


async def forget(request: web.Request) -> web.Response:
    """``{"release_id", "track_position"}``. Answers ``{"ok": true,
    "forgotten"}``, how many there were, or 400 ``bad-request``. The track is
    learned again the next time it is picked."""
    body = await read_body(request) or {}
    rid, position = whole_number(body, "release_id"), words(body, "track_position")
    if rid is None or position is None:
        return refuse(400, "bad-request")
    forgotten = await asyncio.to_thread(
        fingerprint.delete_refs_for_track, rid, position,
        request.app.get("fp_db_path") or fingerprint.DEFAULT_DB_PATH,
    )
    log.info("forget: release=%s pos=%s forgotten=%d", rid, position, forgotten)
    return web.json_response({"ok": True, "forgotten": forgotten})
