"""POST /api/identify — user identified what's playing from search."""
from __future__ import annotations

import asyncio
import time

from aiohttp import web

from nowplaying.discogs import catalog as discogs_catalog
from nowplaying.vinyl import promotion
from nowplaying.vinyl.runtime import to_now_playing_vinyl

from nowplaying.control._shared import (
    _audible_edge_unix_ts,
    _is_fresh_side_first_track_for_pin,
    _maybe_schedule_art_fetch,
    _now_iso,
    _save_correction,
    _set_pick,
    _tracklist_from_release,
    log,
)


def _find_track_on_release(rel: dict, pos: str) -> dict | None:
    """Return the track dict whose position matches ``pos`` (case-insensitive)."""
    target = pos.strip().upper()
    for t in (rel.get("tracks") or []):
        if (t.get("position") or "").strip().upper() == target:
            return t
    return None


def _build_identify_payload(
    rel: dict, rid: int, pos: str, matched: dict, method: str,
) -> dict:
    """Construct the to_now_playing_vinyl payload for an identify-style publish."""
    synthetic = {
        "ts": _now_iso(),
        "title": matched.get("title"),
        "artist": rel.get("artist"),
        "album": rel.get("title"),
        "year": rel.get("year"),
        "label": rel.get("label"),
        "catno": rel.get("catno"),
        "track_position": pos,
        "release_id": rid,
        "match_method": method,
        "match_confidence": "user",
        "tracklist": _tracklist_from_release(rel),
    }
    return to_now_playing_vinyl(synthetic)


def _apply_identify_payload_overrides(
    payload: dict, state, matched: dict,
) -> None:
    """Set state/source/duration/side fields onto an identify payload."""
    payload["state"] = "PLAYING"
    if state.sonos_source in ("vinyl", "airplay"):
        payload["source"] = state.sonos_source
    else:
        payload["source"] = "vinyl"
    matched_duration = matched.get("duration_seconds")
    if matched_duration is not None:
        payload["duration_seconds"] = matched_duration
    matched_side = matched.get("side")
    if matched_side:
        payload["side"] = matched_side


def _apply_identify_state(
    state, payload: dict, rid: int, pos: str, matched: dict, correction_id: int,
    bcast,
) -> None:
    """Show the user-identified track and make it the pick.

    When this is the first track of a fresh side, the audible edge bounds the
    track's true start, however long ago it was, so it is passed on as how
    far in the song is. The clips since the song began are learned from when
    a gap, the first sound of the side or that edge says when that was.
    """
    state.last_vinyl = payload
    state.pending_shazam_only.clear()
    # _audible_edge_unix_ts has no age cap, so a first track playing for
    # more than a minute before the user identifies it still counts.
    edge_ts = (
        _audible_edge_unix_ts(state)
        if _is_fresh_side_first_track_for_pin(state, rid, pos) else None
    )
    pick = _set_pick(
        state, bcast, correction_id, rid, pos, matched.get("duration_seconds"),
        reliable_position_s=(
            max(0.0, time.time() - edge_ts) if edge_ts is not None else None
        ),
    )
    began = state.song_began_at
    since = int(began.timestamp()) if began is not None else edge_ts
    if since is None:
        log.info(
            "identify-backfill: nothing says when the song began; skipping "
            "(release=%s pos=%s)", rid, pos,
        )
        return
    asyncio.create_task(
        promotion.schedule_backfill_promotions(
            release_id=rid,
            track_position=pos,
            audible_edge_unix_ts=since,
            pin_unix_ts=int(pick.picked_at.timestamp()),
            duration_s=matched.get("duration_seconds"),
            correction_id=correction_id,
        ),
    )


async def identify_clip(request: web.Request) -> web.Response:
    """User identified what's playing — publish PLAYING with the chosen
    release+track.

    Body: {release_id, track_position}

    Called by the kiosk's `/identify` search-and-pick flow ("Wrong album",
    "Manually set what's playing"). The clip-graduation pathway (audfprint
    promotion) was deleted in 2026-05-14's audfprint-zombie-cleanup, so
    this endpoint is now pure publish.
    """
    state = request.app.get("state")
    bcast = request.app.get("broadcaster")
    if state is None or bcast is None:
        return web.json_response({"ok": False, "error": "orchestrator not ready"}, status=503)
    try:
        body = await request.json()
        rid = int(body["release_id"])
        pos = str(body["track_position"])
    except (ValueError, KeyError, TypeError) as e:
        return web.json_response({"ok": False, "error": f"bad request: {e!r}"}, status=400)

    rel = discogs_catalog.get_release(rid)
    if rel is None:
        return web.json_response({"ok": False, "error": "release not in local catalog"}, status=404)
    matched = _find_track_on_release(rel, pos)
    if matched is None:
        return web.json_response(
            {"ok": False, "error": f"track {pos} not on release {rid}"}, status=404,
        )

    payload = _build_identify_payload(rel, rid, pos, matched, "user-identified")
    _apply_identify_payload_overrides(payload, state, matched)
    correction_id = await _save_correction(bcast, "pick", rid, pos)
    _apply_identify_state(state, payload, rid, pos, matched, correction_id, bcast)

    log.info(
        "identify: release=%s pos=%s title=%r duration=%s (pick set)",
        rid, pos, matched.get("title"), matched.get("duration_seconds"),
    )
    await bcast.publish(payload)
    _maybe_schedule_art_fetch(rid, payload)

    return web.json_response({
        "ok": True,
        "release_id": rid,
        "track_position": pos,
    })
