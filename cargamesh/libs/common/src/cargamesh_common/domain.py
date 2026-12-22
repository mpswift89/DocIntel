"""Domain model shared by the CRM API, MCP servers and the orchestrator."""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, Field


def utcnow() -> datetime:
    return datetime.now(UTC)


class PackageStatus(StrEnum):
    RECEIVED_MIA = "received_mia"  # scanned at the Miami warehouse
    PREALERT_MATCHED = "prealert_matched"
    INVOICE_VERIFIED = "invoice_verified"
    CLASSIFIED = "classified"
    VALUED = "valued"
    AWAITING_APPROVAL = "awaiting_approval"
    BILLED = "billed"
    READY_FOR_DISPATCH = "ready_for_dispatch"  # charges settled in Miami; the agents' pipeline ends here
    ON_HOLD = "on_hold"
    # --- CRM lifecycle after the Miami warehouse (see services/crm-api/src/crm_api/lifecycle.py)
    MANIFESTED = "manifested"  # assigned to a flight manifest (master AWB)
    IN_TRANSIT = "in_transit"  # flight departed MIA
    ARRIVED_DR = "arrived_dr"  # landed in RD (SDQ / STI / PUJ)
    IN_CUSTOMS = "in_customs"  # under DGA inspection / clearance
    CUSTOMS_RELEASED = "customs_released"
    AT_BRANCH = "at_branch"  # ready for pickup at the customer's branch
    OUT_FOR_DELIVERY = "out_for_delivery"
    DELIVERED = "delivered"
    RETURNED = "returned"  # returned to sender / abandoned


class HoldReason(StrEnum):
    UNIDENTIFIED_CONSIGNEE = "unidentified_consignee"  # no casillero match
    NO_INVOICE = "no_invoice"  # value above de minimis and no invoice on file
    INVOICE_UNREADABLE = "invoice_unreadable"
    PROHIBITED_ITEM = "prohibited_item"
    REJECTED_BY_REVIEWER = "rejected_by_reviewer"
    INVALID_SCAN = "invalid_scan"


class ReviewReason(StrEnum):
    """Why a run needs a human-in-the-loop approval before it can write to the CRM."""

    VALUE_DISCREPANCY = "value_discrepancy"  # invoice vs pre-alert declared value
    RESTRICTED_ITEM = "restricted_item"  # permit-gated category (meds, batteries...)
    COMMERCIAL_QUANTITY = "commercial_quantity"
    SPLIT_SHIPMENT = "split_shipment_suspected"  # "fraccionamiento" to dodge de minimis
    LOW_CLASSIFICATION_CONFIDENCE = "low_classification_confidence"
    HIGH_VALUE_BILL = "high_value_bill"
    LOW_INVOICE_CONFIDENCE = "low_invoice_confidence"
    VALUE_OVERRIDE = "value_override"  # a human edited the customs value
    NO_INVOICE_DECLARED_ONLY = "no_invoice_declared_only"


class Restriction(StrEnum):
    NONE = "none"
    RESTRICTED = "restricted"
    PROHIBITED = "prohibited"


# --------------------------------------------------------------------------- CRM records


class Tenant(BaseModel):
    id: str
    name: str
    city: str = ""
    casillero_prefix: str
    ncf_prefix: str = "B02"
    active: bool = True


class Client(BaseModel):
    id: str
    tenant_id: str
    casillero: str
    name: str
    email: str = ""
    phone: str = ""
    cedula: str = ""
    tier: Literal["standard", "premium", "business"] = "standard"


class Prealert(BaseModel):
    id: str
    tenant_id: str
    client_id: str
    tracking: str
    merchant: str = ""
    declared_value_usd: float | None = None
    description: str = ""
    invoice_text: str | None = None
    created_at: datetime = Field(default_factory=utcnow)


class WarehouseScan(BaseModel):
    """What the Miami warehouse scanner produces for each inbound package."""

    tenant_id: str
    tracking: str
    weight_lb: float
    length_in: float | None = None
    width_in: float | None = None
    height_in: float | None = None
    consignee_label: str = ""  # e.g. "RA-10234 MARIA PEREZ / 8400 NW 25 ST MIAMI"
    description: str = ""  # free text from the shipping label / warehouse clerk
    merchant: str = ""
    received_at: datetime = Field(default_factory=utcnow)


class Package(BaseModel):
    id: str
    tenant_id: str
    tracking: str
    carrier: str = "unknown"
    client_id: str | None = None
    casillero: str | None = None
    status: PackageStatus = PackageStatus.RECEIVED_MIA
    hold_reason: str | None = None
    merchant: str = ""
    description: str = ""
    weight_lb: float = 0
    billable_lb: float | None = None
    declared_value_usd: float | None = None
    invoice_value_usd: float | None = None
    customs_value_usd: float | None = None
    duties_usd: float | None = None
    billing_total_usd: float | None = None
    billing_invoice_id: str | None = None
    categories: list[str] = Field(default_factory=list)
    received_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)


class RateCard(BaseModel):
    tenant_id: str
    rate_per_lb: float
    min_lb: float = 1.0
    volumetric_divisor: float = 166.0
    fuel_pct: float = 0.0
    handling_fee_usd: float = 0.0
    insurance_pct: float = 0.0
    insurance_min_value_usd: float = 100.0
    service_itbis_pct: float = 0.18
    fx_dop_per_usd: float = 60.5


# --------------------------------------------------------------------------- tariff rules


class TariffCategory(BaseModel):
    id: str
    name_es: str
    name_en: str
    hs_code: str
    arancel: float  # import duty (gravamen) as a fraction
    isc: float = 0.0  # selective consumption tax (ISC)
    itbis_exempt: bool = False
    restriction: Restriction = Restriction.NONE
    restriction_note: str = ""
    keywords: list[str] = Field(default_factory=list)


class TariffRuleSet(BaseModel):
    version: str
    disclaimer: str
    de_minimis_usd: float = 200.0
    itbis_rate: float = 0.18
    commercial_qty_threshold: int = 6
    commercial_value_threshold_usd: float = 2000.0
    split_window_hours: int = 72
    billing_approval_threshold_usd: float = 500.0
    value_deviation_pct: float = 0.10
    value_deviation_min_usd: float = 10.0
    low_confidence_threshold: float = 0.55
    fx_to_usd: dict[str, float] = Field(default_factory=lambda: {"USD": 1.0})
    categories: dict[str, TariffCategory]

    def category(self, category_id: str) -> TariffCategory:
        return self.categories.get(category_id) or self.categories["general"]


# --------------------------------------------------------------------------- pipeline values


class InvoiceLine(BaseModel):
    description: str
    qty: int = 1
    unit_price: float | None = None
    line_total: float


class ParsedInvoice(BaseModel):
    merchant: str = ""
    invoice_no: str = ""
    currency: str = "USD"
    fx_to_usd: float = 1.0
    lines: list[InvoiceLine] = Field(default_factory=list)
    subtotal: float | None = None
    discount: float = 0.0
    tax: float = 0.0
    shipping: float = 0.0
    total: float | None = None
    customs_value_usd: float | None = None  # transaction value of goods, USD, excl. US tax & shipping
    confidence: float = 0.0
    warnings: list[str] = Field(default_factory=list)
    parser: str = "rules"


class ClassifiedItem(BaseModel):
    description: str
    qty: int = 1
    value_usd: float
    category: str
    hs_code: str
    arancel: float
    isc: float = 0.0
    itbis_exempt: bool = False
    restriction: Restriction = Restriction.NONE
    restriction_note: str = ""
    confidence: float = 1.0
    evidence: list[str] = Field(default_factory=list)


class DutyLine(BaseModel):
    description: str
    category: str
    taxable_base_usd: float
    arancel_usd: float
    isc_usd: float
    itbis_usd: float


class DutyQuote(BaseModel):
    customs_value_usd: float
    freight_usd: float
    de_minimis_applied: bool
    arancel_usd: float = 0.0
    isc_usd: float = 0.0
    itbis_usd: float = 0.0
    total_duties_usd: float = 0.0
    lines: list[DutyLine] = Field(default_factory=list)
    rules_version: str = ""


class BillingQuote(BaseModel):
    actual_lb: float
    volumetric_lb: float
    billable_lb: float
    freight_usd: float
    fuel_usd: float
    handling_usd: float
    insurance_usd: float
    service_itbis_usd: float
    duties_usd: float
    total_usd: float
    total_dop: float
    fx_dop_per_usd: float


class ApprovalDecision(BaseModel):
    decision: Literal["approve", "reject"]
    approver: str = "ops-reviewer"
    comment: str = ""
    customs_value_override_usd: float | None = None


class AgentEvent(BaseModel):
    """Everything streamed to the dashboard (SSE / WebSocket) and exported to the bus."""

    type: str
    tenant_id: str
    run_id: str | None = None
    batch_id: str | None = None
    node: str | None = None
    ts: datetime = Field(default_factory=utcnow)
    data: dict[str, Any] = Field(default_factory=dict)
