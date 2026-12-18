"""When the Sonos listener task dies, the service must exit non-zero so
systemd (Restart=on-failure) starts it again.
"""
from __future__ import annotations

import asyncio
import os
import signal
from unittest import mock

import pytest

from nowplaying.orchestrator import bootstrap
from nowplaying.sonos import listener
from nowplaying.vinyl import runtime


async def _until(stop: asyncio.Event) -> None:
    await stop.wait()


def _patched_main(run_listener, capture=None):
    """main_async with everything but the shutdown wiring stubbed out."""
    orch = mock.MagicMock()
    orch.on_sonos_event = mock.AsyncMock()
    orch.sonos_repoll_loop = mock.AsyncMock()
    orch.hygiene_loop = mock.AsyncMock()
    runner = mock.MagicMock()
    runner.cleanup = mock.AsyncMock()

    async def _capture(_hb, _cs, stop, **_kw):
        await stop.wait()

    patches = [
        mock.patch.object(bootstrap, "load_dotenv"),
        mock.patch.object(
            bootstrap, "_init_optional_features",
            new=mock.AsyncMock(return_value=(mock.MagicMock(), False)),
        ),
        mock.patch.object(bootstrap.art_overrides, "prewarm"),
        mock.patch.object(
            bootstrap, "_build_app",
            new=mock.AsyncMock(
                return_value=(mock.MagicMock(), runner, mock.MagicMock()),
            ),
        ),
        mock.patch.object(bootstrap, "find_zone", return_value=mock.MagicMock()),
        mock.patch.object(bootstrap, "emit_initial_state", new=mock.AsyncMock()),
        mock.patch.object(bootstrap, "Orchestrator", return_value=orch),
        mock.patch.object(
            bootstrap, "run_capture_supervised", new=capture or _capture,
        ),
        mock.patch.object(bootstrap, "run_listener", new=run_listener),
    ]
    return patches, runner


def _run_main(run_listener):
    patches, runner = _patched_main(run_listener)
    for p in patches:
        p.start()
    try:
        asyncio.run(asyncio.wait_for(bootstrap.main_async(), timeout=5))
    finally:
        for p in reversed(patches):
            p.stop()
    return runner


@pytest.fixture
def zone_env(monkeypatch):
    monkeypatch.setenv("SONOS_ZONE_NAME", "Office")


def test_listener_death_exits_non_zero_after_cleanup(zone_env):
    async def dying_listener(_zone, _on_event, _stop, **_kw):
        raise RuntimeError("zone 'Office' not found during re-discovery")

    patches, runner = _patched_main(dying_listener)
    for p in patches:
        p.start()
    try:
        with pytest.raises(SystemExit) as exc:
            asyncio.run(asyncio.wait_for(bootstrap.main_async(), timeout=5))
    finally:
        for p in reversed(patches):
            p.stop()
    assert exc.value.code == 1
    runner.cleanup.assert_awaited_once()


def test_requested_stop_exits_cleanly(zone_env):
    async def listener(_zone, _on_event, stop, **_kw):
        asyncio.get_running_loop().call_later(0.05, stop.set)
        await stop.wait()

    runner = _run_main(listener)
    runner.cleanup.assert_awaited_once()


def test_sigterm_while_zone_undiscovered_shuts_down(zone_env, tmp_path):
    """The boot the Pi had with no network yet: no zone, capture spawning.
    The listener keeps looking instead of ending the loop, and SIGTERM
    stops the service, its capture child included, within seconds."""
    fake_capture = tmp_path / "capture.py"
    fake_capture.write_text("import time\ntime.sleep(60)\n")
    misses = []

    def no_zone(_name):
        misses.append(1)

    async def sigterm_once_capture_runs():
        while runtime._capture_pid is None or len(misses) < 3:
            await asyncio.sleep(0.01)
        os.kill(os.getpid(), signal.SIGTERM)

    async def boot():
        sender = asyncio.create_task(sigterm_once_capture_runs())
        try:
            await asyncio.wait_for(bootstrap.main_async(), timeout=10)
        finally:
            sender.cancel()

    patches, runner = _patched_main(
        listener.run_listener, capture=runtime.run_capture_supervised,
    )
    patches += [
        mock.patch.object(bootstrap, "find_zone", new=no_zone),
        mock.patch.object(listener, "find_zone", new=no_zone),
        mock.patch.object(listener, "_ZONE_RETRY_FIRST_S", 0.01),
        mock.patch.object(listener, "_ZONE_RETRY_MAX_S", 0.02),
        mock.patch.object(runtime, "CAPTURE_SCRIPT", fake_capture),
    ]
    for p in patches:
        p.start()
    try:
        asyncio.run(boot())
    finally:
        for p in reversed(patches):
            p.stop()
    runner.cleanup.assert_awaited_once()
    assert runtime._capture_pid is None
