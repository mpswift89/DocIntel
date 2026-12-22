"""BaseCRMAdapter: the only way agents and MCP servers touch a courier's CRM.

Implementations:
* LocalMockCRMAdapter   (CRM_ADAPTER=local_mock)        -> CargaMesh's local crm-api simulator
* GenericRestCRMAdapter (CRM_ADAPTER=generic_rest_crm)  -> any REST CRM described by a YAML mapping
Every write takes an idempotency key; adapters must forward it so retries never double-bill.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import datetime
from typing import Any

from ..domain import Client, Package, Prealert, RateCard, Tenant


class CRMError(Exception):
    def __init__(self, status: int, detail: Any):
        super().__init__(f"CRM error {status}: {detail}")
        self.status = status
        self.detail = detail


class BaseCRMAdapter(ABC):
    name: str = "base"

    # ---------------------------------------------------------------- reads
    @abstractmethod
    async def get_tenant(self, tenant_id: str) -> Tenant | None: ...

    @abstractmethod
    async def get_client_by_casillero(self, tenant_id: str, casillero: str) -> Client | None: ...

    @abstractmethod
    async def get_client(self, tenant_id: str, client_id: str) -> Client | None: ...

    @abstractmethod
    async def search_clients(self, tenant_id: str, q: str, limit: int = 10) -> list[Client]: ...

    @abstractmethod
    async def find_prealert(self, tenant_id: str, tracking: str) -> Prealert | None: ...

    @abstractmethod
    async def list_prealerts(self, tenant_id: str, client_id: str, limit: int = 20) -> list[Prealert]: ...

    @abstractmethod
    async def get_package(self, tenant_id: str, package_id: str) -> Package | None: ...

    @abstractmethod
    async def get_package_by_tracking(self, tenant_id: str, tracking: str) -> Package | None: ...

    @abstractmethod
    async def list_packages(
        self,
        tenant_id: str,
        *,
        status: str | None = None,
        client_id: str | None = None,
        q: str | None = None,
        received_since: datetime | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[Package]: ...

    @abstractmethod
    async def get_rate_card(self, tenant_id: str) -> RateCard | None: ...

    @abstractmethod
    async def get_stats(self, tenant_id: str) -> dict[str, Any]: ...

    # ---------------------------------------------------------------- writes
    @abstractmethod
    async def register_package(self, tenant_id: str, data: dict[str, Any], idempotency_key: str) -> Package: ...

    @abstractmethod
    async def set_package_hold(
        self, tenant_id: str, package_id: str, reason: str, note: str, idempotency_key: str
    ) -> Package: ...

    @abstractmethod
    async def update_package_status(
        self, tenant_id: str, package_id: str, status: str, idempotency_key: str
    ) -> Package: ...

    @abstractmethod
    async def apply_valuation(
        self, tenant_id: str, package_id: str, valuation: dict[str, Any], idempotency_key: str
    ) -> Package: ...

    @abstractmethod
    async def create_billing_invoice(
        self, tenant_id: str, package_id: str, billing: dict[str, Any], idempotency_key: str
    ) -> dict[str, Any]: ...

    @abstractmethod
    async def add_note(
        self, tenant_id: str, package_id: str, author: str, body: str, idempotency_key: str
    ) -> dict[str, Any]: ...

    async def create_prealert(self, tenant_id: str, data: dict[str, Any], idempotency_key: str) -> Prealert:
        """Client-portal operation; used by the synthetic batch generator to stage pre-alertas."""
        raise NotImplementedError(f"{self.name} does not support create_prealert")

    async def health(self) -> dict[str, Any]:
        return {"adapter": self.name, "ok": True}

    async def aclose(self) -> None:
        return None

    # helper for related-shipment checks (split shipment / "fraccionamiento")
    async def find_related_packages(
        self, tenant_id: str, client_id: str, since: datetime, exclude_tracking: str | None = None
    ) -> list[Package]:
        pkgs = await self.list_packages(tenant_id, client_id=client_id, received_since=since, limit=200)
        return [p for p in pkgs if p.tracking != exclude_tracking]
