"""Adapter for CargaMesh's local crm-api (a simulator of a real courier CRM)."""

from __future__ import annotations

import asyncio
from datetime import datetime
from typing import Any

import httpx

from ..domain import Client, Package, Prealert, RateCard, Tenant
from ..settings import get_settings
from .base import BaseCRMAdapter, CRMError


class LocalMockCRMAdapter(BaseCRMAdapter):
    name = "local_mock"

    def __init__(
        self,
        base_url: str,
        api_key: str,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout: float = 15.0,
    ) -> None:
        self._client = httpx.AsyncClient(
            base_url=base_url.rstrip("/"),
            headers={"Authorization": f"Bearer {api_key}"},
            transport=transport,
            timeout=timeout,
        )
        # private crm-api on Cloud Run (APP_ENV=gcp): attach an IAM ID token for its URL
        self._cloud_run_audience = (base_url.rstrip("/") if transport is None and get_settings().app_env == "gcp"
                                    and base_url.startswith("https://") else None)

    async def _req(
        self,
        method: str,
        path: str,
        tenant_id: str | None,
        *,
        params: dict[str, Any] | None = None,
        json: Any = None,
        idempotency_key: str | None = None,
        allow_404: bool = False,
    ) -> Any:
        headers = {}
        if self._cloud_run_audience:
            # Cloud Run IAM reads X-Serverless-Authorization, leaving Authorization for the CRM's own API key
            from ..auth import cloud_run_id_token

            token = await asyncio.to_thread(cloud_run_id_token, self._cloud_run_audience)
            headers["X-Serverless-Authorization"] = f"Bearer {token}"
        if tenant_id:
            headers["X-Tenant-ID"] = tenant_id
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key
        params = {k: v for k, v in (params or {}).items() if v is not None}
        resp = await self._client.request(method, path, params=params, json=json, headers=headers)
        if resp.status_code == 404 and allow_404:
            return None
        if resp.status_code >= 400:
            try:
                detail = resp.json().get("detail", resp.text)
            except ValueError:
                detail = resp.text
            raise CRMError(resp.status_code, detail)
        return resp.json()

    # ---------------------------------------------------------------- reads
    async def get_tenant(self, tenant_id: str) -> Tenant | None:
        data = await self._req("GET", f"/v1/tenants/{tenant_id}", None, allow_404=True)
        return Tenant.model_validate(data) if data else None

    async def get_client_by_casillero(self, tenant_id: str, casillero: str) -> Client | None:
        data = await self._req("GET", "/v1/clients", tenant_id, params={"casillero": casillero, "limit": 1})
        items = data["items"]
        return Client.model_validate(items[0]) if items else None

    async def get_client(self, tenant_id: str, client_id: str) -> Client | None:
        data = await self._req("GET", f"/v1/clients/{client_id}", tenant_id, allow_404=True)
        return Client.model_validate(data) if data else None

    async def search_clients(self, tenant_id: str, q: str, limit: int = 10) -> list[Client]:
        data = await self._req("GET", "/v1/clients", tenant_id, params={"q": q, "limit": limit})
        return [Client.model_validate(i) for i in data["items"]]

    async def find_prealert(self, tenant_id: str, tracking: str) -> Prealert | None:
        data = await self._req("GET", "/v1/prealerts", tenant_id, params={"tracking": tracking, "limit": 1})
        return Prealert.model_validate(data["items"][0]) if data["items"] else None

    async def list_prealerts(self, tenant_id: str, client_id: str, limit: int = 20) -> list[Prealert]:
        data = await self._req("GET", "/v1/prealerts", tenant_id, params={"client_id": client_id, "limit": limit})
        return [Prealert.model_validate(i) for i in data["items"]]

    async def get_package(self, tenant_id: str, package_id: str) -> Package | None:
        data = await self._req("GET", f"/v1/packages/{package_id}", tenant_id, allow_404=True)
        return Package.model_validate(data) if data else None

    async def get_package_by_tracking(self, tenant_id: str, tracking: str) -> Package | None:
        data = await self._req("GET", f"/v1/packages/by-tracking/{tracking}", tenant_id, allow_404=True)
        return Package.model_validate(data) if data else None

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
    ) -> list[Package]:
        params = {
            "status": status,
            "client_id": client_id,
            "q": q,
            "received_since": received_since.isoformat() if received_since else None,
            "limit": limit,
            "offset": offset,
        }
        data = await self._req("GET", "/v1/packages", tenant_id, params=params)
        return [Package.model_validate(i) for i in data["items"]]

    async def get_rate_card(self, tenant_id: str) -> RateCard | None:
        data = await self._req("GET", "/v1/rate-card", tenant_id, allow_404=True)
        return RateCard.model_validate(data) if data else None

    async def get_stats(self, tenant_id: str) -> dict[str, Any]:
        return await self._req("GET", "/v1/stats", tenant_id)

    # ---------------------------------------------------------------- writes
    async def register_package(self, tenant_id: str, data: dict[str, Any], idempotency_key: str) -> Package:
        out = await self._req("POST", "/v1/packages", tenant_id, json=data, idempotency_key=idempotency_key)
        return Package.model_validate(out)

    async def set_package_hold(
        self, tenant_id: str, package_id: str, reason: str, note: str, idempotency_key: str
    ) -> Package:
        out = await self._req(
            "POST", f"/v1/packages/{package_id}/hold", tenant_id,
            json={"reason": reason, "note": note}, idempotency_key=idempotency_key,
        )
        return Package.model_validate(out)

    async def update_package_status(self, tenant_id: str, package_id: str, status: str, idempotency_key: str) -> Package:
        out = await self._req(
            "POST", f"/v1/packages/{package_id}/status", tenant_id, json={"status": status}, idempotency_key=idempotency_key
        )
        return Package.model_validate(out)

    async def apply_valuation(
        self, tenant_id: str, package_id: str, valuation: dict[str, Any], idempotency_key: str
    ) -> Package:
        out = await self._req(
            "POST", f"/v1/packages/{package_id}/valuation", tenant_id, json=valuation, idempotency_key=idempotency_key
        )
        return Package.model_validate(out)

    async def create_billing_invoice(
        self, tenant_id: str, package_id: str, billing: dict[str, Any], idempotency_key: str
    ) -> dict[str, Any]:
        return await self._req(
            "POST", "/v1/billing-invoices", tenant_id,
            json={"package_id": package_id, **billing}, idempotency_key=idempotency_key,
        )

    async def add_note(
        self, tenant_id: str, package_id: str, author: str, body: str, idempotency_key: str
    ) -> dict[str, Any]:
        return await self._req(
            "POST", f"/v1/packages/{package_id}/notes", tenant_id,
            json={"author": author, "body": body}, idempotency_key=idempotency_key,
        )

    async def create_prealert(self, tenant_id: str, data: dict[str, Any], idempotency_key: str) -> Prealert:
        out = await self._req("POST", "/v1/prealerts", tenant_id, json=data, idempotency_key=idempotency_key)
        return Prealert.model_validate(out)

    async def health(self) -> dict[str, Any]:
        try:
            resp = await self._client.get("/healthz")
            return {"adapter": self.name, "ok": resp.status_code == 200}
        except httpx.HTTPError as exc:
            return {"adapter": self.name, "ok": False, "error": str(exc)}

    async def aclose(self) -> None:
        await self._client.aclose()
