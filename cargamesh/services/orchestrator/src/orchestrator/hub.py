"""In-process event fan-out for SSE and WebSocket subscribers (plus export to the event bus)."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field

from cargamesh_common.bus import BaseEventBus
from cargamesh_common.domain import AgentEvent

log = logging.getLogger(__name__)


@dataclass(eq=False)
class Subscription:
    tenant_id: str | None
    run_id: str | None
    queue: asyncio.Queue[AgentEvent] = field(default_factory=lambda: asyncio.Queue(maxsize=2000))

    def matches(self, ev: AgentEvent) -> bool:
        return (self.tenant_id in (None, ev.tenant_id)) and (self.run_id in (None, ev.run_id))


class EventHub:
    def __init__(self, bus: BaseEventBus | None = None) -> None:
        self._subs: set[Subscription] = set()
        self._bus = bus
        self.count = 0

    def subscribe(self, tenant_id: str | None = None, run_id: str | None = None) -> Subscription:
        sub = Subscription(tenant_id, run_id)
        self._subs.add(sub)
        return sub

    def unsubscribe(self, sub: Subscription) -> None:
        self._subs.discard(sub)

    async def publish(self, ev: AgentEvent) -> None:
        self.count += 1
        for sub in list(self._subs):
            if not sub.matches(ev):
                continue
            if sub.queue.full():  # slow consumer: drop the oldest event rather than block the pipeline
                try:
                    sub.queue.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            sub.queue.put_nowait(ev)
        if self._bus is not None:
            try:
                await self._bus.publish("run.events", ev.model_dump(mode="json"), ordering_key=ev.run_id)
            except Exception as exc:  # export is best effort; never break a run on analytics
                log.debug("event export failed: %s", exc)
