"""Shared helpers across the control endpoint families."""
from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timedelta, timezone

from aiohttp import web

from nowplaying import art_cache
from nowplaying.history import corrections
from nowplaying.orchestrator._prediction_advance import (
    follow_match_on_timeline,
    iso_z,
    seek_missing_lengths,
)
from nowplaying.orchestrator.pick import Pick
from nowplaying.orchestrator.side_timeline import boundary_window_s

log = logging.getLogger("nowplaying.control")

# With nothing to say when the picked song started, assume it began this long
# ago, and never more than a third of its length: people pick a song a little
# after it starts, not as it ends.
ASSUMED_POSITION_S = 45.0

# Maximum age (seconds) of an audible-edge entry that's still considered
# usable for estimating the initial track-position at pin time. Matches
# the prune window in `_record_audible_edge_for_llm`. Beyond this we fall
# back to other signals.
_AUDIBLE_EDGE_MAX_AGE_S = 60.0

# Max age (seconds) of `last_unmatched_after_match_unix_ts` for the
# predicted-advance latency path. Beyond this, the boundary is stale
# (e.g. user reopened the kiosk hours later) — fall back to 0.0.
_FIRST_MISS_MAX_AGE_S = 300.0


def refuse(status: int, reason: str) -> web.Response:
    """A refusal: one word the screens can act on. Nothing has changed."""
    return web.json_response({"ok": False, "reason": reason}, status=status)


def not_ready() -> web.Response:
    return refuse(503, "not-ready")


async def read_body(request: web.Request) -> dict | None:
    """The request's JSON object, or None when it isn't one."""
    try:
        body = await request.json()
    except ValueError:
        return None
    return body if isinstance(body, dict) else None


def whole_number(body: dict, name: str) -> int | None:
    value = body.get(name)
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def words(body: dict, name: str) -> str | None:
    value = body.get(name)
    return value if isinstance(value, str) and value.strip() else None


def _last_audible_edge(state) -> dict | None:
    """Return the most recent 'audible' edge entry from state, or None."""
    edges = getattr(state, "recent_audible_edges", None) or []
    for e in reversed(edges):
        if e.get("type") == "audible":
            return e
    return None


def _pin_matches_last_vinyl(state, pin_release_id: int, pin_track_position: str) -> bool:
    """False when last_vinyl records a *different* track than the pin."""
    last_vinyl = getattr(state, "last_vinyl", None)
    if last_vinyl is None:
        return True
    return (
        last_vinyl.get("release_id") == pin_release_id
        and last_vinyl.get("track_position") == pin_track_position
    )


def _pin_matches_anchor(state, pin_release_id: int, pin_track_position: str) -> bool:
    """False when the fingerprint anchor is for a *different* track than the pin."""
    anchor = getattr(state, "fingerprint_anchor", None)
    if anchor is None:
        return True
    return (
        anchor.get("release_id") == pin_release_id
        and anchor.get("track_position") == pin_track_position
    )


def _edges_bound_single_track(state) -> bool:
    """True when exactly one audible-edge exists and no silent-edge since — i.e.
    the audio context is a single uninterrupted track from needle-drop to now."""
    edges = getattr(state, "recent_audible_edges", None) or []
    audible_edges = [e for e in edges if e.get("type") == "audible"]
    silent_edges = [e for e in edges if e.get("type") == "silent"]
    return len(audible_edges) == 1 and not silent_edges


def _no_other_track_seen(state, pin_track_position: str) -> bool:
    """True when session memory contains no recognition for a track other than
    the pin's position since the last audible-edge.

    The snapshot-only checks (_pin_matches_last_vinyl, _pin_matches_anchor)
    always pass once ``last_vinyl`` shows the picked track; this check guards
    that path via session memory.
    """
    seen = getattr(state, "tracks_seen_since_audible_edge", None) or set()
    return not any(pos != pin_track_position for pos in seen)


def _is_fresh_side_first_track_for_pin(
    state, pin_release_id: int, pin_track_position: str,
) -> bool:
    """True when the audio context bounds a single track that matches
    the pin — the safe condition for retroactive backfill.

    A vinyl side always begins with silence before the first track, so
    the first audible-edge after a long silence is bounded by that
    silence. If no silent edge has fired since (no detected
    track-boundary) and no prior recognition of a *different* track has
    occurred, the audio between audible-edge and now is unambiguously
    the pinned track.

    Tracks 2+ on a side fail this gate (last_vinyl was set by the
    prior track's recognition; OR a silent→audible cycle is present
    in recent_audible_edges) and route to forward-only capture.
    """
    return (
        _pin_matches_last_vinyl(state, pin_release_id, pin_track_position)
        and _pin_matches_anchor(state, pin_release_id, pin_track_position)
        and _edges_bound_single_track(state)
        and _no_other_track_seen(state, pin_track_position)
    )


def _first_miss_initial_position_s(state) -> float | None:
    """Return seconds elapsed since the first Shazam-miss after the most
    recent confirm, or None if unusable.

    This is the predicted-advance latency: when the user pins a track
    via the inline confirm card, the real track has been playing since
    roughly that first-miss timestamp (the prior track stopped being
    recognized then), not since pin time. Returns None when the field
    is unset, in the past beyond the max-age window, or in the future.

    See docs/features/pin-position-ignores-predicted-advance-latency/.
    """
    first_miss_ts = getattr(state, "last_unmatched_after_match_unix_ts", None)
    if first_miss_ts is None:
        return None
    elapsed = time.time() - float(first_miss_ts)
    if elapsed < 0.0 or elapsed > _FIRST_MISS_MAX_AGE_S:
        return None
    return elapsed


def _anchor_position_s(
    state, release_id: int, track_position: str, now_mono: float,
) -> float | None:
    """Return extrapolated position from a matching fingerprint anchor, or None."""
    anchor = getattr(state, "fingerprint_anchor", None)
    if anchor is None:
        return None
    if anchor.get("release_id") != release_id or anchor.get("track_position") != track_position:
        return None
    last_pos = anchor.get("last_matched_ref_position_s")
    anchor_mono = anchor.get("monotonic_ts")
    if last_pos is None or anchor_mono is None:
        return None
    return float(last_pos) + (now_mono - float(anchor_mono))


def _audible_edge_position_s(
    state, release_id: int, track_position: str, now_mono: float,
) -> float | None:
    """Return elapsed-since-audible-edge position when conditions are met, or None."""
    if not _is_fresh_side_first_track_for_pin(state, release_id, track_position):
        return None
    edge = _last_audible_edge(state)
    if edge is None:
        return None
    edge_mono = edge.get("_ts_mono")
    if edge_mono is None:
        return None
    age = now_mono - float(edge_mono)
    if 0.0 <= age < _AUDIBLE_EDGE_MAX_AGE_S:
        return float(age)
    return None


def _estimate_initial_track_position_s(
    state,
    release_id: int,
    track_position: str,
    now_mono: float,
) -> float | None:
    """Estimate where in the track the user is at pin time, in seconds, when
    nothing told us when the song began (``State.song_began_at``).

    Estimation order (reliable cues only — never dead-reckoned drift):
    1. Fingerprint anchor on the SAME track being pinned: extrapolate
       from the anchor's last matched ref position. Most authoritative
       since the position comes from real fp_refs data.
    2. Fresh-side-first-track gate passes (single audible-edge, no
       silent edge since, no different-track recognition): use the
       audible-edge backdate. Safe because audio context contains
       only this one track.
    3. Shazam first-miss after a recent confirm.

    Returns ``None`` when no cue exists.
    """
    anchor_pos = _anchor_position_s(state, release_id, track_position, now_mono)
    if anchor_pos is not None:
        return anchor_pos
    edge_pos = _audible_edge_position_s(state, release_id, track_position, now_mono)
    if edge_pos is not None:
        return edge_pos
    first_miss = _first_miss_initial_position_s(state)
    if first_miss is not None:
        return first_miss
    return None


def _audible_edge_unix_ts(state) -> int | None:
    """Return the unix timestamp of the most recent audible-edge, or None.

    Used to match clip filenames (which are unix-timestamp prefixed) for
    retroactive backfill promotion.
    """
    edge = _last_audible_edge(state)
    if edge is None:
        return None
    ts_iso = edge.get("ts_iso")
    if not ts_iso:
        return None
    try:
        dt = datetime.fromisoformat(ts_iso.replace("Z", "+00:00"))
        return int(dt.timestamp())
    except (ValueError, AttributeError):
        return None


def _follow_pick_on_timeline(state) -> None:
    """Make the side timeline follow the track the user just picked (now in
    ``state.last_vinyl``), on the pick's clock, so that when its time is up
    the timeline moves on from the same moment. When only the record was
    picked the song goes on, with the start it had."""
    follow_match_on_timeline(
        state, started_at=state.track_started_at, supplied_start=False,
    )
    tl = state.side_timeline
    if tl is None:
        return
    if state.picked_track is not None:
        tl.started_at = state.picked_track.started_at
    state.track_started_at = iso_z(tl.started_at)
    state.last_vinyl["track_started_at"] = state.track_started_at


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


async def _safe_art_fetch(release_id: int, artist: str, album: str) -> None:
    """Fire-and-forget wrapper around ``art_cache.maybe_cache``.

    Lets a pick schedule the MusicBrainz Cover Art Archive lookup
    via ``asyncio.create_task`` without risking an unhandled-exception
    warning if the upstream call blows up in some unexpected way. The
    helper itself already swallows the expected error classes; this is
    the belt-and-suspenders catch-all.
    """
    try:
        await art_cache.maybe_cache(release_id, artist, album)
    except Exception as e:  # noqa: BLE001 — log+swallow is the contract
        log.warning(
            "pick art-fetch failed for release=%s: %r", release_id, e
        )


def _tracklist_from_release(rel: dict) -> list[dict]:
    """A catalog release's tracks in the shape payloads carry them."""
    return [
        {
            "position": t["position"],
            "side": t.get("side") or (t["position"][:1] if t.get("position") else ""),
            "title": t["title"],
            "clean_title": t.get("clean_title"),
            "duration_seconds": t.get("duration_seconds"),
        }
        for t in (rel.get("tracks") or [])
    ]


def _maybe_schedule_art_fetch(rid: int, payload: dict) -> None:
    """Fire MB Cover Art Archive lookup if artist+album are present."""
    art_artist = payload.get("artist") or ""
    art_album = payload.get("album") or ""
    if art_artist and art_album:
        asyncio.create_task(_safe_art_fetch(rid, art_artist, art_album))


def _shown_from_record(last: dict | None) -> dict | None:
    """The payload that was on screen when it is a track from a record, else
    None: what a correction corrects."""
    if not isinstance(last, dict) or not last.get("title"):
        return None
    return last if last.get("source") == "vinyl" else None


async def _save_correction(
    kind: str, release_id: int, track_position: str | None, shown: dict | None,
) -> int:
    return await asyncio.to_thread(
        corrections.add, kind, release_id=release_id,
        track_position=track_position, before=_shown_from_record(shown),
    )


def _song_began_at(state, rid: int, pos: str | None, now: datetime) -> datetime | None:
    """When the song playing now began, if a gap or the first sound of its
    side told us and that still is this song. It isn't once the track the
    timeline has been following since then has reached its listed end; for a
    pick of the track after it, near enough to the end is enough, because the
    pick is itself the news that the song has changed."""
    began = state.song_began_at
    tl = state.side_timeline
    if began is None or tl is None:
        return began
    if (tl.release_id, tl.position) == (rid, pos):
        return began
    end = tl.expected_end()
    if end is None:
        return began
    after = tl.tracks[tl.index + 1] if tl.has_next() else {}
    if tl.release_id == rid and after.get("position") == pos:
        end -= timedelta(seconds=boundary_window_s(tl.tracks, tl.index))
    return began if now < end else None


def _song_started_at(
    state, rid: int, pos: str, duration_s: float | None, now: datetime,
    reliable_position_s: float | None,
) -> datetime:
    """When the picked song started: the gap or first sound that began it;
    else ``reliable_position_s``, how far in the caller knows it to be; else
    the weaker cues (``_estimate_initial_track_position_s``); else the side
    timeline's start when it already follows this track; else
    ``ASSUMED_POSITION_S`` ago. A start that would put the song's end in the
    past is another song's, and is passed over."""
    def ago(seconds: float | None) -> datetime | None:
        return None if seconds is None else now - timedelta(seconds=seconds)

    tl = state.side_timeline
    on_timeline = tl is not None and (tl.release_id, tl.position) == (rid, pos)
    now_mono = asyncio.get_running_loop().time()
    for start in (
        state.song_began_at,
        ago(reliable_position_s),
        ago(_estimate_initial_track_position_s(state, rid, pos, now_mono)),
        tl.started_at if on_timeline else None,
    ):
        if start is None or start > now:
            continue
        if duration_s is None or (now - start).total_seconds() < duration_s:
            return start
    assumed = ASSUMED_POSITION_S
    if duration_s is not None:
        assumed = min(assumed, duration_s / 3.0)
    return now - timedelta(seconds=assumed)


def _set_pick(
    state, bcast, correction_id: int, rid: int, pos: str | None, duration_s: float | None,
    *, reliable_position_s: float | None = None,
) -> Pick:
    """Make the track (or with no ``pos`` only the record) the user named
    the pick, in place of any before it, and make the timeline follow it.
    ``state.last_vinyl`` already shows it."""
    now = datetime.now(timezone.utc)
    duration_s = float(duration_s) if duration_s else None
    if pos is not None:
        state.song_began_at = _song_began_at(state, rid, pos, now)
        started_at = _song_started_at(
            state, rid, pos, duration_s, now, reliable_position_s,
        )
        if (
            state.song_began_at is not None and started_at != state.song_began_at
        ):
            state.song_began_at = None  # longer ago than the song is
    else:
        started_at = now
    state.replace_pick(Pick(
        correction_id=correction_id, release_id=rid, track_position=pos,
        picked_at=now, started_at=started_at, duration_s=duration_s,
        picked_on=None if pos else state.last_vinyl.get("track_position"),
    ))
    if pos is not None:
        # A pick is a recognition: a later pick on this side must not take
        # its own track for the first one of the side.
        state.tracks_seen_since_audible_edge.add(pos)
        state.track_started_at = iso_z(started_at)
        state.last_vinyl["track_started_at"] = state.track_started_at
    state.last_vinyl["pick"] = {"id": correction_id, "track_position": pos}
    state.last_vinyl_confidence_set_at = asyncio.get_running_loop().time()
    state.predicted_position = None
    state.pending_guess = None
    _follow_pick_on_timeline(state)
    seek_missing_lengths(state, bcast, again=True)
    log.info(
        "pick set: correction=%s release=%s pos=%s started=%s duration=%s",
        correction_id, rid, pos, iso_z(started_at), duration_s,
    )
    return state.pick
