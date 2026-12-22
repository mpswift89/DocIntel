"""Read-only, parameterized SQL tools for live package and invoice data.

Role: answer "where is my package / how much do I owe" from the system of record, exactly and right now.
Production failure mode: SQL text is built from model output (injection), or a lookup skips the ownership check and
    returns another customer's invoice (IDOR). Both look fine in a demo.
Interview talking point: "The model chooses the tool and the arguments; code validates the arguments, scopes the
    query to the caller and runs a fixed statement. The model never writes SQL against production."
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from datetime import date
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from app.text import CLIENT_RE, INVOICE_RE, TRACKING_RE


class ToolResult(BaseModel):
    tool: str
    ok: bool
    source_id: str  # what the answer cites, e.g. "sql:packages/AWB-9941-SDQ"
    text: str  # facts as plain sentences; this is all the model sees
    sql: str = ""
    params: list[str] = []
    row: dict[str, Any] | None = None
    error: str = ""


class ToolInputError(ValueError):
    """The argument is malformed. The message is safe to show to a customer."""


STATUS_TEXT = {
    "received": "was received and is waiting for the next departure",
    "in_transit": "is in transit",
    "customs_hold": "is held by customs",
    "out_for_delivery": "is out for delivery today",
    "delivered": "was delivered",
    "returned": "was returned to the branch",
    "lost": "is reported as lost",
}


def normalize_tracking(raw: str) -> str:
    match = TRACKING_RE.fullmatch(raw.strip())
    if not match:
        raise ToolInputError("Tracking codes look like AWB-1234-SDQ. Please check the code on your receipt.")
    return f"AWB-{match[1]}-{match[2].upper()}"


def normalize_invoice(raw: str) -> str:
    match = INVOICE_RE.fullmatch(raw.strip())
    if not match:
        raise ToolInputError(
            "Invoice numbers look like INV-2026-0412. Please check the number on your invoice."
        )
    return f"INV-{match[1]}-{match[2]}"


def normalize_client(raw: str) -> str:
    match = CLIENT_RE.fullmatch(raw.strip())
    if not match:
        raise ToolInputError("Client codes look like CL-1001.")
    return f"CL-{match[1]}"


class CourierTools:
    def __init__(self, db_path: Path, as_of: date) -> None:
        self.db_path = db_path
        self.as_of = as_of

    def _query(self, sql: str, params: list[str]) -> list[dict[str, Any]]:
        # mode=ro makes SQLite itself refuse writes, so a bug or an injected argument cannot modify data.
        # TRY CHANGING: remove `?mode=ro` and `uri=True` and run `make test`: test_connection_is_read_only fails.
        connection = sqlite3.connect(f"file:{self.db_path}?mode=ro", uri=True, timeout=2)
        try:
            connection.row_factory = sqlite3.Row
            # TRY CHANGING: swap the bound `params` for an f-string and look up "x' OR '1'='1" to see an injection.
            return [dict(row) for row in connection.execute(sql, params).fetchall()]
        finally:
            connection.close()

    def _lookup(
        self,
        tool: str,
        source_id: str,
        sql: str,
        params: list[str],
        describe: Callable[[dict[str, Any]], str],
    ) -> ToolResult:
        try:
            rows = self._query(sql, params)
        except sqlite3.Error as exc:
            # The internal message stays in the trace; the customer sees a generic one.
            return ToolResult(
                tool=tool, ok=False, source_id=source_id, sql=sql, params=params, error=str(exc),
                text="The live system is not available right now.",
            )  # fmt: skip
        if not rows:
            # The same message for "does not exist" and "belongs to someone else": do not confirm other people's codes.
            return ToolResult(
                tool=tool, ok=False, source_id=source_id, sql=sql, params=params, error="not_found",
                text=f"There is no record for {params[0]} in this account.",
            )  # fmt: skip
        return ToolResult(
            tool=tool,
            ok=True,
            source_id=source_id,
            sql=sql,
            params=params,
            row=rows[0],
            text=describe(rows[0]),
        )

    def get_package_status(self, tracking_code: str, client_code: str | None = None) -> ToolResult:
        """Live status of one parcel. `client_code` limits the lookup to that client's parcels."""
        code = normalize_tracking(tracking_code)
        sql = (
            "SELECT tracking_code, status, hold_code, location, weight_kg, eta, updated_at "
            "FROM packages WHERE tracking_code = ?"
        )
        params = [code]
        if client_code:
            sql += " AND client_code = ?"
            params.append(normalize_client(client_code))
        return self._lookup("get_package_status", f"sql:packages/{code}", sql, params, _describe_package)

    def get_invoice(self, invoice_number: str, client_code: str | None = None) -> ToolResult:
        """Balance and state of one invoice."""
        number = normalize_invoice(invoice_number)
        # Arithmetic belongs in SQL: a language model that subtracts money will eventually get it wrong.
        sql = (
            "SELECT invoice_number, issue_date, due_date, total, paid, ROUND(total - paid, 2) AS balance "
            "FROM invoices WHERE invoice_number = ?"
        )
        params = [number]
        if client_code:
            sql += " AND client_code = ?"
            params.append(normalize_client(client_code))
        return self._lookup("get_invoice", f"sql:invoices/{number}", sql, params, self._describe_invoice)

    def get_client_balance(self, client_code: str, acting_client: str | None = None) -> ToolResult:
        """Total open balance of one client."""
        code = normalize_client(client_code)
        sql = (
            "SELECT client_code, COUNT(*) AS open_invoices, ROUND(SUM(total - paid), 2) AS balance, "
            "MIN(due_date) AS oldest_due FROM invoices WHERE client_code = ? AND paid < total"
        )
        params = [code]
        if acting_client:
            sql += " AND client_code = ?"
            params.append(normalize_client(acting_client))
        sql += " GROUP BY client_code"
        return self._lookup("get_client_balance", f"sql:invoices/{code}", sql, params, _describe_balance)

    def _describe_invoice(self, row: dict[str, Any]) -> str:
        due = date.fromisoformat(row["due_date"])
        days_late = (self.as_of - due).days
        head = f"Invoice {row['invoice_number']}"
        lines = [f"{head} has a total of RD${row['total']:,.2f}."]
        if row["balance"] <= 0:
            return " ".join([*lines, f"{head} is fully paid."])
        if row["paid"] > 0:
            lines.append(f"{head} is partially paid with RD${row['paid']:,.2f} received.")
        lines.append(f"{head} has an open balance of RD${row['balance']:,.2f}.")
        if days_late > 0:
            lines.append(f"{head} is overdue by {days_late} days because it was due on {row['due_date']}.")
        else:
            lines.append(f"{head} is not overdue because it is due on {row['due_date']}.")
        return " ".join(lines)


def _describe_package(row: dict[str, Any]) -> str:
    head = f"Package {row['tracking_code']}"
    lines = [f"{head} {STATUS_TEXT[row['status']]}."]
    if row["hold_code"]:
        lines.append(f"{head} has the hold code {row['hold_code']}.")
    lines.append(f"{head} was last seen at {row['location']} on {row['updated_at']}.")
    if row["eta"] and row["status"] not in {"delivered", "returned", "lost"}:
        lines.append(f"{head} has an estimated delivery date of {row['eta']}.")
    return " ".join(lines)


def _describe_balance(row: dict[str, Any]) -> str:
    head = f"Client {row['client_code']}"
    return (
        f"{head} has {row['open_invoices']} open invoices with a total balance of RD${row['balance']:,.2f}. "
        f"{head} has its oldest due date on {row['oldest_due']}."
    )


def snapshot_as_text(tools: CourierTools) -> list[tuple[str, str]]:
    """Freeze every package row as prose. Exists only for Lab 5, which shows why this is a bad idea."""
    rows = tools._query("SELECT tracking_code FROM packages ORDER BY tracking_code", [])
    return [(r["tracking_code"], tools.get_package_status(r["tracking_code"]).text) for r in rows]
