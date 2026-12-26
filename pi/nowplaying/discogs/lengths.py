"""Find the track lengths a Discogs release doesn't list, on MusicBrainz.

A length matched by title alone is often another version's, so an edition is
believed only when its lengths agree with the ones the record does list.
"""
from __future__ import annotations

import asyncio
import logging
import re
from collections import defaultdict

from nowplaying.coverart import Unreachable
from nowplaying.discogs import catalog
from nowplaying.discogs.catalog import _normalize
from nowplaying.discovery import musicbrainz_lookup

log = logging.getLogger("nowplaying.lengths")

AGREE_WITHIN_S = 5
AGREEING_SHARE = 0.75
MAX_EDITIONS = 3
ASK_AGAIN_AFTER_S = 30 * 86400
# MusicBrainz answers 503 in busy moments and asks to be tried again. A song
# may be short, so not much later.
TRY_AGAIN_AFTER_S = (3, 15)

# Discogs tells artists of one name apart with a trailing number.
_ARTIST_NUMBER_RE = re.compile(r"\s*\(\d+\)\s*$")


def _paired(own: list[dict], edition: list[dict]) -> list[tuple[dict, dict]]:
    """The tracks both list under one title. A title one of them has more
    often than the other can't be told apart and is left out."""
    ours, theirs = defaultdict(list), defaultdict(list)
    for tracks, by_title in ((own, ours), (edition, theirs)):
        for t in tracks:
            by_title[_normalize(t.get("title") or "")].append(t)
    return [
        pair for title, mine in ours.items()
        if title and len(mine) == len(theirs[title])
        for pair in zip(mine, theirs[title])
    ]


def _filled_by(own: list[dict], edition: list[dict]) -> tuple[float, dict[str, int]] | None:
    """``(share of lengths agreeing, lengths it fills)``, or None when the
    edition is not to be believed about this record."""
    if any(t.get("duration_seconds") for t in own):
        pairs = _paired(own, edition)
        off = [
            abs(a["duration_seconds"] - b["duration_seconds"]) for a, b in pairs
            if a.get("duration_seconds") and b.get("duration_seconds")
        ]
        if not off:
            return None
        share = sum(d <= AGREE_WITHIN_S for d in off) / len(off)
        if share < AGREEING_SHARE:
            return None
    else:
        def titles(tracks: list[dict]) -> list[str]:
            return [_normalize(t.get("title") or "") for t in tracks]

        if titles(own) != titles(edition):
            return None
        pairs, share = list(zip(own, edition)), 1.0
    return share, {
        a["position"]: int(b["duration_seconds"]) for a, b in pairs
        if not a.get("duration_seconds") and b.get("duration_seconds")
    }


def lengths_from(own: list[dict], editions: list[list[dict]]) -> dict[str, int]:
    """``{position: seconds}`` for the record's tracks with no length, from
    the edition that agrees with it most, then the one that fills most."""
    believed = [f for e in editions if (f := _filled_by(own, e)) is not None]
    return max(believed, key=lambda f: (f[0], len(f[1])), default=(0.0, {}))[1]


async def fill_missing_lengths(release_id: int) -> int:
    """Ask MusicBrainz for the release's missing lengths and save them.
    Returns how many were saved; never raises. An answer, also an empty one,
    holds the next question back for thirty days; a failed request doesn't."""
    try:
        return await _fill(release_id)
    except Unreachable as e:
        log.info("lengths: release=%s MusicBrainz gave no answer: %r", release_id, e)
    except Exception as e:  # noqa: BLE001 — a background extra must never break playing
        log.warning("lengths: release=%s failed: %r", release_id, e)
    return 0


async def _answer(request, *args, **kw):
    """One MusicBrainz request, tried again after each of
    ``TRY_AGAIN_AFTER_S`` when it gets no answer."""
    for wait_s in TRY_AGAIN_AFTER_S:
        try:
            return await request(*args, **kw)
        except Unreachable:
            await asyncio.sleep(wait_s)
    return await request(*args, **kw)


async def _fill(release_id: int) -> int:
    rel = await asyncio.to_thread(catalog.get_release, release_id)
    own = (rel or {}).get("tracks") or []
    if all(t.get("duration_seconds") for t in own):
        return 0
    if await asyncio.to_thread(
        catalog.lengths_asked_within, release_id, ASK_AGAIN_AFTER_S,
    ):
        return 0
    mbids = await _answer(
        musicbrainz_lookup.search_release_mbids,
        _ARTIST_NUMBER_RE.sub("", rel.get("artist") or ""), rel.get("title") or "",
    )
    editions = []
    for mbid in mbids[:MAX_EDITIONS]:
        found = await _answer(
            musicbrainz_lookup._fetch_release_full, mbid, timeout_s=15.0,
        )
        if found is not None:
            editions.append(found["tracks"])
    saved = 0
    for position, seconds in lengths_from(own, editions).items():
        saved += await asyncio.to_thread(
            catalog.set_track_duration, release_id, position, seconds,
        )
    await asyncio.to_thread(catalog.note_lengths_asked, release_id)
    log.info(
        "lengths: release=%s editions=%d saved=%d", release_id, len(editions), saved,
    )
    return saved
