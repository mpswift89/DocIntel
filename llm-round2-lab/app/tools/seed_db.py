"""Create data/courier.db: clients, packages and invoices with deliberately confusable codes.

Role: the live system of record. Rows here change every hour, which is why they are queried and never embedded.
Production failure mode: test data is too clean. Real codes differ by one swapped digit (AWB-9941-SDQ vs
    AWB-9914-SDQ), and only near-miss rows reveal that fuzzy matching returns somebody else's parcel.
Interview talking point: "I seed near-duplicate identifiers on purpose, because that is where semantic search fails."

Usage:
    python -m app.tools.seed_db             # recreate the database
    python -m app.tools.seed_db --advance   # simulate the next day: statuses change, a payment arrives
"""

from __future__ import annotations

import argparse
import sqlite3
from pathlib import Path

from app.config import load_settings

SCHEMA = """
DROP TABLE IF EXISTS invoices;
DROP TABLE IF EXISTS packages;
DROP TABLE IF EXISTS clients;
CREATE TABLE clients (
    client_code TEXT PRIMARY KEY,
    name        TEXT NOT NULL,
    email       TEXT NOT NULL,
    tier        TEXT NOT NULL CHECK (tier IN ('gold', 'silver', 'bronze', 'personal'))
);
CREATE TABLE packages (
    tracking_code TEXT PRIMARY KEY,
    client_code   TEXT NOT NULL REFERENCES clients(client_code),
    status        TEXT NOT NULL CHECK (status IN
                    ('received', 'in_transit', 'customs_hold', 'out_for_delivery', 'delivered', 'returned', 'lost')),
    hold_code     TEXT,
    location      TEXT NOT NULL,
    weight_kg     REAL NOT NULL,
    eta           TEXT,
    updated_at    TEXT NOT NULL
);
CREATE TABLE invoices (
    invoice_number TEXT PRIMARY KEY,
    client_code    TEXT NOT NULL REFERENCES clients(client_code),
    issue_date     TEXT NOT NULL,
    due_date       TEXT NOT NULL,
    total          REAL NOT NULL,
    paid           REAL NOT NULL DEFAULT 0
);
"""

CLIENTS = [
    ("CL-1001", "Ferretería El Clavo", "pagos@elclavo.example", "gold"),
    ("CL-1002", "Boutique Marisol", "admin@marisol.example", "silver"),
    ("CL-1010", "Clínica Dental Sonrisa", "compras@sonrisa.example", "bronze"),
    ("CL-1020", "Ana Rosario", "ana.rosario@mail.example", "personal"),
    ("CL-1200", "TecnoFix Repuestos", "cuentas@tecnofix.example", "silver"),
]

PACKAGES = [
    # 9941-SDQ / 9914-SDQ / 9941-STI are one digit swap or one branch apart.
    (
        "AWB-9941-SDQ",
        "CL-1001",
        "customs_hold",
        "HOLD-DOC",
        "Santo Domingo airport",
        4.2,
        None,
        "2026-12-20 09:15",
    ),
    ("AWB-9914-SDQ", "CL-1002", "delivered", None, "Santo Domingo", 1.1, "2026-12-18", "2026-12-18 14:02"),
    ("AWB-9941-STI", "CL-1200", "in_transit", None, "La Vega hub", 7.8, "2026-12-22", "2026-12-21 06:40"),
    ("AWB-7003-MIA", "CL-1020", "received", None, "Miami warehouse", 0.9, "2026-12-26", "2026-12-20 17:30"),
    (
        "AWB-7030-MIA",
        "CL-1200",
        "customs_hold",
        "HOLD-VAL",
        "Santo Domingo airport",
        12.5,
        None,
        "2026-12-19 11:20",
    ),
    (
        "AWB-5120-PUJ",
        "CL-1010",
        "out_for_delivery",
        None,
        "Punta Cana",
        2.4,
        "2026-12-21",
        "2026-12-21 08:05",
    ),
    ("AWB-5102-PUJ", "CL-1002", "lost", None, "Unknown since the Higüey hub", 3.0, None, "2026-12-10 19:45"),
    (
        "AWB-8800-SDQ",
        "CL-1001",
        "customs_hold",
        "HOLD-INSP",
        "Santo Domingo airport",
        21.0,
        None,
        "2026-12-20 16:00",
    ),
    ("AWB-8808-SDQ", "CL-1020", "returned", None, "Santo Domingo branch", 1.7, None, "2026-12-15 10:10"),
]

INVOICES = [
    ("INV-2026-0412", "CL-1001", "2026-11-02", "2026-11-17", 1850.00, 0.00),  # 34 days overdue, unpaid
    ("INV-2026-0421", "CL-1002", "2026-11-23", "2026-12-08", 940.50, 440.50),  # overdue AND partially paid
    ("INV-2026-0442", "CL-1200", "2026-12-14", "2026-12-29", 3200.00, 1200.00),  # partial, not due yet
    ("INV-2026-0424", "CL-1010", "2026-12-14", "2026-12-29", 275.25, 0.00),  # open, not due yet
    ("INV-2026-0389", "CL-1001", "2026-10-19", "2026-11-03", 620.00, 620.00),  # paid
    ("INV-2026-0398", "CL-1002", "2026-10-26", "2026-11-10", 410.00, 410.00),  # paid
]

ADVANCE_SQL = [
    # Tomorrow: the missing document arrived, a parcel was delivered and a client paid the rest of an invoice.
    "UPDATE packages SET status='in_transit', hold_code=NULL, location='Santo Domingo hub', eta='2026-12-23', "
    "updated_at='2026-12-21 18:30' WHERE tracking_code='AWB-9941-SDQ'",
    "UPDATE packages SET status='delivered', location='Santiago', updated_at='2026-12-21 17:10' "
    "WHERE tracking_code='AWB-9941-STI'",
    "UPDATE packages SET status='delivered', updated_at='2026-12-21 15:55' WHERE tracking_code='AWB-5120-PUJ'",
    "UPDATE invoices SET paid=total WHERE invoice_number='INV-2026-0421'",
]


def seed(db_path: Path) -> dict[str, int]:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(db_path)
    try:
        with connection:
            connection.executescript(SCHEMA)
            connection.executemany("INSERT INTO clients VALUES (?,?,?,?)", CLIENTS)
            connection.executemany("INSERT INTO packages VALUES (?,?,?,?,?,?,?,?)", PACKAGES)
            connection.executemany("INSERT INTO invoices VALUES (?,?,?,?,?,?)", INVOICES)
    finally:
        connection.close()
    return {"clients": len(CLIENTS), "packages": len(PACKAGES), "invoices": len(INVOICES)}


def advance(db_path: Path) -> int:
    """Apply the next-day changes; returns the number of rows changed."""
    connection = sqlite3.connect(db_path)
    try:
        with connection:
            return sum(connection.execute(statement).rowcount for statement in ADVANCE_SQL)
    finally:
        connection.close()


def ensure_seeded(db_path: Path) -> None:
    if not db_path.exists():
        seed(db_path)


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "--advance", action="store_true", help="simulate the next day instead of recreating the data"
    )
    args = parser.parse_args()
    settings = load_settings()
    db_path = settings.path(settings.app.db_path)
    if args.advance:
        ensure_seeded(db_path)
        print(f"Next day simulated: {advance(db_path)} rows changed in {db_path}")
    else:
        print(f"Seeded {db_path}: {seed(db_path)}")


if __name__ == "__main__":
    main()
