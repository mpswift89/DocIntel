from __future__ import annotations

from cargamesh_common.carriers import detect_carrier, normalize_tracking
from cargamesh_common.domain import HoldReason, PackageStatus

from ..engine.graph import AgentResult, NodeContext
from ..engine.state import Hold, RunState


class IntakeAgent:
    name = "intake"
    label = "Warehouse intake"
    description = "Validates the Miami scan, detects the carrier, resolves the casillero and registers the package."

    async def run(self, state: RunState, ctx: NodeContext) -> AgentResult:
        scan = state.scan
        scan.tracking = normalize_tracking(scan.tracking)
        state.carrier = detect_carrier(scan.tracking) if scan.tracking else None
        if not scan.tracking or scan.weight_lb <= 0 or scan.weight_lb > 1000:
            state.hold = Hold(reason=HoldReason.INVALID_SCAN, note=f"invalid scan (tracking={scan.tracking!r}, weight={scan.weight_lb})")
            return AgentResult("hold", "Invalid warehouse scan", "hold", {"weight_lb": scan.weight_lb})

        resolved = await ctx.tool("crm_read", "resolve_consignee",
                                  {"tenant_id": state.tenant_id, "consignee_label": scan.consignee_label})
        client = resolved.get("client") if resolved.get("resolved") else None
        state.client = client
        reg = await ctx.tool("crm_write", "register_package", {
            "tenant_id": state.tenant_id, "idempotency_key": ctx.idem("register"), "tracking": scan.tracking,
            "weight_lb": scan.weight_lb, "carrier": state.carrier, "merchant": scan.merchant,
            "description": scan.description, "length_in": scan.length_in, "width_in": scan.width_in,
            "height_in": scan.height_in, "received_at": scan.received_at.isoformat(),
            "client_id": client["id"] if client else None, "casillero": client["casillero"] if client else None,
        })
        if not reg.get("ok"):
            raise RuntimeError(f"register_package failed: {reg}")
        pkg = reg["result"]
        state.package_id = pkg["id"]
        if pkg["status"] in (PackageStatus.BILLED, PackageStatus.READY_FOR_DISPATCH):
            state.outcome = "duplicate_scan"
            return AgentResult(None, f"Duplicate scan: {scan.tracking} already {pkg['status']}", output={"package_id": pkg["id"]})
        out = {"carrier": state.carrier, "package_id": pkg["id"], "casillero": resolved.get("casillero")}
        if client is None:
            names = ", ".join(f"{c['casillero']} {c['name']}" for c in resolved.get("candidates", [])[:3])
            state.hold = Hold(reason=HoldReason.UNIDENTIFIED_CONSIGNEE,
                              note=f"{resolved.get('reason', 'unresolved')}; label='{scan.consignee_label}'"
                                   + (f"; possible: {names}" if names else ""))
            return AgentResult("hold", f"Consignee not identified ({resolved.get('reason')})", "hold", out)
        return AgentResult("prealert_match", f"{state.carrier.upper()} {scan.tracking} → {client['casillero']} {client['name']}",
                           output=out)


class PrealertMatchAgent:
    name = "prealert_match"
    label = "Pre-alert match"
    description = "Matches the package to the client's pre-alerta (declared value + invoice)."

    async def run(self, state: RunState, ctx: NodeContext) -> AgentResult:
        res = await ctx.tool("crm_read", "find_prealert", {"tenant_id": state.tenant_id, "tracking": state.scan.tracking})
        pa = res.get("prealert") if res.get("found") else None
        if pa and state.client and pa["client_id"] != state.client["id"]:
            state.flags.append("prealert_client_mismatch")
            return AgentResult("invoice_verify", "Pre-alert belongs to a different client — ignored",
                               output={"prealert_client": pa["client_id"]})
        state.prealert = pa
        if not pa:
            return AgentResult("invoice_verify", "No pre-alert on file", output={"found": False})
        state.declared_value_usd = pa.get("declared_value_usd")
        return AgentResult("invoice_verify",
                           f"Pre-alert found: {pa.get('merchant') or 'merchant n/a'}, declared ${pa.get('declared_value_usd') or 0:,.2f}"
                           + (", invoice attached" if pa.get("invoice_text") else ", no invoice"),
                           output={"found": True, "declared_value_usd": pa.get("declared_value_usd"),
                                   "has_invoice": bool(pa.get("invoice_text"))})
