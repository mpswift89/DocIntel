"""Package lifecycle: Miami warehouse → flight → DR customs → branch → customer.

The agents (CargaMesh) own the Miami steps up to `ready_for_dispatch`. Staff can also do them by hand (manual
receiving + charge sheet). Every later step is a staff action in the macOS app, either per package or in bulk
through a manifest. All status changes go through `transition()`, which checks the graph below and writes a
tracking event the customer can see.
"""

from __future__ import annotations

from cargamesh_common.domain import PackageStatus as S
from fastapi import HTTPException
from sqlalchemy.orm import Session

from .db import PackageRow, now
from .models import TrackingEventRow

# Where a package may go next. The agents' Miami steps are listed so manual handling follows the same path.
TRANSITIONS: dict[str, set[str]] = {
    S.RECEIVED_MIA: {S.PREALERT_MATCHED, S.INVOICE_VERIFIED, S.CLASSIFIED, S.VALUED, S.ON_HOLD},
    S.PREALERT_MATCHED: {S.INVOICE_VERIFIED, S.CLASSIFIED, S.VALUED, S.ON_HOLD},
    S.INVOICE_VERIFIED: {S.CLASSIFIED, S.VALUED, S.ON_HOLD},
    S.CLASSIFIED: {S.VALUED, S.ON_HOLD},
    S.VALUED: {S.AWAITING_APPROVAL, S.BILLED, S.READY_FOR_DISPATCH, S.ON_HOLD},
    S.AWAITING_APPROVAL: {S.VALUED, S.READY_FOR_DISPATCH, S.ON_HOLD},
    S.BILLED: {S.READY_FOR_DISPATCH, S.ON_HOLD},
    S.READY_FOR_DISPATCH: {S.MANIFESTED, S.ON_HOLD},
    S.MANIFESTED: {S.READY_FOR_DISPATCH, S.IN_TRANSIT, S.ON_HOLD},  # back = removed from the manifest
    S.IN_TRANSIT: {S.ARRIVED_DR},
    S.ARRIVED_DR: {S.IN_CUSTOMS, S.CUSTOMS_RELEASED},
    S.IN_CUSTOMS: {S.CUSTOMS_RELEASED, S.ON_HOLD},
    S.CUSTOMS_RELEASED: {S.AT_BRANCH, S.OUT_FOR_DELIVERY},
    S.AT_BRANCH: {S.OUT_FOR_DELIVERY, S.DELIVERED, S.RETURNED},
    S.OUT_FOR_DELIVERY: {S.DELIVERED, S.AT_BRANCH},  # failed delivery attempt → back to branch
    S.DELIVERED: set(),
    S.RETURNED: set(),
    # leaving a hold: back into the Miami flow, or into the DR flow if it was held at customs
    S.ON_HOLD: {S.RECEIVED_MIA, S.VALUED, S.READY_FOR_DISPATCH, S.CUSTOMS_RELEASED, S.RETURNED},
}

# What the customer sees (es-DO) for each status
PUBLIC_TEXT: dict[str, str] = {
    S.RECEIVED_MIA: "Recibido en nuestro almacén de Miami",
    S.PREALERT_MATCHED: "Pre-alerta confirmada",
    S.INVOICE_VERIFIED: "Factura del suplidor verificada",
    S.CLASSIFIED: "Clasificado para aduanas",
    S.VALUED: "Valor aduanal calculado",
    S.AWAITING_APPROVAL: "En revisión",
    S.BILLED: "Cargos calculados",
    S.READY_FOR_DISPATCH: "Listo para enviar a República Dominicana",
    S.MANIFESTED: "Asignado a vuelo",
    S.IN_TRANSIT: "En tránsito hacia República Dominicana",
    S.ARRIVED_DR: "Llegó a República Dominicana",
    S.IN_CUSTOMS: "En proceso de aduanas (DGA)",
    S.CUSTOMS_RELEASED: "Liberado por aduanas",
    S.AT_BRANCH: "Disponible para retiro en sucursal",
    S.OUT_FOR_DELIVERY: "En ruta de entrega",
    S.DELIVERED: "Entregado",
    S.RETURNED: "Devuelto",
    S.ON_HOLD: "Retenido: contacte a servicio al cliente",
}

DR_STATUSES = {S.MANIFESTED, S.IN_TRANSIT, S.ARRIVED_DR, S.IN_CUSTOMS, S.CUSTOMS_RELEASED, S.AT_BRANCH,
               S.OUT_FOR_DELIVERY, S.DELIVERED, S.RETURNED}


def can_transition(current: str, target: str) -> bool:
    return target in TRANSITIONS.get(current, set())


def record_event(db: Session, pkg: PackageRow, status: str, *, actor: str, location: str = "",
                 description: str = "", public: bool = True) -> TrackingEventRow:
    ev = TrackingEventRow(tenant_id=pkg.tenant_id, package_id=pkg.id, status=status, location=location,
                          description=description or PUBLIC_TEXT.get(status, status), actor=actor, public=public)
    db.add(ev)
    return ev


def transition(db: Session, pkg: PackageRow, target: str, *, actor: str, location: str = "", note: str = "",
               force: bool = False) -> None:
    """Move a package to `target`, or raise 409 if the graph forbids it. `force` is for admins fixing data."""
    target = S(target)
    if pkg.status == target:
        return
    if not force and not can_transition(pkg.status, target):
        raise HTTPException(409, f"package {pkg.tracking}: cannot go from {pkg.status} to {target}")
    pkg.status = target
    if target != S.ON_HOLD:
        pkg.hold_reason = None
    if target == S.DELIVERED:
        pkg.delivered_at = now()
    record_event(db, pkg, target, actor=actor, location=location,
                 description=PUBLIC_TEXT.get(target, target) + (f" · {note}" if note else ""))
