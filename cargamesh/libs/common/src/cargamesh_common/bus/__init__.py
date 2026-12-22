"""BaseEventBus: work distribution + audit export.

* memory  : asyncio queues with N workers per subscription, retries and a dead-letter list.
            Same at-least-once contract as Pub/Sub, so handlers must be idempotent.
* pubsub  : Google Cloud Pub/Sub. publish() goes to `<prefix>-<topic>`; delivery arrives via a
            push subscription on the orchestrator's /internal/pubsub/push endpoint, which calls
            `dispatch_push()` with the decoded envelope.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import uuid
from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable
from typing import Any

from ..settings import Settings, get_settings

log = logging.getLogger(__name__)
Handler = Callable[[dict[str, Any]], Awaitable[None]]


class BaseEventBus(ABC):
    def __init__(self) -> None:
        self._handlers: dict[str, Handler] = {}

    @abstractmethod
    async def publish(self, topic: str, message: dict[str, Any], *, ordering_key: str | None = None) -> str: ...

    def subscribe(self, topic: str, handler: Handler, *, concurrency: int = 1) -> None:
        self._handlers[topic] = handler

    async def start(self) -> None:  # pragma: no cover - default no-op
        return None

    async def stop(self) -> None:  # pragma: no cover - default no-op
        return None

    async def dispatch_push(self, topic: str, message: dict[str, Any]) -> None:
        handler = self._handlers.get(topic)
        if handler is None:
            raise KeyError(f"no handler subscribed for topic {topic!r}")
        await handler(message)


class MemoryEventBus(BaseEventBus):
    def __init__(self, max_attempts: int = 3) -> None:
        super().__init__()
        self._queues: dict[str, asyncio.Queue[tuple[str, dict[str, Any], int]]] = {}
        self._concurrency: dict[str, int] = {}
        self._workers: list[asyncio.Task[None]] = []
        self.max_attempts = max_attempts
        self.dead_letters: list[dict[str, Any]] = []
        self.published: dict[str, int] = {}
        self._started = False
        self._stopping = False
        self._busy: set[asyncio.Task[None]] = set()

    def _queue(self, topic: str) -> asyncio.Queue[tuple[str, dict[str, Any], int]]:
        if topic not in self._queues:
            self._queues[topic] = asyncio.Queue()
        return self._queues[topic]

    async def publish(self, topic: str, message: dict[str, Any], *, ordering_key: str | None = None) -> str:
        msg_id = uuid.uuid4().hex
        self.published[topic] = self.published.get(topic, 0) + 1
        if topic in self._handlers:  # topics with no subscriber are fire-and-forget (audit export)
            await self._queue(topic).put((msg_id, message, 1))
        return msg_id

    def subscribe(self, topic: str, handler: Handler, *, concurrency: int = 1) -> None:
        super().subscribe(topic, handler)
        self._concurrency[topic] = max(1, concurrency)
        if self._started:
            self._spawn(topic)

    def _spawn(self, topic: str) -> None:
        for i in range(self._concurrency[topic]):
            self._workers.append(asyncio.create_task(self._worker(topic), name=f"bus:{topic}:{i}"))

    async def _worker(self, topic: str) -> None:
        queue = self._queue(topic)
        handler = self._handlers[topic]
        me = asyncio.current_task()
        assert me is not None
        # Not `while True`: a library inside the handler may turn a cancellation into an ordinary error, and the
        # worker would then survive stop() and block the process from exiting.
        while not self._stopping:
            msg_id, message, attempt = await queue.get()
            self._busy.add(me)
            try:
                await handler(message)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # at-least-once: retry, then dead-letter
                log.warning("bus handler failed topic=%s attempt=%s: %s", topic, attempt, exc)
                if attempt < self.max_attempts:
                    await queue.put((msg_id, message, attempt + 1))
                else:
                    self.dead_letters.append({"id": msg_id, "topic": topic, "message": message, "error": str(exc)})
            finally:
                self._busy.discard(me)
                queue.task_done()

    async def start(self) -> None:
        if self._started:
            return
        self._started, self._stopping = True, False
        for topic in self._handlers:
            self._spawn(topic)

    async def stop(self, grace_s: float = 8) -> None:
        """Let the packages being processed finish (deploys and restarts), then cancel whatever is left."""
        self._stopping = True
        for task in self._workers:
            if task not in self._busy:
                task.cancel()
        if self._workers:
            _, late = await asyncio.wait(self._workers, timeout=grace_s)
            for task in late:
                task.cancel()
            if late:
                await asyncio.wait(late, timeout=grace_s)
        self._workers.clear()
        self._started = False

    async def drain(self) -> None:
        """Wait until every subscribed queue is empty (tests / batch completion)."""
        for topic in list(self._handlers):
            await self._queue(topic).join()


class PubSubEventBus(BaseEventBus):
    def __init__(self, project: str, prefix: str) -> None:
        super().__init__()
        from google.cloud import pubsub_v1  # lazy: GCP only

        self._publisher = pubsub_v1.PublisherClient(
            publisher_options=pubsub_v1.types.PublisherOptions(enable_message_ordering=True)
        )
        self._project = project
        self._prefix = prefix

    def topic_path(self, topic: str) -> str:
        return self._publisher.topic_path(self._project, f"{self._prefix}-{topic.replace('.', '-')}")

    async def publish(self, topic: str, message: dict[str, Any], *, ordering_key: str | None = None) -> str:
        data = json.dumps(message, default=str).encode()
        future = self._publisher.publish(
            self.topic_path(topic), data, ordering_key=ordering_key or "", topic=topic
        )
        return await asyncio.wrap_future(future)

    @staticmethod
    def decode_push(envelope: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        msg = envelope["message"]
        topic = msg.get("attributes", {}).get("topic", "")
        payload = json.loads(base64.b64decode(msg.get("data", "")).decode() or "{}")
        return topic, payload


def build_event_bus(settings: Settings | None = None) -> BaseEventBus:
    settings = settings or get_settings()
    if settings.bus_backend == "pubsub":
        return PubSubEventBus(settings.gcp_project, settings.pubsub_topic_prefix)
    return MemoryEventBus()
