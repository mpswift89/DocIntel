"""Config-driven adapter for any REST/JSON cloud CRM.

A YAML mapping (CRM_MAPPING_FILE) declares, per BaseCRMAdapter operation, the HTTP method, path,
query, body template and where the result lives, plus per-entity field mappings from the vendor's
JSON shape to CargaMesh's domain model. Onboarding a new courier CRM = writing one YAML file.

Template rules:
  "{name}"        -> string interpolation from the call context
  "$name.path"    -> raw value lookup (keeps numbers/objects; None drops a query param)
  result: "items.0" -> dotted path into the response JSON
"""

from __future__ import annotations

import os
import re
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx
import yaml

from ..domain import Client, Package, Prealert, RateCard, Tenant
from .base import BaseCRMAdapter, CRMError

_MODELS = {"tenant": Tenant, "client": Client, "prealert": Prealert, "package": Package, "rate_card": RateCard}
_ENV = re.compile(r"\$\{([A-Z0-9_]+)(?::-([^}]*))?\}")


def dig(obj: Any, path: str | None) -> Any:
    if not path:
        return obj
    for part in path.split("."):
        if obj is None:
            return None
        if isinstance(obj, list):
            idx = int(part)
            obj = obj[idx] if -len(obj) <= idx < len(obj) else None
        elif isinstance(obj, dict):
            obj = obj.get(part)
        else:
            return None
    return obj


def render(template: Any, ctx: dict[str, Any]) -> Any:
    if isinstance(template, dict):
        return {k: render(v, ctx) for k, v in template.items()}
    if isinstance(template, list):
        return [render(v, ctx) for v in template]
    if isinstance(template, str):
        if template.startswith("$"):
            return dig(ctx, template[1:])
        return template.format_map({k: ("" if v is None else v) for k, v in ctx.items()})
    return template


def _expand_env(text: str) -> str:
    return _ENV.sub(lambda m: os.environ.get(m.group(1), m.group(2) or ""), text)


class GenericRestCRMAdapter(BaseCRMAdapter):
    name = "generic_rest_crm"

    def __init__(
        self,
        mapping: dict[str, Any] | str | Path,
        api_key: str = "",
        *,
        base_url: str | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        if not isinstance(mapping, dict):
            mapping = yaml.safe_load(_expand_env(Path(mapping).read_text("utf-8")))
        self.mapping = mapping
        self.vendor = mapping.get("name", "generic")
        auth = mapping.get("auth", {"type": "none"})
        headers: dict[str, str] = dict(mapping.get("headers", {}))
        if auth.get("type") == "bearer":
            headers[auth.get("header", "Authorization")] = f"Bearer {api_key}"
        elif auth.get("type") == "header":
            headers[auth["header"]] = api_key
        self._client = httpx.AsyncClient(
            base_url=(mapping.get("base_url") or base_url or "").rstrip("/"),
            headers=headers,
            transport=transport,
            timeout=float(mapping.get("timeout_s", 15)),
        )

    # ------------------------------------------------------------------ core
    def _to_domain(self, entity: str, raw: dict[str, Any]) -> Any:
        fields = self.mapping.get("entities", {}).get(entity)
        data = raw if not fields else {k: dig(raw, src) for k, src in fields.items()}
        data = {k: v for k, v in data.items() if v is not None}
        return _MODELS[entity].model_validate(data)

    async def _op(self, op: str, ctx: dict[str, Any], idempotency_key: str | None = None) -> Any:
        spec = self.mapping["operations"].get(op)
        if spec is None:
            raise NotImplementedError(f"mapping '{self.vendor}' does not define operation '{op}'")
        tenant_cfg = self.mapping.get("tenant", {})
        headers: dict[str, str] = {}
        params = {k: v for k, v in (render(spec.get("query", {}), ctx) or {}).items() if v not in (None, "")}
        if "header" in tenant_cfg:
            headers[tenant_cfg["header"]] = ctx["tenant_id"]
        if "query" in tenant_cfg:
            params[tenant_cfg["query"]] = ctx["tenant_id"]
        if idempotency_key and self.mapping.get("idempotency_header"):
            headers[self.mapping["idempotency_header"]] = idempotency_key
        body = render(spec["body"], ctx) if "body" in spec else None
        resp = await self._client.request(
            spec.get("method", "GET"), render(spec["path"], ctx), params=params, json=body, headers=headers
        )
        if resp.status_code == 404 and spec.get("not_found_ok"):
            return None
        if resp.status_code >= 400:
            raise CRMError(resp.status_code, resp.text[:500])
        result = dig(resp.json(), spec.get("result"))
        entity = spec.get("entity")
        if entity is None or result is None:
            return result
        if spec.get("many"):
            return [self._to_domain(entity, r) for r in result]
        return self._to_domain(entity, result)

    # ---------------------------------------------------------------- reads
    async def get_tenant(self, tenant_id: str) -> Tenant | None:
        return await self._op("get_tenant", {"tenant_id": tenant_id})

    async def get_client_by_casillero(self, tenant_id: str, casillero: str) -> Client | None:
        return await self._op("get_client_by_casillero", {"tenant_id": tenant_id, "casillero": casillero})

    async def get_client(self, tenant_id: str, client_id: str) -> Client | None:
        return await self._op("get_client", {"tenant_id": tenant_id, "client_id": client_id})

    async def search_clients(self, tenant_id: str, q: str, limit: int = 10) -> list[Client]:
        return await self._op("search_clients", {"tenant_id": tenant_id, "q": q, "limit": limit}) or []

    async def find_prealert(self, tenant_id: str, tracking: str) -> Prealert | None:
        return await self._op("find_prealert", {"tenant_id": tenant_id, "tracking": tracking})

    async def list_prealerts(self, tenant_id: str, client_id: str, limit: int = 20) -> list[Prealert]:
        return await self._op("list_prealerts", {"tenant_id": tenant_id, "client_id": client_id, "limit": limit}) or []

    async def get_package(self, tenant_id: str, package_id: str) -> Package | None:
        return await self._op("get_package", {"tenant_id": tenant_id, "package_id": package_id})

    async def get_package_by_tracking(self, tenant_id: str, tracking: str) -> Package | None:
        return await self._op("get_package_by_tracking", {"tenant_id": tenant_id, "tracking": tracking})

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
        ctx = {
            "tenant_id": tenant_id, "status": status, "client_id": client_id, "q": q,
            "received_since": received_since.isoformat() if received_since else None,
            "limit": limit, "offset": offset,
        }
        return await self._op("list_packages", ctx) or []

    async def get_rate_card(self, tenant_id: str) -> RateCard | None:
        return await self._op("get_rate_card", {"tenant_id": tenant_id})

    async def get_stats(self, tenant_id: str) -> dict[str, Any]:
        try:
            return await self._op("get_stats", {"tenant_id": tenant_id}) or {}
        except NotImplementedError:
            return {}

    # ---------------------------------------------------------------- writes
    async def register_package(self, tenant_id: str, data: dict[str, Any], idempotency_key: str) -> Package:
        return await self._op("register_package", {"tenant_id": tenant_id, "data": data}, idempotency_key)

    async def set_package_hold(self, tenant_id: str, package_id: str, reason: str, note: str, idempotency_key: str) -> Package:
        ctx = {"tenant_id": tenant_id, "package_id": package_id, "reason": reason, "note": note}
        return await self._op("set_package_hold", ctx, idempotency_key)

    async def update_package_status(self, tenant_id: str, package_id: str, status: str, idempotency_key: str) -> Package:
        ctx = {"tenant_id": tenant_id, "package_id": package_id, "status": status}
        return await self._op("update_package_status", ctx, idempotency_key)

    async def apply_valuation(self, tenant_id: str, package_id: str, valuation: dict[str, Any], idempotency_key: str) -> Package:
        ctx = {"tenant_id": tenant_id, "package_id": package_id, "valuation": valuation}
        return await self._op("apply_valuation", ctx, idempotency_key)

    async def create_billing_invoice(
        self, tenant_id: str, package_id: str, billing: dict[str, Any], idempotency_key: str
    ) -> dict[str, Any]:
        ctx = {"tenant_id": tenant_id, "package_id": package_id, "billing": billing}
        return await self._op("create_billing_invoice", ctx, idempotency_key)

    async def add_note(self, tenant_id: str, package_id: str, author: str, body: str, idempotency_key: str) -> dict[str, Any]:
        ctx = {"tenant_id": tenant_id, "package_id": package_id, "author": author, "body": body}
        return await self._op("add_note", ctx, idempotency_key)

    async def create_prealert(self, tenant_id: str, data: dict[str, Any], idempotency_key: str) -> Prealert:
        return await self._op("create_prealert", {"tenant_id": tenant_id, "data": data}, idempotency_key)

    async def health(self) -> dict[str, Any]:
        path = self.mapping.get("health_path")
        if not path:
            return {"adapter": self.name, "vendor": self.vendor, "ok": True}
        try:
            resp = await self._client.get(path)
            return {"adapter": self.name, "vendor": self.vendor, "ok": resp.status_code < 400}
        except httpx.HTTPError as exc:
            return {"adapter": self.name, "vendor": self.vendor, "ok": False, "error": str(exc)}

    async def aclose(self) -> None:
        await self._client.aclose()
