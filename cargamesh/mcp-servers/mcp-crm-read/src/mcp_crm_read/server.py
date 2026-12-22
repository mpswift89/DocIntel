"""mcp-crm-read: read-only courier CRM queries. Every tool goes through BaseCRMAdapter, so the same
server works against the local crm-api simulator or any cloud CRM described by a generic mapping."""

from __future__ import annotations

import functools
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from cargamesh_common.carriers import extract_casillero, normalize_tracking
from cargamesh_common.crm import BaseCRMAdapter, CRMError, build_crm_adapter
from cargamesh_common.log import setup_logging
from cargamesh_common.mcpkit import build_http_app, serve
from mcp.server import MCPServer
from starlette.requests import Request
from starlette.responses import JSONResponse

log = setup_logging("mcp-crm-read")


def _dump(obj: Any) -> Any:
    return obj.model_dump(mode="json") if obj is not None and hasattr(obj, "model_dump") else obj


def safe(fn: Callable[..., Awaitable[dict[str, Any]]]) -> Callable[..., Awaitable[dict[str, Any]]]:
    """Report CRM failures as structured tool results the calling agent can reason about."""

    @functools.wraps(fn)
    async def wrapper(*args: Any, **kwargs: Any) -> dict[str, Any]:
        try:
            return await fn(*args, **kwargs)
        except CRMError as exc:
            return {"ok": False, "code": "crm_error", "status": exc.status, "error": str(exc.detail)}

    return wrapper


def create_server(adapter: BaseCRMAdapter | None = None) -> MCPServer:
    crm = adapter or build_crm_adapter()
    mcp = MCPServer(
        "mcp-crm-read",
        version="0.1.0",
        instructions=(
            "Read-only access to a Dominican courier's CRM: tenants, clients (casilleros), pre-alertas, packages, "
            "rate cards and operational stats. Every tool is scoped by tenant_id. Never infer a client from a "
            "name alone when a casillero is missing — report candidates instead."
        ),
    )

    @mcp.tool()
    @safe
    async def get_tenant(tenant_id: str) -> dict[str, Any]:
        """Courier tenant profile (name, city, casillero prefix, NCF prefix)."""
        t = await crm.get_tenant(tenant_id)
        return {"found": t is not None, "tenant": _dump(t)}

    @mcp.tool()
    @safe
    async def resolve_consignee(tenant_id: str, consignee_label: str) -> dict[str, Any]:
        """Extract the casillero (mailbox id, e.g. RA-10234) from a messy warehouse label and resolve the
        client. If no casillero is present, returns name-based candidates WITHOUT assigning one."""
        tenant = await crm.get_tenant(tenant_id)
        if tenant is None:
            return {"resolved": False, "reason": "unknown tenant"}
        casillero = extract_casillero(consignee_label, [tenant.casillero_prefix])
        if casillero:
            client = await crm.get_client_by_casillero(tenant_id, casillero)
            if client:
                return {"resolved": True, "casillero": casillero, "client": _dump(client), "method": "casillero"}
            return {"resolved": False, "casillero": casillero, "reason": "casillero not found", "candidates": []}
        name = " ".join(w for w in consignee_label.split("/")[0].split() if w.isalpha())[:40]
        candidates = await crm.search_clients(tenant_id, name.split()[-1] if name else "", limit=5) if name else []
        return {"resolved": False, "casillero": None, "reason": "no casillero on label",
                "candidates": [_dump(c) for c in candidates]}

    @mcp.tool()
    @safe
    async def get_client_by_casillero(tenant_id: str, casillero: str) -> dict[str, Any]:
        """Look up a client by casillero (e.g. 'RA-10234')."""
        c = await crm.get_client_by_casillero(tenant_id, casillero.upper())
        return {"found": c is not None, "client": _dump(c)}

    @mcp.tool()
    @safe
    async def search_clients(tenant_id: str, query: str, limit: int = 10) -> dict[str, Any]:
        """Search clients by name, e-mail or casillero fragment."""
        return {"items": [_dump(c) for c in await crm.search_clients(tenant_id, query, limit)]}

    @mcp.tool()
    @safe
    async def find_prealert(tenant_id: str, tracking: str) -> dict[str, Any]:
        """Find the client's pre-alerta for a tracking number (includes declared value and invoice text)."""
        p = await crm.find_prealert(tenant_id, normalize_tracking(tracking))
        return {"found": p is not None, "prealert": _dump(p)}

    @mcp.tool()
    @safe
    async def get_package(tenant_id: str, package_id: str | None = None, tracking: str | None = None) -> dict[str, Any]:
        """Fetch one package by id or tracking number."""
        if package_id:
            p = await crm.get_package(tenant_id, package_id)
        elif tracking:
            p = await crm.get_package_by_tracking(tenant_id, normalize_tracking(tracking))
        else:
            return {"found": False, "error": "package_id or tracking required"}
        return {"found": p is not None, "package": _dump(p)}

    @mcp.tool()
    @safe
    async def list_packages(
        tenant_id: str, status: str | None = None, client_id: str | None = None, query: str | None = None,
        limit: int = 25,
    ) -> dict[str, Any]:
        """List packages (newest activity first). status accepts a comma-separated list, e.g.
        'on_hold,awaiting_approval'."""
        items = await crm.list_packages(tenant_id, status=status, client_id=client_id, q=query, limit=min(limit, 200))
        return {"count": len(items), "items": [_dump(p) for p in items]}

    @mcp.tool()
    @safe
    async def find_related_shipments(
        tenant_id: str, client_id: str, window_hours: int = 72, merchant: str | None = None,
        exclude_tracking: str | None = None,
    ) -> dict[str, Any]:
        """Packages for the same client received within the window (optionally same merchant), each with its
        best-known value (customs > invoice > declared > pre-alert declared). Used to detect split shipments
        ('fraccionamiento') that dodge the de minimis threshold."""
        since = datetime.now(UTC) - timedelta(hours=window_hours)
        pkgs = await crm.find_related_packages(tenant_id, client_id, since, normalize_tracking(exclude_tracking or ""))
        out = []
        for p in pkgs:
            if merchant and p.merchant and p.merchant.lower() != merchant.lower():
                continue
            value = p.customs_value_usd or p.invoice_value_usd or p.declared_value_usd
            source = "package"
            if value is None:
                pa = await crm.find_prealert(tenant_id, p.tracking)
                value, source = (pa.declared_value_usd if pa else None), "prealert"
            out.append({"package_id": p.id, "tracking": p.tracking, "merchant": p.merchant, "status": p.status,
                        "received_at": p.received_at.isoformat(), "value_usd": value, "value_source": source})
        total = round(sum(o["value_usd"] or 0 for o in out), 2)
        return {"count": len(out), "total_value_usd": total, "items": out, "window_hours": window_hours}

    @mcp.tool()
    @safe
    async def get_rate_card(tenant_id: str) -> dict[str, Any]:
        """The courier's current rate card as stored in its CRM."""
        card = await crm.get_rate_card(tenant_id)
        return {"found": card is not None, "rate_card": _dump(card)}

    @mcp.tool()
    @safe
    async def get_ops_stats(tenant_id: str) -> dict[str, Any]:
        """Operational counters: packages by status, holds by reason, last-24h receipts and billing."""
        return await crm.get_stats(tenant_id)

    @mcp.custom_route("/healthz", methods=["GET"])
    async def healthz(_: Request) -> JSONResponse:
        return JSONResponse({"ok": True, "service": "mcp-crm-read", "crm": await crm.health()})

    return mcp


def run() -> None:
    serve(build_http_app(create_server()), 8101)


if __name__ == "__main__":
    run()
