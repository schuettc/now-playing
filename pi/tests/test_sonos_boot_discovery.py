"""At boot the network may come up after the orchestrator starts: the
listener keeps looking for the zone until it appears or shutdown is asked.
"""
from __future__ import annotations

import asyncio
import logging
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from nowplaying.sonos import listener as _listener


def _fake_coord() -> MagicMock:
    coord = MagicMock()
    coord.player_name = "Office"
    coord.ip_address = "192.168.1.100"
    sub = MagicMock()
    sub.unsubscribe = AsyncMock()
    coord.avTransport.subscribe = AsyncMock(return_value=sub)
    return coord


def _quick_retries():
    return (
        patch.object(_listener, "_ZONE_RETRY_FIRST_S", 0.01),
        patch.object(_listener, "_ZONE_RETRY_MAX_S", 0.02),
        patch.object(_listener.events_asyncio.event_listener, "async_stop", new=AsyncMock()),
        patch.object(_listener, "_STARTUP_PROBE_TIMEOUT_S", 999.0),
        patch.object(_listener, "_WATCHDOG_INTERVAL_S", 999.0),
    )


@pytest.mark.asyncio
async def test_listener_waits_until_the_zone_appears(caplog):
    coord = _fake_coord()
    answers = iter([None, None, coord])
    seen: list = []
    stop = asyncio.Event()
    a, b, c, d, e = _quick_retries()
    with (
        a, b, c, d, e,
        patch.object(_listener, "find_zone", side_effect=lambda _n: next(answers)),
        caplog.at_level(logging.WARNING, logger="nowplaying.sonos.listener"),
    ):
        task = asyncio.create_task(
            _listener.run_listener("Office", AsyncMock(), stop, on_coord=seen.append),
        )
        for _ in range(100):
            if coord.avTransport.subscribe.await_count:
                break
            await asyncio.sleep(0.01)
        assert not task.done()
        stop.set()
        await asyncio.wait_for(task, timeout=2)

    coord.avTransport.subscribe.assert_awaited_once()
    assert seen == [coord]
    misses = [r for r in caplog.records if "not found" in r.message]
    assert len(misses) == 2


@pytest.mark.asyncio
async def test_listener_stops_looking_when_stop_is_set():
    calls: list = []
    stop = asyncio.Event()
    a, b, c, d, e = _quick_retries()
    with a, b, c, d, e, patch.object(_listener, "find_zone", side_effect=calls.append):
        task = asyncio.create_task(_listener.run_listener("Office", AsyncMock(), stop))
        await asyncio.sleep(0.1)
        assert not task.done()
        stop.set()
        await asyncio.wait_for(task, timeout=2)
        tried = len(calls)
        await asyncio.sleep(0.1)

    assert tried >= 2
    assert len(calls) == tried
