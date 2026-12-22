"""Wires every boundary from settings. One place decides local vs GCP; nothing else does."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from cargamesh_common.bus import BaseEventBus, build_event_bus
from cargamesh_common.crm import BaseCRMAdapter, build_crm_adapter
from cargamesh_common.llm import BaseLLMRouter, build_llm_router
from cargamesh_common.secrets import get_secret_provider
from cargamesh_common.settings import Settings, get_settings

from .agents import build_agents
from .batch import INGEST_TOPIC, BatchService
from .copilot import OpsCopilot
from .engine import Engine
from .gateway import ToolGateway
from .hub import EventHub
from .store import RunStore


@dataclass
class Runtime:
    settings: Settings
    bus: BaseEventBus
    store: RunStore
    hub: EventHub
    gateway: ToolGateway
    router: BaseLLMRouter
    engine: Engine
    batches: BatchService
    copilot: OpsCopilot
    crm: BaseCRMAdapter  # used only by the client-portal simulator (synthetic batches)

    async def start(self) -> None:
        self.bus.subscribe(INGEST_TOPIC, self.batches.handle, concurrency=self.settings.batch_concurrency)
        await self.bus.start()

    async def stop(self) -> None:
        await self.bus.stop()
        await self.gateway.aclose()
        await self.crm.aclose()


def build_runtime(
    settings: Settings | None = None,
    *,
    gateway: ToolGateway | None = None,
    crm: BaseCRMAdapter | None = None,
    router: BaseLLMRouter | None = None,
    store_url: str | None = None,
    bus: BaseEventBus | None = None,
) -> Runtime:
    s = settings or get_settings()
    bus = bus or build_event_bus(s)
    store = RunStore(store_url)
    hub = EventHub(bus)
    gateway = gateway or ToolGateway.from_settings(s)
    router = router or build_llm_router(s)
    key = get_secret_provider().get(s.hitl_signing_key_secret)
    engine = Engine(gateway, router, store, hub, build_agents(key))
    return Runtime(s, bus, store, hub, gateway, router, engine, BatchService(engine, bus), OpsCopilot(gateway, s),
                   crm or build_crm_adapter(s))


def inprocess_gateway(crm: BaseCRMAdapter) -> ToolGateway:
    """All three MCP servers mounted in-process against one CRM adapter (tests, evals, notebooks)."""
    from cargamesh_common.vector import HashingEmbedder, LocalVectorStore
    from mcp_crm_read.server import create_server as read_server
    from mcp_crm_write.server import create_server as write_server
    from mcp_tariff_kb.server import create_server as kb_server

    targets: dict[str, Any] = {
        "crm_read": read_server(crm),
        "crm_write": write_server(crm),
        "tariff_kb": kb_server(LocalVectorStore(), HashingEmbedder()),
    }
    return ToolGateway(targets)
