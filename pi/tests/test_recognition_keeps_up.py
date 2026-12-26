"""Recognition must describe the record as it plays now.

When Shazam turns a request away, shazamio retries inside `recognize` for
about 100 seconds. Clips queued behind it, and the display fell more than 20
minutes behind the record. A track the user picked was then overridden by
matches on clips recorded long before the pick.
"""
from __future__ import annotations

import asyncio
import sys
import time
import types
from unittest.mock import AsyncMock

import pytest

from nowplaying.vinyl import runtime, shazam


@pytest.mark.asyncio
async def test_a_shazam_call_that_stalls_is_a_miss(monkeypatch):
    class Stalled:
        async def recognize(self, _path):
            await asyncio.sleep(5)

    monkeypatch.setitem(sys.modules, "shazamio", types.SimpleNamespace(Shazam=Stalled))
    monkeypatch.setattr(shazam, "SHAZAM_TIMEOUT_S", 0.05, raising=False)
    breaker = shazam.make_shazam_breaker()
    monkeypatch.setattr(shazam, "_breaker", breaker)

    started = time.monotonic()
    assert await shazam.identify("clip.wav") is None
    assert time.monotonic() - started < 1
    assert not breaker.should_allow(), "a stalled call must back off like any other failure"


@pytest.mark.asyncio
@pytest.mark.parametrize(("age_s", "recognized"), [(5, True), (45, False)])
async def test_only_recent_clips_are_recognized(age_s, recognized):
    on_clip = AsyncMock()
    clip = f"pi/data/clips/{int(time.time()) - age_s}_heartbeat.wav"
    await runtime._handle_heartbeat({"clip": clip, "level_db": -27.0}, on_clip)
    assert on_clip.await_count == (1 if recognized else 0)
