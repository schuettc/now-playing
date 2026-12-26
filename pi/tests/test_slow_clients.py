"""A client that stops reading (a computer that went to sleep) holds nobody
up, and is let go."""
from __future__ import annotations

import asyncio
from unittest import mock

import pytest

from nowplaying.api import broadcaster
from nowplaying.api.broadcaster import Broadcaster

pytestmark = pytest.mark.asyncio

LIMIT_S = 0.1


class Client:
    def __init__(self, *, reads: bool = True) -> None:
        self.closed = False
        self.reads = reads
        self.got: list[str] = []

    async def send_json(self, msg: dict) -> None:
        if not self.reads:
            await asyncio.Event().wait()
        await asyncio.sleep(0)
        self.got.append(msg["payload"]["title"])

    async def close(self) -> None:
        self.closed = True


@pytest.fixture(autouse=True)
def _short_limit():
    with mock.patch.object(broadcaster, "SEND_LIMIT_S", LIMIT_S, create=True):
        yield


async def _publish(b: Broadcaster, *titles: str) -> float:
    start = asyncio.get_running_loop().time()
    async with asyncio.timeout(2):
        await asyncio.gather(*(b.publish({"title": t}) for t in titles))
    return asyncio.get_running_loop().time() - start


async def test_clients_that_stop_reading_are_let_go_after_one_limit():
    b = Broadcaster()
    asleep, awake = [Client(reads=False) for _ in range(3)], Client()
    b._clients.update([*asleep, awake])
    assert await _publish(b, "one", "two", "three") < 2 * LIMIT_S
    assert awake.got == ["one", "two", "three"]
    assert b._clients == {awake}
    await asyncio.sleep(0)
    # Closed, so that it connects again when it is back.
    assert [c.closed for c in asleep] == [True] * 3
    assert awake.closed is False


async def test_a_client_that_does_not_read_its_first_message_is_let_go():
    b = Broadcaster()
    await _publish(b, "one")
    asleep = Client(reads=False)
    async with asyncio.timeout(2):
        await b.add(asleep)
    assert b._clients == set()
    await asyncio.sleep(0)
    assert asleep.closed is True
