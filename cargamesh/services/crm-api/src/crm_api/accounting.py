"""Accounting reports and DGII "Formatos de Envío de Datos" (606 / 607 / 608).

TXT layout (Norma General 07-2018, Anexos A–C): pipe-delimited; header `CODE|RNC|AAAAMM|count` (count excludes the
header); dates AAAAMMDD; amounts with a decimal point. Field lists: docs/dgii/ECF_SPEC_NOTES.md §7.

Empty-vs-zero: mandatory amounts (monto facturado, ITBIS facturado, …) are always written; optional tax/retention
columns are left empty when zero, as DGII's Excel tool does for blank cells. Accountants should still run DGII's
pre-validation tool on the file before uploading it to the Oficina Virtual.
"""

from __future__ import annotations

import calendar
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from .dgii.ecf_xml import RFCE_THRESHOLD_DOP, money
from .fiscal import VALID_STATUSES, balance, doc_lines
from .models import CompanyRow, ExpenseRow, FiscalDocumentRow, PaymentRow, SupplierRow, VoidedNcfRow

ZERO = Decimal("0.00")
# payment method → 607 column (17 efectivo, 18 cheque/transferencia/depósito, 19 tarjeta, 20 crédito,
# 21 bonos/certificados, 22 permuta, 23 otras formas)
PAYMENT_COLUMNS = {"cash": 0, "transfer": 1, "check": 1, "card": 2, "credit": 3, "gift": 4, "swap": 5, "other": 6}
# payment method → e-CF FormaPago
FORMA_PAGO = {"cash": 1, "transfer": 2, "check": 2, "card": 3, "credit": 4, "gift": 5, "swap": 6, "other": 8}


def period_bounds(period: str) -> tuple[date, date]:
    if len(period) != 6 or not period.isdigit() or not 1 <= int(period[4:]) <= 12:
        raise HTTPException(422, "period must be AAAAMM")
    y, m = int(period[:4]), int(period[4:])
    return date(y, m, 1), date(y, m, calendar.monthrange(y, m)[1])


def amt(v: Decimal) -> str:
    return f"{money(v):.2f}"


def opt(v: Decimal) -> str:
    return amt(v) if v else ""


def ymd(d: date | None) -> str:
    return d.strftime("%Y%m%d") if d else ""


def id_type(doc_type: str, doc: str) -> str:
    """607/606 Tipo Identificación: 1 RNC (9 digits) · 2 cédula (11) · 3 pasaporte / ID tributaria."""
    if doc_type == "passport":
        return "3"
    return "1" if len(doc) == 9 else "2" if len(doc) == 11 else ""


@dataclass
class TxtReport:
    code: str
    rnc: str
    period: str
    rows: list[list[str]]
    warnings: list[str] = field(default_factory=list)
    summary: dict[str, Any] = field(default_factory=dict)

    def text(self) -> str:
        header = f"{self.code}|{self.rnc}|{self.period}|{len(self.rows)}"
        return "\r\n".join([header, *("|".join(r) for r in self.rows)]) + "\r\n"

    @property
    def file_name(self) -> str:
        return f"DGII_F_{self.code}_{self.rnc}_{self.period}.TXT"


def _company_rnc(db: Session, tenant_id: str) -> str:
    c = db.get(CompanyRow, tenant_id)
    if c is None or not c.rnc:
        raise HTTPException(409, "set the company RNC first (Settings → Company)")
    return c.rnc


def _payments_by_doc(db: Session, doc_ids: list[str], until: date | None = None) -> dict[str, list[PaymentRow]]:
    out: dict[str, list[PaymentRow]] = defaultdict(list)
    if not doc_ids:
        return out
    stmt = select(PaymentRow).where(PaymentRow.document_id.in_(doc_ids), PaymentRow.voided.is_(False))
    if until:
        stmt = stmt.where(PaymentRow.paid_on <= until)
    for p in db.scalars(stmt):
        out[p.document_id].append(p)
    return out


def payment_split(doc: FiscalDocumentRow, payments: list[PaymentRow]) -> list[Decimal]:
    """The 7 'tipo de venta' columns; they include taxes and add up to the invoice total (unpaid → crédito)."""
    cols = [ZERO] * 7
    for p in payments:
        cols[PAYMENT_COLUMNS.get(p.method, 6)] += p.amount_dop
    paid = sum(cols, ZERO)
    total = doc.total_dop
    if paid > total:  # overpayment: never report more than the invoice
        scale = total / paid
        cols = [money(c * scale) for c in cols]
        cols[0] += total - sum(cols, ZERO)
    elif paid < total:
        cols[3] += total - paid
    return [money(c) for c in cols]


# ------------------------------------------------------------------------------------------------- 607
def report_607(db: Session, tenant_id: str, period: str) -> TxtReport:
    start, end = period_bounds(period)
    rnc = _company_rnc(db, tenant_id)
    company = db.get(CompanyRow, tenant_id)
    docs = list(db.scalars(select(FiscalDocumentRow).where(
        FiscalDocumentRow.tenant_id == tenant_id, FiscalDocumentRow.issue_date.between(start, end),
        FiscalDocumentRow.status.in_(VALID_STATUSES + ("signed", "sent", "rejected")))
        .order_by(FiscalDocumentRow.issue_date, FiscalDocumentRow.encf)))
    pending = [d for d in docs if d.status not in VALID_STATUSES]
    docs = [d for d in docs if d.status in VALID_STATUSES]
    pays = _payments_by_doc(db, [d.id for d in docs], end)
    rows: list[list[str]] = []
    consumo = {"count": 0, "monto": ZERO, "itbis": ZERO, "total": ZERO, "by_payment": [ZERO] * 7}
    for d in docs:
        if d.ecf_type == 32 and d.total_dop < RFCE_THRESHOLD_DOP:
            consumo["count"] += 1
            consumo["monto"] += d.taxed_dop + d.exempt_dop
            consumo["itbis"] += d.itbis_dop
            consumo["total"] += d.total_dop
            consumo["by_payment"] = [a + b for a, b in zip(consumo["by_payment"], payment_split(d, pays[d.id]),
                                                           strict=True)]
            continue
        if not company.include_ecf_in_607:
            continue
        split = payment_split(d, pays[d.id])
        rows.append([
            d.buyer_doc, id_type(d.buyer_doc_type, d.buyer_doc), d.encf, d.ref_encf if d.ecf_type == 34 else "",
            d.income_type, ymd(d.issue_date), "",  # fecha de retención: none recorded
            amt(d.taxed_dop + d.exempt_dop), amt(d.itbis_dop),
            "", "", "", "", "", "", "",  # retenciones/percepciones/ISC/otros/propina
            *(opt(c) for c in split),
        ])
    warnings = [f"{d.number} ({d.encf or 'sin e-NCF'}) está {d.status}: no se reporta hasta que DGII lo acepte"
                for d in pending]
    consumo = {k: (amt(v) if isinstance(v, Decimal) else [amt(x) for x in v] if isinstance(v, list) else v)
               for k, v in consumo.items()}
    return TxtReport("607", rnc, period, rows, warnings, {"resumen_facturas_consumo": consumo})


# ------------------------------------------------------------------------------------------------- 606
def report_606(db: Session, tenant_id: str, period: str) -> TxtReport:
    start, end = period_bounds(period)
    rnc = _company_rnc(db, tenant_id)
    rows, warnings = [], []
    stmt = (select(ExpenseRow, SupplierRow).join(SupplierRow, SupplierRow.id == ExpenseRow.supplier_id)
            .where(ExpenseRow.tenant_id == tenant_id, ExpenseRow.issued_on.between(start, end))
            .order_by(ExpenseRow.issued_on))
    for e, s in db.execute(stmt):
        if not s.rnc:
            warnings.append(f"{s.name}: suplidor sin RNC/cédula; gasto {e.ncf} omitido")
            continue
        total = e.services_dop + e.goods_dop
        rows.append([
            s.rnc, "1" if len(s.rnc) == 9 else "2", e.expense_type, e.ncf, e.ncf_modified, ymd(e.issued_on),
            ymd(e.paid_on), amt(e.services_dop), amt(e.goods_dop), amt(total), amt(e.itbis_dop),
            opt(e.itbis_withheld_dop), opt(e.itbis_proportional_dop), opt(e.itbis_to_cost_dop),
            amt(e.itbis_dop - e.itbis_to_cost_dop), "",  # ITBIS por adelantar; ITBIS percibido (not enabled)
            e.isr_withholding_type if e.isr_withheld_dop else "", opt(e.isr_withheld_dop), "",
            opt(e.isc_dop), opt(e.other_taxes_dop), opt(e.tip_dop), e.payment_form,
        ])
    return TxtReport("606", rnc, period, rows, warnings)


# ------------------------------------------------------------------------------------------------- 608
def report_608(db: Session, tenant_id: str, period: str) -> TxtReport:
    start, end = period_bounds(period)
    rnc = _company_rnc(db, tenant_id)
    voided = db.scalars(select(VoidedNcfRow).where(VoidedNcfRow.tenant_id == tenant_id,
                                                   VoidedNcfRow.voided_on.between(start, end))
                        .order_by(VoidedNcfRow.voided_on, VoidedNcfRow.encf))
    return TxtReport("608", rnc, period, [[v.encf, ymd(v.voided_on), v.void_type] for v in voided])


# ------------------------------------------------------------------------------------------------- management
def itbis_summary(db: Session, tenant_id: str, period: str) -> dict[str, Any]:
    """IT-1 worksheet: ITBIS charged on sales minus ITBIS deductible on purchases. Not a filing."""
    start, end = period_bounds(period)
    docs = list(db.scalars(select(FiscalDocumentRow).where(
        FiscalDocumentRow.tenant_id == tenant_id, FiscalDocumentRow.issue_date.between(start, end),
        FiscalDocumentRow.status.in_(VALID_STATUSES))))
    sign = lambda d: -1 if d.ecf_type == 34 else 1  # noqa: E731
    sales_taxed = sum((sign(d) * d.taxed_dop for d in docs), ZERO)
    sales_exempt = sum((sign(d) * d.exempt_dop for d in docs), ZERO)
    itbis_sales = sum((sign(d) * d.itbis_dop for d in docs), ZERO)
    exp = list(db.scalars(select(ExpenseRow).where(ExpenseRow.tenant_id == tenant_id,
                                                   ExpenseRow.issued_on.between(start, end))))
    itbis_purchases = sum((e.itbis_dop - e.itbis_to_cost_dop for e in exp), ZERO)
    withheld = sum((e.itbis_withheld_dop for e in exp), ZERO)
    net = itbis_sales - itbis_purchases
    return {"period": period, "sales_taxed_dop": amt(sales_taxed), "sales_exempt_dop": amt(sales_exempt),
            "itbis_charged_dop": amt(itbis_sales), "itbis_deductible_dop": amt(itbis_purchases),
            "itbis_withheld_to_suppliers_dop": amt(withheld),
            "itbis_payable_dop": amt(max(net, ZERO)), "credit_balance_dop": amt(max(-net, ZERO)),
            "documents": len(docs), "expenses": len(exp),
            "note": "Hoja de trabajo para el IT-1; no sustituye la declaración ni la revisión del contador."}


def sales_book(db: Session, tenant_id: str, start: date, end: date) -> list[dict[str, Any]]:
    docs = db.scalars(select(FiscalDocumentRow).where(
        FiscalDocumentRow.tenant_id == tenant_id, FiscalDocumentRow.issue_date.between(start, end),
        FiscalDocumentRow.status != "draft").order_by(FiscalDocumentRow.issue_date, FiscalDocumentRow.number))
    return [{"date": d.issue_date.isoformat(), "number": d.number, "encf": d.encf, "type": d.ecf_type,
             "buyer": d.buyer_name, "buyer_doc": d.buyer_doc, "taxed_dop": amt(d.taxed_dop),
             "exempt_dop": amt(d.exempt_dop), "itbis_dop": amt(d.itbis_dop), "total_dop": amt(d.total_dop),
             "paid_dop": amt(d.paid_dop), "balance_dop": amt(balance(d)), "status": d.status} for d in docs]


def revenue_by_kind(db: Session, tenant_id: str, start: date, end: date) -> dict[str, str]:
    totals: dict[str, Decimal] = defaultdict(lambda: ZERO)
    docs = db.scalars(select(FiscalDocumentRow).where(
        FiscalDocumentRow.tenant_id == tenant_id, FiscalDocumentRow.issue_date.between(start, end),
        FiscalDocumentRow.status.in_(VALID_STATUSES)))
    for d in docs:
        for ln in doc_lines(db, d):
            totals[ln.kind] += -ln.amount_dop if d.ecf_type == 34 else ln.amount_dop
    return {k: amt(v) for k, v in sorted(totals.items())}


def ar_aging(db: Session, tenant_id: str, as_of: date) -> dict[str, Any]:
    buckets = {"current": ZERO, "1_30": ZERO, "31_60": ZERO, "61_90": ZERO, "over_90": ZERO}
    customers: dict[str, dict[str, Any]] = {}
    docs = db.scalars(select(FiscalDocumentRow).where(
        FiscalDocumentRow.tenant_id == tenant_id, FiscalDocumentRow.ecf_type.in_((31, 32)),
        FiscalDocumentRow.status.in_(VALID_STATUSES)))
    for d in docs:
        bal = balance(d)
        if bal <= 0:
            continue
        overdue = (as_of - (d.due_date or d.issue_date)).days
        key = ("current" if overdue <= 0 else "1_30" if overdue <= 30 else "31_60" if overdue <= 60
               else "61_90" if overdue <= 90 else "over_90")
        buckets[key] += bal
        c = customers.setdefault(d.customer_id or "-", {"customer_id": d.customer_id, "name": d.buyer_name,
                                                         "balance_dop": ZERO, "oldest_days": 0})
        c["balance_dop"] += bal
        c["oldest_days"] = max(c["oldest_days"], overdue)
    top = sorted(customers.values(), key=lambda c: c["balance_dop"], reverse=True)[:50]
    return {"as_of": as_of.isoformat(), "buckets": {k: amt(v) for k, v in buckets.items()},
            "total_dop": amt(sum(buckets.values(), ZERO)),
            "customers": [{**c, "balance_dop": amt(c["balance_dop"])} for c in top]}


def collections(db: Session, tenant_id: str, start: date, end: date) -> dict[str, str]:
    out: dict[str, Decimal] = defaultdict(lambda: ZERO)
    for p in db.scalars(select(PaymentRow).where(PaymentRow.tenant_id == tenant_id,
                                                 PaymentRow.paid_on.between(start, end),
                                                 PaymentRow.voided.is_(False))):
        out[p.method] += p.amount_dop
    return {k: amt(v) for k, v in sorted(out.items())}
