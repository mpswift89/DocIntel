"""mcp-crm-write: the ONLY path for agents to mutate the courier CRM.

Guards, enforced here independently of whatever the calling agent believes:
1. Every write requires an idempotency key (retries never double-bill / double-hold).
2. Guarded actions (apply_valuation, create_billing_invoice) re-evaluate the shared guard policy; if it
   says a human must approve, a valid HITL approval token is required. Tokens are HMAC-signed and bound
   to (tenant, package, action, sha256(payload), expiry) — an edited payload invalidates the approval.
3. Blocking violations (prohibited goods, missing invoice above de minimis, non-positive totals) are
   refused even with an approval.
Rejections are returned as structured results (ok=false, code=...) so an LLM agent can self-correct.
"""

from __future__ import annotations

from typing import Any

from cargamesh_common.crm import BaseCRMAdapter, CRMError, build_crm_adapter
from cargamesh_common.domain import HoldReason, PackageStatus
from cargamesh_common.hitl import verify_token
from cargamesh_common.log import setup_logging
from cargamesh_common.mcpkit import build_http_app, serve
from cargamesh_common.policy import GUARDED_ACTIONS, guard_reasons
from cargamesh_common.rules import load_tariff_rules
from cargamesh_common.secrets import get_secret_provider
from cargamesh_common.settings import get_settings
from mcp.server import MCPServer
from starlette.requests import Request
from starlette.responses import JSONResponse

log = setup_logging("mcp-crm-write")


def _dump(obj: Any) -> Any:
    return obj.model_dump(mode="json") if obj is not None and hasattr(obj, "model_dump") else obj


def create_server(adapter: BaseCRMAdapter | None = None, signing_key: str | None = None) -> MCPServer:
    crm = adapter or build_crm_adapter()
    rules = load_tariff_rules()
    key = signing_key or get_secret_provider().get(get_settings().hitl_signing_key_secret)
    mcp = MCPServer(
        "mcp-crm-write",
        version="0.1.0",
        instructions=(
            "Guarded writes to a Dominican courier's CRM. Every call needs an idempotency_key (reuse the same key "
            "when retrying the same write). apply_valuation and create_billing_invoice may answer "
            "code='approval_required': stop and request human approval; never fabricate approval tokens."
        ),
    )

    def _bad_key(idempotency_key: str) -> dict[str, Any] | None:
        if not idempotency_key or len(idempotency_key) < 8:
            return {"ok": False, "code": "invalid_request", "error": "idempotency_key (>= 8 chars) is required"}
        return None

    async def _crm(call) -> dict[str, Any]:
        try:
            return {"ok": True, "result": _dump(await call)}
        except CRMError as exc:
            return {"ok": False, "code": "crm_error", "status": exc.status, "error": str(exc.detail)}

    def _guard(tenant_id: str, package_id: str, action: str, payload: dict[str, Any],
               approval_token: str | None) -> tuple[dict[str, Any] | None, str | None]:
        blocking, reasons = guard_reasons(action, payload, rules)
        if blocking:
            return {"ok": False, "code": "blocked", "errors": blocking}, None
        if not reasons:
            return None, None
        ok, detail, claims = verify_token(key, approval_token, tenant_id=tenant_id, package_id=package_id,
                                          action=action, payload=payload)
        if not ok:
            log.warning("approval required tenant=%s pkg=%s action=%s: %s", tenant_id, package_id, action, detail)
            return {"ok": False, "code": "approval_required", "reasons": reasons, "detail": detail}, None
        return None, claims.approval_id if claims else None

    @mcp.tool()
    async def register_package(
        tenant_id: str, idempotency_key: str, tracking: str, weight_lb: float, client_id: str | None = None,
        casillero: str | None = None, carrier: str | None = None, merchant: str = "", description: str = "",
        length_in: float | None = None, width_in: float | None = None, height_in: float | None = None,
        received_at: str | None = None,
    ) -> dict[str, Any]:
        """Create the CRM package record for a Miami warehouse receipt (idempotent per tracking number)."""
        if err := _bad_key(idempotency_key):
            return err
        data = {k: v for k, v in dict(tracking=tracking, weight_lb=weight_lb, client_id=client_id, casillero=casillero,
                                       carrier=carrier, merchant=merchant, description=description, length_in=length_in,
                                       width_in=width_in, height_in=height_in, received_at=received_at).items()
                if v is not None}
        return await _crm(crm.register_package(tenant_id, data, idempotency_key))

    @mcp.tool()
    async def set_package_hold(tenant_id: str, package_id: str, reason: str, note: str,
                               idempotency_key: str) -> dict[str, Any]:
        """Put a package on hold with a reason code and an operator-facing note."""
        if err := _bad_key(idempotency_key):
            return err
        if reason not in {r.value for r in HoldReason}:
            return {"ok": False, "code": "invalid_request", "error": f"unknown hold reason {reason}",
                    "allowed": [r.value for r in HoldReason]}
        return await _crm(crm.set_package_hold(tenant_id, package_id, reason, note, idempotency_key))

    @mcp.tool()
    async def mark_awaiting_approval(tenant_id: str, package_id: str, idempotency_key: str) -> dict[str, Any]:
        """Flag a package as waiting for a human reviewer (visible to the courier's ops team in the CRM)."""
        if err := _bad_key(idempotency_key):
            return err
        return await _crm(crm.update_package_status(tenant_id, package_id, PackageStatus.AWAITING_APPROVAL,
                                                    idempotency_key))

    @mcp.tool()
    async def apply_valuation(tenant_id: str, package_id: str, payload: dict[str, Any], idempotency_key: str,
                              approval_token: str | None = None) -> dict[str, Any]:
        """Write customs valuation (declared/invoice/customs value, categories, duties, review_reasons).
        GUARDED: may require an approval token minted by a human reviewer for exactly this payload."""
        if err := _bad_key(idempotency_key):
            return err
        rejection, approval_id = _guard(tenant_id, package_id, "apply_valuation", payload, approval_token)
        if rejection:
            return rejection
        return await _crm(crm.apply_valuation(tenant_id, package_id, {**payload, "approval_id": approval_id},
                                              idempotency_key))

    @mcp.tool()
    async def create_billing_invoice(tenant_id: str, package_id: str, payload: dict[str, Any], idempotency_key: str,
                                     approval_token: str | None = None) -> dict[str, Any]:
        """Issue the courier invoice (with NCF) and release the package for dispatch.
        GUARDED: totals above the approval threshold or restricted goods require an approval token."""
        if err := _bad_key(idempotency_key):
            return err
        rejection, approval_id = _guard(tenant_id, package_id, "create_billing_invoice", payload, approval_token)
        if rejection:
            return rejection
        return await _crm(crm.create_billing_invoice(tenant_id, package_id, {**payload, "approval_id": approval_id},
                                                     idempotency_key))

    @mcp.tool()
    async def add_package_note(tenant_id: str, package_id: str, body: str, idempotency_key: str,
                               author: str = "cargamesh-agent") -> dict[str, Any]:
        """Attach a note (e.g. drafted client notification, reviewer rationale) to a package."""
        if err := _bad_key(idempotency_key):
            return err
        return await _crm(crm.add_note(tenant_id, package_id, author, body, idempotency_key))

    @mcp.tool()
    async def get_write_policy() -> dict[str, Any]:
        """Which actions are guarded and the thresholds that trigger human approval."""
        return {"guarded_actions": list(GUARDED_ACTIONS),
                "billing_approval_threshold_usd": rules.billing_approval_threshold_usd,
                "value_deviation_pct": rules.value_deviation_pct,
                "value_deviation_min_usd": rules.value_deviation_min_usd,
                "token": "HMAC-SHA256 over (tenant, package, action, sha256(payload), exp)"}

    @mcp.custom_route("/healthz", methods=["GET"])
    async def healthz(_: Request) -> JSONResponse:
        return JSONResponse({"ok": True, "service": "mcp-crm-write", "crm": await crm.health()})

    return mcp


def run() -> None:
    serve(build_http_app(create_server()), 8102)


if __name__ == "__main__":
    run()
