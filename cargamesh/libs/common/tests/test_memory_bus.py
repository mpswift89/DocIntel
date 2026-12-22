"""Shutdown of the in-memory bus: a stuck or cancelled handler must never keep the process alive."""

import asyncio

from cargamesh_common.bus import MemoryEventBus


async def _bus(handler) -> MemoryEventBus:
    bus = MemoryEventBus()
    bus.subscribe("t", handler)
    await bus.start()
    await bus.publish("t", {})
    await asyncio.sleep(0.01)
    return bus


async def test_stop_lets_work_in_progress_finish():
    done = []

    async def handler(_):
        await asyncio.sleep(0.05)
        done.append(1)

    await asyncio.wait_for((await _bus(handler)).stop(), 1)
    assert done == [1]


async def test_stop_returns_when_a_handler_swallows_the_cancellation():
    async def handler(_):
        try:
            await asyncio.sleep(60)
        except asyncio.CancelledError:
            raise RuntimeError("tool error") from None

    await asyncio.wait_for((await _bus(handler)).stop(grace_s=0.05), 1)
