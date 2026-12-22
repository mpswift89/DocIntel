from __future__ import annotations

from typing import Any

from cargamesh_common.domain import BillingQuote, ClassifiedItem, DutyQuote, ParsedInvoice, WarehouseScan
from pydantic import BaseModel, Field


class Hold(BaseModel):
    reason: str
    note: str = ""


class Approval(BaseModel):
    approval_id: str
    decision: str  # approve | reject
    approver: str
    comment: str = ""
    customs_value_override_usd: float | None = None


class RunState(BaseModel):
    """Everything the agents know about one package, checkpointed after every node."""

    run_id: str
    tenant_id: str
    batch_id: str | None = None
    scan: WarehouseScan
    carrier: str | None = None
    client: dict[str, Any] | None = None
    package_id: str | None = None
    prealert: dict[str, Any] | None = None
    invoice: ParsedInvoice | None = None
    declared_value_usd: float | None = None
    invoice_value_usd: float | None = None
    customs_value_usd: float | None = None
    value_source: str | None = None  # invoice | declared | reviewer_override
    items: list[ClassifiedItem] = Field(default_factory=list)
    review_reasons: list[str] = Field(default_factory=list)
    review_notes: list[str] = Field(default_factory=list)
    duties: DutyQuote | None = None
    billing: BillingQuote | None = None
    hold: Hold | None = None
    approval: Approval | None = None
    approval_tokens: dict[str, str] = Field(default_factory=dict)
    commit_plan: dict[str, Any] | None = None
    billing_invoice: dict[str, Any] | None = None
    notification: str | None = None
    outcome: str | None = None
    flags: list[str] = Field(default_factory=list)

    def add_review(self, reason: str, note: str) -> None:
        if reason not in self.review_reasons:
            self.review_reasons.append(reason)
            self.review_notes.append(note)
