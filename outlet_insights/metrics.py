"""Numbers for the Home page and the product-metrics page."""

from __future__ import annotations

from datetime import date, timedelta

import pandas as pd

from . import db


def latest_day(path) -> date | None:
    """Last day with sales. 'Last 7 days' ends here, so a late import does not show empty days."""
    last = db.query(path, "SELECT MAX(date) d FROM sales")["d"][0]
    return date.fromisoformat(last) if last else None


def outlet_latest_days(path) -> dict[str, str]:
    table = db.query(path, "SELECT outlet, MAX(date) d FROM sales GROUP BY outlet")
    return dict(zip(table["outlet"], table["d"]))


def period_summary(path, outlet: str, start: date, end: date) -> dict:
    where, params = "date BETWEEN ? AND ?", [start.isoformat(), end.isoformat()]
    if outlet != db.ALL_OUTLETS:
        where, params = where + " AND outlet = ?", params + [outlet]
    sales = db.query(path, f"SELECT SUM(amount) revenue, COUNT(DISTINCT order_id) orders, COUNT(*) n FROM sales WHERE {where}", params).iloc[0]
    waste = db.query(path, f"SELECT SUM(waste_value) value, COUNT(*) n, SUM(waste_value IS NULL) unpriced FROM wastage WHERE {where}", params).iloc[0]
    reviews = db.query(path, f"SELECT AVG(rating) rating, COUNT(*) n FROM reviews WHERE {where}", params).iloc[0]

    def known(value) -> float | None:
        return None if value is None or pd.isna(value) else float(value)

    return {
        "revenue": known(sales["revenue"]),
        "orders": int(sales["orders"]) or None,  # files without bill numbers have no order count
        "waste": known(waste["value"]), "unpriced_waste": int(waste["unpriced"] or 0),
        "rating": known(reviews["rating"]), "reviews": int(reviews["n"]),
    }


def home_summary(path, outlet: str, end: date) -> tuple[dict, dict]:
    """(last 7 days, the 7 days before)."""
    start = end - timedelta(days=6)
    return (period_summary(path, outlet, start, end),
            period_summary(path, outlet, start - timedelta(days=7), start - timedelta(days=1)))


def change_text(now: float | None, before: float | None, absolute: bool = False) -> str | None:
    if now is None or before is None:
        return None
    if absolute:
        return f"{now - before:+.2f}"
    return None if before == 0 else f"{(now - before) / before:+.1%}"


def top_items(path, outlet: str, start: date, end: date, limit: int = 5) -> pd.DataFrame:
    where, params = "date BETWEEN ? AND ?", [start.isoformat(), end.isoformat()]
    if outlet != db.ALL_OUTLETS:
        where, params = where + " AND outlet = ?", params + [outlet]
    return db.query(path, f"SELECT item, SUM(quantity) units, SUM(amount) revenue FROM sales WHERE {where}"
                          " GROUP BY item ORDER BY units DESC, item LIMIT ?", params + [limit])


def daily_revenue(path, start: date, end: date) -> pd.DataFrame:
    return db.query(path, "SELECT date, outlet, SUM(amount) revenue FROM sales WHERE date BETWEEN ? AND ? GROUP BY date, outlet ORDER BY date",
                    (start.isoformat(), end.isoformat()))


def usage_summary(path) -> dict:
    log = db.query(path, "SELECT * FROM usage_log")
    rated = log["feedback"].dropna()
    good = log[log["success"] == 1]
    return {
        "questions": len(log), "rated": len(rated),
        "success_rate": float(log["success"].mean()) if len(log) else None,
        "thumbs_up_rate": float(rated.mean()) if len(rated) else None,
        "average_ms": float(good["response_ms"].mean()) if len(good) else None,
    }


def questions_per_week(path) -> pd.DataFrame:
    log = db.query(path, "SELECT asked_at, success FROM usage_log")
    if log.empty:
        return pd.DataFrame(columns=["week", "questions"])
    days = pd.to_datetime(log["asked_at"]).dt.normalize()
    weeks = (days - pd.to_timedelta(days.dt.weekday, unit="D")).value_counts().sort_index()
    weeks = weeks.reindex(pd.date_range(weeks.index.min(), weeks.index.max(), freq="7D"), fill_value=0)
    return weeks.rename_axis("week").reset_index(name="questions")


def waste_before_after(path, started_on: date) -> dict | None:
    """Average waste per logged day before and after the start date, or None without both sides."""
    daily = db.query(path, "SELECT date, SUM(waste_value) v FROM wastage GROUP BY date")
    if daily.empty:
        return None
    before, after = daily[daily["date"] < started_on.isoformat()], daily[daily["date"] >= started_on.isoformat()]
    if before["v"].isna().all() or after["v"].isna().all():
        return None
    return {"before": float(before["v"].mean()), "after": float(after["v"].mean()),
            "days_before": len(before), "days_after": len(after)}
