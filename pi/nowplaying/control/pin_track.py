"""POST /api/pin-track — pin a track on the currently-locked album (fast path)."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta

from aiohttp import web

from nowplaying.discogs import catalog as discogs_catalog
from nowplaying.vinyl import promotion

from nowplaying.orchestrator.pick import Pick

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


def _schedule_pin_backfill(
    state, release_id: int, track_position: str, duration_s: float | None,
    prior_track_position: str | None = None,
    prior_pick: Pick | None = None,
    ran_out_at: datetime | None = None,
) -> None:
    """Fire retroactive coverage promotion for clips that pre-date this pick.

    Three boundary sources, tried in order:

    0. ``state.song_began_at``: a gap or the first sound of the side says
       when this song began.
    1. Fresh-side-first-track: audible-edge is a reliable bound because
       a vinyl side begins with silence and we've seen exactly one
       audible edge since. Works only for the first track of a side.
    2. Predicted-transition: when the pin transitions to a track that
       differs from `prior_track_position` AND we have a recent
       Shazam-confirmed match (`state.last_shazam_match_unix_ts`), use
       that timestamp as the lower bound. Handles the mid-side case
       where predicted-advance fired after 2 Shazam misses and the
       user then pinned the predicted track.

    Both paths flow through `promotion.schedule_backfill_promotions`,
    which applies the cross-cohort guard per clip — so a stale boundary
    or wrong pin can't poison the cohort.
    """
    pin_ts = int(state.pick.picked_at.timestamp())
    began = state.song_began_at
    edge_ts = int(began.timestamp()) if began is not None else None
    if edge_ts is None and _is_fresh_side_first_track_for_pin(state, release_id, track_position):
        edge_ts = _audible_edge_unix_ts(state)
    if edge_ts is None:
        edge_ts = _predicted_transition_boundary(
            state, track_position, prior_track_position, prior_pick,
            ran_out_at,
        )
    if edge_ts is None:
        log.info(
            "pin-backfill: no usable boundary; skipping (release=%s pos=%s)",
            release_id, track_position,
        )
        return
    # The clips from an earlier pick up to its song's end are that song's.
    if began is None and prior_pick is not None and prior_pick.duration_s is not None:
        prior_end = prior_pick.started_at + timedelta(seconds=prior_pick.duration_s)
        edge_ts = max(edge_ts, int(prior_end.timestamp()))
    asyncio.create_task(
        promotion.schedule_backfill_promotions(
            release_id=release_id,
            track_position=track_position,
            audible_edge_unix_ts=edge_ts,
            pin_unix_ts=pin_ts,
            duration_s=duration_s,
            correction_id=state.pick.correction_id,
        ),
    )


def _predicted_transition_boundary(
    state, track_position: str, prior_track_position: str | None,
    prior_pick: Pick | None, ran_out_at: datetime | None,
) -> int | None:
    """The unix time from which clips can be the picked track's, when it is
    another track than the one confirmed before it; else None.

    It is the latest of what is known to have come before this song: the
    last Shazam confirmation, the pick before this one, and the listed end
    of the track before when the timeline ran it out (``ran_out_at``)."""
    if prior_track_position is None or prior_track_position == track_position:
        return None
    candidates = [state.last_shazam_match_unix_ts]
    if prior_pick is not None:
        candidates.append(int(prior_pick.picked_at.timestamp()))
    if ran_out_at is not None:
        candidates.append(int(ran_out_at.timestamp()))
    return max((int(t) for t in candidates if t is not None), default=None)


def _bad_pin_request(reason: str, error: str) -> web.Response:
    """4xx response with machine-readable `reason` code + human message."""
    return web.json_response(
        {"ok": False, "reason": reason, "error": error}, status=400,
    )


def _find_pin_track(tracklist: list[dict], target: str) -> dict | None:
    """Find the track matching `target` position in `tracklist`,
    case/whitespace insensitive. Returns the track dict or None."""
    norm = target.strip().upper()
    for t in tracklist or []:
        if (t.get("position") or "").strip().upper() == norm:
            return t
    return None


def _resolve_pin_tracklist(state, rid: int, pos: str) -> list[dict] | None:
    """Resolve the tracklist for a locked-album pin.

    Prefers ``state.last_vinyl["tracklist"]`` when it contains the requested
    position (fast path, no DB round-trip). Falls back to
    ``discogs_catalog.get_release(rid)`` when the inline tracklist is absent
    OR when it is non-empty but doesn't contain ``pos`` — the latter covers
    the predicted-advance + blind-discovery case where the inline list holds
    only the currently-active track, not the full release.

    Returns None when both sources are empty/unavailable.
    """
    locked = state.last_vinyl
    inline = (locked or {}).get("tracklist") or []
    if inline and _find_pin_track(inline, pos):
        return inline
    rel = discogs_catalog.get_release(rid)
    if rel is None:
        return inline or None
    return _tracklist_from_release(rel)


def _parse_pin_request_body(body: dict) -> tuple[int, str]:
    """Extract (release_id, track_position) from a pin-track request body.
    Raises ValueError/KeyError/TypeError on missing or malformed fields;
    the caller maps to a 400 `bad-request` response."""
    return int(body["release_id"]), str(body["track_position"])


def _validate_pin_lock(state, rid: int) -> web.Response | None:
    """Validate that `rid` matches the currently-locked album. Returns a
    4xx response on missing/mismatched lock, None when proceeding."""
    locked = state.last_vinyl
    if locked is None or locked.get("release_id") is None:
        return _bad_pin_request("no-album-locked", "no album currently locked")
    locked_rid = locked.get("release_id")
    if int(locked_rid) != rid:
        return _bad_pin_request(
            "release-id-mismatch",
            f"locked album is {locked_rid}, requested {rid}",
        )
    return None


def _resolve_pin_match(
    state, rid: int, pos: str,
) -> tuple[dict | None, web.Response | None]:
    """Resolve the matched track for a pin request. Returns (matched, None)
    on success, or (None, 4xx response) when tracklist or position can't
    be resolved."""
    tracklist = _resolve_pin_tracklist(state, rid, pos)
    if tracklist is None:
        return None, _bad_pin_request(
            "position-not-in-tracklist", "no tracklist available for release",
        )
    matched = _find_pin_track(tracklist, pos)
    if matched is None:
        return None, _bad_pin_request(
            "position-not-in-tracklist",
            f"track {pos} not found on locked release",
        )
    return matched, None


def _apply_pin_to_locked(
    locked: dict, matched: dict, pos: str, now_iso: str,
) -> tuple[str, str | None, int | None]:
    """Overlay a user-pinned track onto the locked-album payload in place.
    Returns (canonical_pos, title, duration_seconds). Identity fields
    (release_id, artist, album, tracklist) untouched; track-level fields
    overlaid; match metadata bumped."""
    canonical_pos = (matched.get("position") or pos).strip().upper()
    title = matched.get("title")
    duration = matched.get("duration_seconds")
    side = matched.get("side")
    locked["track_position"] = canonical_pos
    locked["title"] = title
    if side is not None:
        locked["side"] = side
    if duration is not None:
        locked["duration_seconds"] = duration
    else:
        locked.pop("duration_seconds", None)
    locked["match_method"] = "user-identified"
    locked["match_confidence"] = "user"
    locked["ts"] = now_iso
    return canonical_pos, title, duration


async def pin_track(request: web.Request) -> web.Response:
    """POST /api/pin-track — pin a track on the currently-locked album.

    Body: `{release_id: int, track_position: str}`. The `release_id`
    MUST match `state.last_vinyl.release_id` (defends against
    album-lock-flipped-mid-tap races). Position is case/whitespace
    tolerant.

    Returns 200 with the canonical picked track
    (release_id, track_position, title, duration_seconds). Returns 400 with machine-readable `reason`
    on bad input (no-album-locked, release-id-mismatch,
    position-not-in-tracklist, bad-request).

    Side effects: saves a correction, sets `state.pick`, shows the
    tapped track in `state.last_vinyl` and publishes it.

    See `docs/features/tracklist-click-to-identify/`.
    """
    state = request.app.get("state")
    bcast = request.app.get("broadcaster")
    if state is None or bcast is None:
        return web.json_response(
            {"ok": False, "error": "orchestrator not ready"}, status=503,
        )
    try:
        body = await request.json()
        rid, pos = _parse_pin_request_body(body)
    except (ValueError, KeyError, TypeError) as e:
        return _bad_pin_request("bad-request", f"bad request: {e!r}")

    lock_err = _validate_pin_lock(state, rid)
    if lock_err is not None:
        return lock_err

    matched, match_err = _resolve_pin_match(state, rid, pos)
    if match_err is not None:
        return match_err

    locked = dict(state.last_vinyl)
    prior_pos = locked.get("track_position")
    canonical_pos, title, duration = _apply_pin_to_locked(
        locked, matched, pos, _now_iso(),
    )
    correction_id = await _save_correction(bcast, "pick", rid, canonical_pos)
    prior_pick, tl = state.pick, state.side_timeline
    ran_out_at = tl.started_at if tl is not None and tl.by_run_out else None
    state.last_vinyl = locked
    _set_pick(state, bcast, correction_id, rid, canonical_pos, duration)
    _schedule_pin_backfill(
        state, rid, canonical_pos, duration,
        prior_track_position=prior_pos, prior_pick=prior_pick,
        ran_out_at=ran_out_at,
    )
    log.info("pin-track: release=%s pos=%s title=%r", rid, canonical_pos, title)
    await bcast.publish(locked)
    _maybe_schedule_art_fetch(rid, locked)

    return web.json_response({
        "ok": True,
        "release_id": rid,
        "track_position": canonical_pos,
        "title": title,
        "duration_seconds": duration,
    })
