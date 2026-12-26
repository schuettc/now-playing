"""POST /api/playing: what is playing, in the user's own words.

``{"release_id", "track_position"}``           this track
``{"release_id"}``                             this record; find the track
``{"not": {"release_id", "track_position"}}``  not that track
"""
from __future__ import annotations

import asyncio
import time
from datetime import datetime, timedelta

from aiohttp import web

from nowplaying.discogs import catalog as discogs_catalog
from nowplaying.discogs.catalog import _normalize
from nowplaying.history import corrections
from nowplaying.orchestrator._publish_enrichment import (
    PublishEnrichmentMixin,
    _apply_clean_display_title,
)
from nowplaying.orchestrator.pick import Pick
from nowplaying.vinyl import promotion
from nowplaying.vinyl.runtime import to_now_playing_vinyl

from nowplaying.control._shared import (
    _audible_edge_unix_ts,
    _is_fresh_side_first_track_for_pin,
    _maybe_schedule_art_fetch,
    _now_iso,
    _save_correction,
    _set_pick,
    _shown_from_record,
    _tracklist_from_release,
    log,
    not_ready,
    read_body,
    refuse,
    whole_number,
    words,
)


def _find_track_on_release(rel: dict, pos: str) -> dict | None:
    """The release's track at ``pos``, whatever its case and spacing."""
    target = pos.strip().upper()
    return next(
        (
            t for t in rel.get("tracks") or []
            if (t.get("position") or "").strip().upper() == target
        ),
        None,
    )


def _find_title_on_release(rel: dict, title: str | None) -> dict | None:
    wanted = _normalize(title or "")
    return next(
        (
            t for t in rel.get("tracks") or []
            if wanted and _normalize(t.get("title") or "") == wanted
        ),
        None,
    )


def _build_payload(rel: dict, rid: int, track: dict | None, method: str) -> dict:
    """What the screen shows for ``track`` of the release, or for the
    release with no track known yet."""
    track = track or {}
    payload = to_now_playing_vinyl({
        "ts": _now_iso(),
        "title": track.get("title"),
        "artist": rel.get("artist"),
        "album": rel.get("disambiguated_album") or rel.get("title"),
        "year": rel.get("year"),
        "label": rel.get("label"),
        "catno": rel.get("catno"),
        "track_position": track.get("position"),
        "release_id": rid,
        "match_method": method,
        "match_confidence": "user",
        "tracklist": _tracklist_from_release(rel),
    })
    if track.get("side"):
        payload["side"] = track["side"]
    _apply_clean_display_title(payload)
    PublishEnrichmentMixin._attach_learned_fingerprint_count(payload)
    return payload


def _learn_from_clips_before(
    state, duration_s: float | None, *,
    prior_position: str | None = None,
    prior_pick: Pick | None = None,
    ran_out_at: datetime | None = None,
) -> None:
    """Learn the picked track from the clips recorded before the pick, from
    when this song began: ``state.song_began_at``; the needle drop, for the
    first track of a fresh side; else the latest thing known to have come
    before it (see ``_after_the_track_before``). With none, learn nothing:
    those clips may be another track's.
    """
    pick = state.pick
    rid, position = pick.release_id, pick.track_position
    began = state.song_began_at
    since = int(began.timestamp()) if began is not None else None
    if since is None and _is_fresh_side_first_track_for_pin(state, rid, position):
        since = _audible_edge_unix_ts(state)
    if since is None:
        since = _after_the_track_before(
            state, position, prior_position, prior_pick, ran_out_at,
        )
        if since is None:
            log.info(
                "pick: nothing says when the song began; the clips before are "
                "left (release=%s pos=%s)", rid, position,
            )
            return
    asyncio.create_task(
        promotion.schedule_backfill_promotions(
            release_id=rid,
            track_position=position,
            audible_edge_unix_ts=since,
            pin_unix_ts=int(pick.picked_at.timestamp()),
            duration_s=duration_s,
            correction_id=pick.correction_id,
        ),
    )


def _after_the_track_before(
    state, position: str, prior_position: str | None,
    prior_pick: Pick | None, ran_out_at: datetime | None,
) -> int | None:
    """The unix time from which clips can be the picked track's, when it is
    another track than the one confirmed before it on this record; else None.

    It is the latest of the last Shazam confirmation, the pick before this
    one with its song's end, and ``ran_out_at``, the listed end of the track
    before when the timeline ran it out."""
    if prior_position is None or prior_position == position:
        return None
    candidates = [state.last_shazam_match_unix_ts]
    if prior_pick is not None:
        candidates.append(prior_pick.picked_at.timestamp())
    if ran_out_at is not None:
        candidates.append(ran_out_at.timestamp())
    known = [int(t) for t in candidates if t is not None]
    if not known:
        return None
    if prior_pick is not None and prior_pick.duration_s is not None:
        end = prior_pick.started_at + timedelta(seconds=prior_pick.duration_s)
        known.append(int(end.timestamp()))
    return max(known)


async def _save_if_still_a_record(state, bcast, kind: str, rid: int, pos: str | None):
    """Save the correction and keep the way back from it, both with what is
    there now. Returns its id, or a refusal when another source has taken
    over while it was being saved."""
    before = state.what_was_there(bcast.last)
    correction_id = await _save_correction(kind, rid, pos, before.shown)
    if state.sonos_source == "vinyl":
        state.remember(correction_id, before)
        return correction_id
    await asyncio.to_thread(corrections.mark_undone, correction_id)
    return refuse(409, "not-a-record")


async def _pick_track(state, bcast, rel: dict, rid: int, track: dict) -> int | web.Response:
    position = track["position"]
    saved = await _save_if_still_a_record(state, bcast, "pick", rid, position)
    if isinstance(saved, web.Response):
        return saved
    before, prior_pick, tl = state.last_vinyl or {}, state.pick, state.side_timeline
    state.last_vinyl = _build_payload(rel, rid, track, "user-identified")
    state.pending_shazam_only.clear()
    # The audible edge bounds the start of a fresh side's first track,
    # however long ago it was.
    edge = (
        _audible_edge_unix_ts(state)
        if _is_fresh_side_first_track_for_pin(state, rid, position) else None
    )
    now_unix = time.time()
    _set_pick(
        state, bcast, saved, rid, position, track.get("duration_seconds"),
        reliable_position_s=None if edge is None else max(0.0, now_unix - edge),
    )
    same_record = before.get("release_id") == rid
    _learn_from_clips_before(
        state, track.get("duration_seconds"),
        prior_position=before.get("track_position") if same_record else None,
        prior_pick=prior_pick,
        ran_out_at=tl.started_at if tl is not None and tl.by_run_out else None,
    )
    return saved


async def _pick_record(state, bcast, rel: dict, rid: int) -> int | web.Response:
    """The record holds; its tracks are followed as usual. The title on
    screen stays when this record has it, else the record waits for one."""
    saved = await _save_if_still_a_record(state, bcast, "record", rid, None)
    if isinstance(saved, web.Response):
        return saved
    shown = _shown_from_record(state.undo_stack[-1].shown)
    track = _find_title_on_release(rel, (shown or {}).get("title"))
    state.last_vinyl = _build_payload(rel, rid, track, "user-selected")
    _set_pick(state, bcast, saved, rid, None, None)
    return saved


async def _refuse_guess(state, bcast, rid: int, position: str) -> int | web.Response:
    """The guess stays away for ``DISMISSED_GUESS_TTL_S``."""
    saved = await _save_if_still_a_record(state, bcast, "refuse", rid, position)
    if isinstance(saved, web.Response):
        return saved
    state.dismissed_guesses[(rid, position)] = asyncio.get_running_loop().time()
    pending = state.pending_guess
    if (
        pending and pending.get("position") == position
        and (state.last_vinyl or {}).get("release_id") == rid
    ):
        state.pending_guess = None
    log.info("guess refused: release=%s pos=%s", rid, position)
    return saved


def _read_named(body: dict | None) -> tuple[bool, int, str | None] | None:
    """``(is it a refusal, release_id, track_position)``, or None when the
    body makes no sense. Only a pick may leave the track out."""
    if body is None:
        return None
    refused = "not" in body
    named = body["not"] if refused else body
    if not isinstance(named, dict):
        return None
    rid, position = whole_number(named, "release_id"), words(named, "track_position")
    left_out = "track_position" not in named and not refused
    if rid is None or (position is None and not left_out):
        return None
    return refused, rid, position


async def say_playing(request: web.Request) -> web.Response:
    """Answers ``{"ok": true, "correction_id"}``, or a refusal that changes
    nothing: 400 ``bad-request``, 404 ``unknown-record`` or
    ``unknown-track``, 409 ``not-a-record`` when the turntable isn't what is
    playing."""
    state, bcast = request.app.get("state"), request.app.get("broadcaster")
    if state is None or bcast is None:
        return not_ready()
    named = _read_named(await read_body(request))
    if named is None:
        return refuse(400, "bad-request")
    async with state.correcting:
        return await _correct(state, bcast, *named)


async def _correct(
    state, bcast, refused: bool, rid: int, position: str | None,
) -> web.Response:
    if state.sonos_source != "vinyl":
        return refuse(409, "not-a-record")
    rel = await asyncio.to_thread(discogs_catalog.get_release, rid)
    if rel is None:
        return refuse(404, "unknown-record")
    track = None if position is None else _find_track_on_release(rel, position)
    if position is not None and track is None:
        return refuse(404, "unknown-track")

    if refused:
        said = await _refuse_guess(state, bcast, rid, track["position"])
    elif track is not None:
        said = await _pick_track(state, bcast, rel, rid, track)
    else:
        said = await _pick_record(state, bcast, rel, rid)
    if isinstance(said, web.Response):
        return said
    if refused:
        await bcast.refresh()
    else:
        await bcast.publish(state.last_vinyl)
        _maybe_schedule_art_fetch(rid, state.last_vinyl)
    return web.json_response({"ok": True, "correction_id": said})
