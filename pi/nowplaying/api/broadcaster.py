"""Broadcaster + WS handler — fans out NowPlaying payloads to kiosk clients."""
from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any

from aiohttp import WSMsgType, web

from nowplaying.api._paths import log

# Fields that determine whether two consecutive payloads are the same play.
# Timestamps (ts, track_started_at) and transport metadata (anchor_source,
# duration_seconds) are intentionally excluded: they change on every
# Sonos UPnP resubscribe NOTIFY even when nothing the kiosk cares about has
# changed.  Comparing only these fields means a Sonos resubscribe that
# re-asserts an identical {state, source, title=None, ...} is correctly
# identified as redundant and suppressed.  ``queue`` is compared separately
# with SENT_AGAIN_FIELDS: a changed queue is sent, but is not a new play.
PUBLISH_CONTENT_FIELDS: tuple[str, ...] = (
    "state",
    "source",
    "title",
    "artist",
    "release_id",
    "track_position",
    "match_method",
    "art_url",
    "album",
    "guess",
    "predicted",
)

# What is sent again when it changes although the play is the same: the lists,
# and what the view works out (see api/feed.py).
SENT_AGAIN_FIELDS: tuple[str, ...] = (
    "queue", "tracklist", "certainty", "pick", "last_recognized_at",
    "out_of_date", "guess",
)

# How long a client may take to accept a message. One that takes longer has
# stopped reading, as a computer does that went to sleep.
SEND_LIMIT_S = 2.0

# match_method values that indicate real track recognition has occurred.
# A payload carrying one of these methods (with actual metadata) should never
# be suppressed — it represents a genuine audio event.
_REAL_RECOGNITION_METHODS: frozenset[str] = frozenset(
    {
        "shazam",
        "fingerprint",
        "fingerprint-anchor",
        "user-identified",
        "user-selected",
        "sonos-didl",
        "sonos-polled",
    }
)


def _content(payload: dict[str, Any], field: str) -> Any:
    """A field as it says which play this is. A guess with less time left is
    the same guess."""
    value = payload.get(field)
    if field == "guess" and value:
        return {k: v for k, v in value.items() if k not in ("expires_in_s", "confidence")}
    return value


def _is_stopped_to_empty_vinyl(
    prev: dict[str, Any],
    curr: dict[str, Any],
) -> bool:
    """Return True when *curr* is a bare vinyl-PLAYING after idle (STOPPED).

    Sonos reports state=PLAYING for Line-In whenever the source is *selected*,
    regardless of whether audio is actually flowing.  When the orchestrator is
    idle (last publish was state=STOPPED) and a Sonos resubscribe NOTIFY arrives
    with state=PLAYING source=vinyl but no track metadata, it is NOT a real audio
    event — it is Sonos re-asserting source selection after renewing its UPnP
    subscription.  Suppressing this prevents the kiosk from leaving the idle
    clock screen on every ~10-minute Sonos resubscribe cycle.

    Suppression conditions (all must hold):
    - prev state == STOPPED   (we are currently idle)
    - curr state == PLAYING
    - curr source == vinyl
    - curr title is None/absent
    - curr artist is None/absent
    - curr release_id is None/absent
    - curr match_method not in _REAL_RECOGNITION_METHODS (or absent)

    The kiosk leaves idle only when capture detects real audio (audible-edge) or
    a Sonos NOTIFY arrives with actual track metadata (title, artist, etc.).
    """
    if prev.get("state") != "STOPPED":
        return False
    if curr.get("state") != "PLAYING":
        return False
    if curr.get("source") != "vinyl":
        return False
    # Any real track metadata present → this is a genuine audio event.
    if curr.get("title") is not None:
        return False
    if curr.get("artist") is not None:
        return False
    if curr.get("release_id") is not None:
        return False
    if curr.get("match_method") in _REAL_RECOGNITION_METHODS:
        return False
    return True


def _payloads_are_redundant(
    prev: dict[str, Any] | None,
    curr: dict[str, Any],
) -> tuple[bool, str]:
    """Return (True, reason) iff *curr* should be suppressed given *prev*.

    Two suppression paths:
    - ``content-identical``: all PUBLISH_CONTENT_FIELDS match (PR #185 case —
      handles second-and-later Sonos resubscribes that re-assert the same state).
    - ``stopped-to-empty-vinyl``: prev=STOPPED and curr is a bare vinyl-PLAYING
      with no track metadata (handles the FIRST resubscribe NOTIFY after idle).

    Returns False when *prev* is None (first publish always fires).
    """
    if prev is None:
        return False, ""
    if all(_content(prev, f) == _content(curr, f) for f in PUBLISH_CONTENT_FIELDS):
        return True, "content-identical"
    if _is_stopped_to_empty_vinyl(prev, curr):
        return True, "stopped-to-empty-vinyl"
    return False, ""


class Broadcaster:
    """Fan-out of NowPlaying payloads to connected WebSocket clients.

    ``view`` turns the last published payload into what clients get, at the
    moment they get it; without one they get the payload.
    """

    def __init__(
        self, view: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
    ) -> None:
        self.view = view or dict
        self._clients: set[web.WebSocketResponse] = set()
        self._last: dict[str, Any] | None = None
        self._sent: dict[str, Any] | None = None  # the view last sent
        self._lock = asyncio.Lock()
        # Held for the whole of a send, so that no client ends on an older
        # one: publishes and refreshes come from different tasks.
        self._sending = asyncio.Lock()
        self._closing: set[asyncio.Task] = set()

    @property
    def last(self) -> dict[str, Any] | None:
        """The payload last published. Not to be changed; to publish a
        change of it, ``amend``."""
        return self._last

    def current(self) -> dict[str, Any] | None:
        """What a client is to be shown now."""
        return None if self._last is None else self.view(self._last)

    async def add(self, ws: web.WebSocketResponse) -> None:
        async with self._sending:
            async with self._lock:
                self._clients.add(ws)
            shown = self.current()
            if shown is not None:
                await self._send_to([ws], shown)

    async def remove(self, ws: web.WebSocketResponse) -> None:
        async with self._lock:
            self._clients.discard(ws)

    async def publish(self, payload: dict[str, Any]) -> bool:
        """Broadcast the payload to all clients. Returns False when it is
        content-identical to the last one, True otherwise. Callers use
        the verdict to decide whether the play is a new one or a
        continuation (see history.record_play's extend_only).

        A content-identical payload is sent only when one of
        ``SENT_AGAIN_FIELDS`` differs, and still returns False because the
        play is the same."""
        async with self._sending:
            return await self._publish(payload)

    async def amend(
        self, change: Callable[[dict[str, Any]], dict[str, Any] | None],
    ) -> bool:
        """Publish ``change`` of the last payload, or nothing when that is
        None. It gets what is last when its turn to send comes, so it can't
        put back what a publish before it replaced."""
        async with self._sending:
            payload = None if self._last is None else change(self._last)
            return payload is not None and await self._publish(payload)

    async def _publish(self, payload: dict[str, Any]) -> bool:
        redundant, reason = _payloads_are_redundant(self._last, payload)
        view = self.view(payload)
        if redundant and not (
            reason == "content-identical" and self._differs(view)
        ):
            log.info(
                "publish: redundant (skipped) reason=%s source=%s title=%r",
                reason,
                payload.get("source"),
                payload.get("title"),
            )
            return False
        # Why: snapshot the payload so later in-place mutations by callers
        # (the orchestrator publishes state.last_vinyl by reference) don't
        # retroactively change our notion of "last published" and make the
        # next publish look redundant.
        self._last = dict(payload)
        log.info(
            "publish: clients=%d source=%s title=%r release_id=%s",
            len(self._clients),
            payload.get("source"),
            payload.get("title"),
            payload.get("release_id"),
        )
        await self._send(view)
        return not redundant

    async def refresh(self) -> bool:
        """Send again when what clients are to be shown has changed with no
        publish: a guess has run out, or the screen may be out of date by
        now. Returns whether it was sent."""
        async with self._sending:
            view = self.current()
            if view is None or not self._differs(view):
                return False
            await self._send(view)
            return True

    def _differs(self, view: dict[str, Any]) -> bool:
        sent = self._sent or {}
        return any(sent.get(f) != view.get(f) for f in SENT_AGAIN_FIELDS)

    async def _send(self, view: dict[str, Any]) -> None:
        self._sent = view
        async with self._lock:
            clients = list(self._clients)
        await self._send_to(clients, view)

    async def _send_to(
        self, clients: list[web.WebSocketResponse], view: dict[str, Any],
    ) -> None:
        """Send to all of them at the same time, and let go of those that
        fail or don't take it within ``SEND_LIMIT_S``."""
        msg = {"type": "now_playing", "payload": view}

        async def took_it(ws: web.WebSocketResponse) -> bool:
            if ws.closed:
                return False
            try:
                await asyncio.wait_for(ws.send_json(msg), SEND_LIMIT_S)
            except Exception as e:  # noqa: BLE001 — one client must not stop the others
                log.warning("publish send failed: %r", e)
                return False
            return True

        took = await asyncio.gather(*(took_it(ws) for ws in clients))
        dead = [ws for ws, ok in zip(clients, took) if not ok]
        if not dead:
            return
        log.info("dropping %d dead client(s)", len(dead))
        async with self._lock:
            self._clients.difference_update(dead)
        for ws in dead:
            task = asyncio.create_task(self._close(ws))
            self._closing.add(task)
            task.add_done_callback(self._closing.discard)

    @staticmethod
    async def _close(ws: web.WebSocketResponse) -> None:
        """Close the connection, so that the client connects again and gets
        what is on screen then. Nothing waits for it: one that has stopped
        reading doesn't answer."""
        try:
            await asyncio.wait_for(ws.close(), SEND_LIMIT_S)
        except Exception as e:  # noqa: BLE001 — it is let go already
            log.debug("closing a dropped client: %r", e)


async def ws_handler(request: web.Request) -> web.WebSocketResponse:
    ws = web.WebSocketResponse(heartbeat=30)
    await ws.prepare(request)
    bcast: Broadcaster = request.app["broadcaster"]
    await bcast.add(ws)
    log.info("ws client connected (%d total)", len(bcast._clients))
    try:
        async for msg in ws:
            if msg.type == WSMsgType.ERROR:
                log.warning("ws error: %s", ws.exception())
                break
    finally:
        await bcast.remove(ws)
        log.info("ws client disconnected (%d total)", len(bcast._clients))
    return ws
