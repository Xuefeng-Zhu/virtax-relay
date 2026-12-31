"""Read-only synthetic Northwind order store (stdlib only)."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Callable, Optional

SCHEMA = Path(__file__).with_name("schema.sql").read_text(encoding="utf-8")

ROLES = {"admin", "viewer"}
STATUSES = {"all", "shipped", "pending", "cancelled"}
ACTIONS = {"list", "export"}
PAGE_SIZE = 2

# (Id, CustomerId, ShipCity, ShipCountry, shipped)
ORDERS = [
    (1101, "Pine Supply", "Seattle", "USA", True),
    (1102, "青松贸易", "Shanghai", "China", False),
    (1103, "River, Inc.", "Portland", "USA", True),
    (1104, 'Luna "East"', "Madrid", "Spain", False),
    (1105, "Cedar & Co", "Spokane", "USA", True),
    (1106, "Kite Studio", "Tokyo", "Japan", False),
]

LIST_SQL = """
SELECT o.Id, o.CustomerId, o.ShipCity,
       CASE WHEN o.ShippedDate IS NULL THEN 'pending' ELSE 'shipped' END AS status,
       SUM(d.UnitPrice * d.Quantity * (1 - d.Discount)) AS total,
       SUM(d.Quantity) AS items
FROM "Order" o
JOIN OrderDetail d ON d.OrderId = o.Id
{where}
GROUP BY o.Id, o.CustomerId, o.ShipCity, o.ShippedDate
ORDER BY o.Id
{limit}
"""

STATUS_WHERE = {
    "all": "",
    "shipped": "WHERE o.ShippedDate IS NOT NULL",
    "pending": "WHERE o.ShippedDate IS NULL",
    "cancelled": "WHERE 0 = 1",
}


def connect() -> sqlite3.Connection:
    db = sqlite3.connect(":memory:")
    db.executescript(SCHEMA)
    for oid, customer, city, country, shipped in ORDERS:
        db.execute(
            'INSERT INTO "Order" (Id, CustomerId, EmployeeId, OrderDate,'
            " RequiredDate, ShippedDate, ShipVia, Freight, ShipName, ShipAddress,"
            " ShipCity, ShipRegion, ShipPostalCode, ShipCountry)"
            " VALUES (?, ?, 1, '2024-01-01', '2024-01-08', ?, 1, 0.0, ?, '', ?, '', '', ?)",
            (oid, customer, "2024-01-05" if shipped else None, customer, city, country),
        )
        for n, (price, qty) in enumerate(((10, oid - 1100), (2.5, 2)), start=1):
            db.execute(
                "INSERT INTO OrderDetail (Id, OrderId, ProductId, UnitPrice,"
                " Quantity, Discount) VALUES (?, ?, ?, ?, ?, 0)",
                (f"{oid}-{n}", oid, n, price, qty),
            )
    return db


def rows(db: sqlite3.Connection, status: str, page: Optional[int] = None) -> list[dict]:
    """Return matching orders; page=None yields all rows, an int yields one page.

    LIMIT/OFFSET are bound as SQL placeholders, never interpolated.
    """
    if page is None:
        sql = LIST_SQL.format(where=STATUS_WHERE[status], limit="")
        params: tuple = ()
    else:
        sql = LIST_SQL.format(where=STATUS_WHERE[status], limit="LIMIT ? OFFSET ?")
        params = (PAGE_SIZE, (page - 1) * PAGE_SIZE)
    out = []
    for oid, customer, city, st, total, items in db.execute(sql, params):
        out.append(
            {
                "id": int(oid),
                "customer": str(customer),
                "city": str(city),
                "status": st,
                "total": f"{total:.2f}",
                "items": int(items),
            }
        )
    return out


def _check(role: str, status: str, page: int, action: str) -> None:
    if not isinstance(role, str) or role not in ROLES:
        raise ValueError(f"invalid role: {role!r}")
    if not isinstance(status, str) or status not in STATUSES:
        raise ValueError(f"invalid status: {status!r}")
    if isinstance(page, bool) or not isinstance(page, int) or not 1 <= page <= 4:
        raise ValueError(f"invalid page: {page!r}")
    if not isinstance(action, str) or action not in ACTIONS:
        raise ValueError(f"invalid action: {action!r}")


def handle(exporter: Callable, role: str, status: str, page: int, action: str) -> dict:
    """Validate and dispatch; exporters receive the rows function, not a list."""
    _check(role, status, page, action)
    with closing(connect()) as db:
        if action == "export" and role != "admin":
            return {"code": 403, "error": "Admin only"}
        if action == "list":
            data = rows(db, status, page)
            total = len(rows(db, status, None))
            return {"code": 200, "rows": data, "total": total}
        csv_text = exporter(db, rows, status, page)
        if not isinstance(csv_text, str):
            raise ValueError("exporter must return str")
        return {"code": 200, "csv": csv_text}
