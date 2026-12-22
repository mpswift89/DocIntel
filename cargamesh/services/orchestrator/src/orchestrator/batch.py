"""Batch ingestion: thousands of warehouse scans -> one run each, fanned out over the event bus.

Locally the MemoryEventBus runs N concurrent workers in-process; on GCP `package.ingest` is a Pub/Sub topic
whose push subscription calls /internal/pubsub/push on any orchestrator replica (Cloud Run autoscaling).
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from typing import Any

from cargamesh_common.bus import BaseEventBus
from cargamesh_common.crm import BaseCRMAdapter
from cargamesh_common.rules import load_tenants
from cargamesh_common.settings import get_settings
from cargamesh_common.synth import Synth

from .engine import Engine

log = logging.getLogger(__name__)
INGEST_TOPIC = "package.ingest"


class BatchService:
    def __init__(self, engine: Engine, bus: BaseEventBus) -> None:
        self.engine, self.bus = engine, bus
        self._tasks: set[asyncio.Task[None]] = set()

    async def handle(self, message: dict[str, Any]) -> None:
        await self.engine.execute(message["run_id"])

    async def enqueue_run(self, run_id: str) -> None:
        await self.bus.publish(INGEST_TOPIC, {"run_id": run_id}, ordering_key=run_id)

    async def create(self, tenant_id: str, scans: list[dict[str, Any]], source: str) -> str:
        batch_id = f"bat_{uuid.uuid4().hex[:12]}"
        await self.engine.store.add_batch(batch_id, tenant_id, source, len(scans))
        await self.engine.emit(tenant_id, None, "batch_created", {"batch_id": batch_id, "total": len(scans),
                                                                  "source": source}, batch_id=batch_id)

        async def fan_out() -> None:
            for scan in scans:
                scan = {k: v for k, v in scan.items() if k != "scenario"}
                scan["tenant_id"] = tenant_id
                run_id = await self.engine.submit(scan, batch_id=batch_id)
                await self.enqueue_run(run_id)

        task = asyncio.create_task(fan_out())
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return batch_id

    @staticmethod
    def demo_scans(limit: int | None = None) -> list[dict[str, Any]]:
        path = get_settings().seed_dir / "batches" / "demo_batch.jsonl"
        lines = path.read_text("utf-8").splitlines()
        return [json.loads(line) for line in lines[: limit or None] if line.strip()]


async def synthesize(crm: BaseCRMAdapter, tenant_id: str, count: int, seed: int | None = None) -> list[dict[str, Any]]:
    """Client-portal + warehouse simulator: creates pre-alertas in the CRM and returns matching scans."""
    tenant = next((t.model_dump() for t in load_tenants() if t.id == tenant_id), None)
    if tenant is None:
        raise ValueError(f"unknown tenant {tenant_id}")
    clients = [c.model_dump() for c in await crm.search_clients(tenant_id, "", limit=200)]
    if not clients:
        raise ValueError(f"tenant {tenant_id} has no clients")
    synth = Synth(seed if seed is not None else uuid.uuid4().int % 10_000)
    shipments = synth.batch(tenant, clients, count)
    sem = asyncio.Semaphore(16)

    async def stage(s: dict[str, Any]) -> None:
        if s["prealert"]:
            async with sem:
                pa = {k: v for k, v in s["prealert"].items() if k not in ("id", "tenant_id", "created_at")}
                await crm.create_prealert(tenant_id, pa, idempotency_key=f"synth:{s['scan']['tracking']}")

    await asyncio.gather(*(stage(s) for s in shipments))
    return [{"scenario": s["scenario"], **s["scan"]} for s in shipments]
