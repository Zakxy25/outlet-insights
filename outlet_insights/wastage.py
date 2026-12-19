"""Wastage entries, item costs and waste summaries."""

from __future__ import annotations

import math
from datetime import date

import pandas as pd

from . import db
from .config import WASTE_REASONS


def log_waste(path, day: date, outlet: str, item: str, quantity: float, reason: str, logged_by: str = "") -> int:
    """Save one entry, valued at the item's current cost. Returns its id."""
    if not math.isfinite(quantity) or quantity <= 0:
        raise ValueError("Quantity must be more than zero.")
    if reason not in WASTE_REASONS:
        raise ValueError("Please choose a reason from the list.")
    with db.connect(path) as conn:
        if outlet not in db.outlet_ids(conn):
            raise ValueError("Please choose an outlet.")
        name = db.ensure_item(conn, item)
        cost = conn.execute("SELECT unit_cost FROM items WHERE item = ?", (name,)).fetchone()["unit_cost"]
        return conn.execute(
            "INSERT INTO wastage (date, weekday, outlet, item, quantity, reason, unit_cost, waste_value, logged_by)"
            " VALUES (?,?,?,?,?,?,?,?,?)",
            (day.isoformat(), db.weekday_fields(day.isoformat())[0], outlet, name, quantity, reason, cost,
             None if cost is None else round(cost * quantity, 2), logged_by.strip() or None)).lastrowid


def delete_waste(path, wastage_id: int) -> None:
    with db.connect(path) as conn:
        conn.execute("DELETE FROM wastage WHERE wastage_id = ?", (wastage_id,))


def save_items(path, items: pd.DataFrame, reprice_history: bool = False) -> None:
    """Save edits to category, cost and perishable flag.

    Entries logged before an item had a cost are valued now. Entries that already have a value
    keep the cost of their day, unless reprice_history is set.
    """
    with db.connect(path) as conn:
        for row in items.itertuples():
            cost = None if pd.isna(row.unit_cost) else float(row.unit_cost)
            if cost is not None and (cost < 0 or not math.isfinite(cost)):
                raise ValueError(f"The cost of {row.item} cannot be negative.")
            name = db.ensure_item(conn, row.item)
            category = None if pd.isna(row.category) or not str(row.category).strip() else str(row.category).strip()
            conn.execute("UPDATE items SET category = ?, unit_cost = ?, is_perishable = ? WHERE item = ?",
                         (category, cost, int(bool(row.is_perishable)), name))
            if cost is not None:
                conn.execute("UPDATE wastage SET unit_cost = ?, waste_value = ROUND(quantity * ?, 2) WHERE item = ?"
                             + ("" if reprice_history else " AND unit_cost IS NULL"), (cost, cost, name))


def load_waste(path, start: date, end: date, outlet: str = db.ALL_OUTLETS) -> pd.DataFrame:
    sql, params = "SELECT * FROM wastage WHERE date BETWEEN ? AND ?", [start.isoformat(), end.isoformat()]
    if outlet != db.ALL_OUTLETS:
        sql, params = sql + " AND outlet = ?", params + [outlet]
    return db.query(path, sql + " ORDER BY date DESC, wastage_id DESC", params)


def summarise(waste: pd.DataFrame, by: str) -> pd.DataFrame:
    return (waste.groupby(by, as_index=False)
            .agg(waste_value=("waste_value", "sum"), units=("quantity", "sum"))
            .sort_values("waste_value", ascending=False).reset_index(drop=True))


def weekly_waste(waste: pd.DataFrame, by: str | None = None) -> pd.DataFrame:
    """Totals per Monday-to-Sunday week."""
    if waste.empty:
        return pd.DataFrame(columns=["week", *([by] if by else []), "waste_value", "units"])
    days = pd.to_datetime(waste["date"])
    waste = waste.assign(week=days - pd.to_timedelta(days.dt.weekday, unit="D"))
    return (waste.groupby(["week", *([by] if by else [])], as_index=False)
            .agg(waste_value=("waste_value", "sum"), units=("quantity", "sum")))
