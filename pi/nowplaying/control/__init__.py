"""Control endpoints: what the user says from a screen.

POST /api/playing   {release_id, track_position} | {release_id} | {not: {...}}
POST /api/plays/fix {play_ids, release_id, track_position} | {play_ids, remove: true}
POST /api/undo      {} | {correction_id}
POST /api/forget    {release_id, track_position}
GET  /api/collection/search?q=...
GET  /api/release/{release_id}/tracklist

A refusal is ``{"ok": false, "reason": <one word>}`` and changes nothing.
"""
from __future__ import annotations

from aiohttp import web

from nowplaying.discogs import catalog as discogs_catalog

from nowplaying.control.forget import forget
from nowplaying.control.playing import say_playing
from nowplaying.control.plays import fix_plays
from nowplaying.control.search import (
    _build_artist_groups,
    _build_rerank_ctx,
    _build_search_item,
    _build_search_sql,
    _collect_search_items,
    _fetch_release_tracks,
    _maybe_llm_rerank_items,
    _rank_and_truncate,
    _reorder_by_verdict,
    _score_release,
    _score_token,
    _strip_scores,
    release_tracklist,
    search_collection,
)
from nowplaying.control.undo import undo

__all__ = [
    "discogs_catalog",
    "fix_plays",
    "forget",
    "register",
    "say_playing",
    "undo",
    "_build_artist_groups",
    "_build_rerank_ctx",
    "_build_search_item",
    "_build_search_sql",
    "_collect_search_items",
    "_fetch_release_tracks",
    "_maybe_llm_rerank_items",
    "_rank_and_truncate",
    "_reorder_by_verdict",
    "_score_release",
    "_score_token",
    "_strip_scores",
    "release_tracklist",
    "search_collection",
]


def register(app: web.Application) -> None:
    app.router.add_post("/api/playing", say_playing)
    app.router.add_post("/api/plays/fix", fix_plays)
    app.router.add_post("/api/undo", undo)
    app.router.add_post("/api/forget", forget)
    app.router.add_get("/api/collection/search", search_collection)
    app.router.add_get("/api/release/{release_id}/tracklist", release_tracklist)
