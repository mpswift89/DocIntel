"""The extraction field catalogue: the single source of truth.

The LLM JSON schema, the prompt's field list, normalization, grounding, the API
response and the evaluation all read this tuple. To add a field, add a FieldSpec
here (and, if it takes part in arithmetic, a rule in verify/arithmetic.py).
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class FieldKind(StrEnum):
    TEXT = "text"
    MONEY = "money"
    DATE = "date"
    CURRENCY = "currency"
    PERCENT = "percent"


@dataclass(frozen=True)
class FieldSpec:
    name: str
    kind: FieldKind
    description: str


FIELD_SPECS: tuple[FieldSpec, ...] = (
    FieldSpec("vendor_name", FieldKind.TEXT, "The business issuing the document (the seller), not the customer."),
    FieldSpec(
        "customer_name",
        FieldKind.TEXT,
        "The bill-to or sold-to party. A ticket may print it without a label: the person or company above the "
        "CEDULA or RNC of the customer. Not the cashier (CAJERO), and not the branch, sector or city of the vendor, "
        "which is printed right under the name of the vendor.",
    ),
    FieldSpec(
        "invoice_number",
        FieldKind.TEXT,
        "The invoice or receipt number / identifier. On Dominican documents this is the number next to FACTURA or "
        "RECIBO, not the NCF or e-NCF (B or E followed by digits) and not a customer code or tracking number.",
    ),
    FieldSpec("invoice_date", FieldKind.DATE, "The issue date of the document."),
    FieldSpec(
        "due_date",
        FieldKind.DATE,
        "The payment due date. The expiry date of a fiscal number (VALIDA HASTA, VENCIMIENTO DE SECUENCIA) is not a "
        "due date, and neither are payment terms without a date (NET 30, CREDITO 15 DIAS).",
    ),
    FieldSpec(
        "currency",
        FieldKind.CURRENCY,
        "The currency as printed: a symbol or code such as $, USD, €, EUR, RD$, DOP.",
    ),
    FieldSpec("subtotal", FieldKind.MONEY, "The sum of the line items before discount, shipping and tax."),
    FieldSpec("discount", FieldKind.MONEY, "A discount amount applied to the subtotal."),
    FieldSpec(
        "shipping",
        FieldKind.MONEY,
        "Shipping, freight or delivery charges added to the subtotal in the totals block. A freight row in the item "
        "list (FLETE) is a line item, not this field.",
    ),
    FieldSpec(
        "tax_rate",
        FieldKind.PERCENT,
        "The tax rate percentage as printed, e.g. 8.25%. Sales tax, VAT, IVA and ITBIS all count as tax.",
    ),
    FieldSpec("tax_amount", FieldKind.MONEY, "The tax amount (sales tax, VAT, IVA, ITBIS)."),
    FieldSpec("total", FieldKind.MONEY, "The final amount due or paid (grand total, including tax)."),
)

FIELD_NAMES: tuple[str, ...] = tuple(s.name for s in FIELD_SPECS)
SPEC_BY_NAME: dict[str, FieldSpec] = {s.name: s for s in FIELD_SPECS}
MONEY_FIELDS: tuple[str, ...] = tuple(s.name for s in FIELD_SPECS if s.kind is FieldKind.MONEY)
