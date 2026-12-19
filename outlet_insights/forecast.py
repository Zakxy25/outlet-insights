"""Daily demand forecast per outlet and item, built for only a few months of history.

Forecast = blend of two simple views of the same item:
  A. weighted average of the last six same weekdays (newest counts most);
  B. recent level over the last 14 open days x how strong that weekday usually is.
With few past weeks B counts more; as weeks build up, A gains weight.

Prep quantity = forecast + safety buffer, where the buffer grows with the item's own past
error and with the chosen service level.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date, timedelta
from statistics import NormalDist

import numpy as np
import pandas as pd

from . import db

SAME_WEEKDAYS = 6
SAME_DECAY = 0.75
LEVEL_DAYS = 14
LEVEL_DECAY = 0.93
SEASON_DAYS = 56
BACKTEST_DAYS = 28
MIN_HISTORY_DAYS = 14


@dataclass
class OutletHistory:
    """Daily units: one row per calendar day, one column per item, NaN when the outlet was closed."""
    units: pd.DataFrame

    @property
    def last_day(self) -> date:
        return self.units.index[-1].date()


def load_history(path, outlet: str) -> OutletHistory | None:
    sales = db.query(path, "SELECT date, item, SUM(quantity) AS q FROM sales WHERE outlet = ? GROUP BY date, item", (outlet,))
    if sales.empty:
        return None
    sales["date"] = pd.to_datetime(sales["date"])
    units = sales.pivot(index="date", columns="item", values="q").fillna(0.0)
    units = units.reindex(pd.date_range(units.index.min(), units.index.max()))  # closed days stay NaN
    # Past festival days are scaled back to normal, so last Diwali does not inflate next week.
    events = db.query(path, "SELECT date, change_pct FROM events WHERE outlet = ?", (outlet,))
    for event in events.itertuples():
        day = pd.Timestamp(event.date)
        if day in units.index:
            units.loc[day] /= 1 + event.change_pct / 100
    for item in units:  # before its first sale an item did not exist, which is not zero demand
        first = (units[item] > 0).idxmax()
        units.loc[units.index < first, item] = np.nan
    return OutletHistory(units)


def weekday_strength(totals: np.ndarray, weekdays: np.ndarray) -> np.ndarray:
    """Outlet-level factor for Monday..Sunday, where 1.0 is an average day."""
    totals, weekdays = totals[-SEASON_DAYS:], weekdays[-SEASON_DAYS:]
    overall = np.nanmean(totals) if np.isfinite(totals).any() else 0
    factors = np.ones(7)
    if overall > 0:
        for day in range(7):
            values = totals[(weekdays == day) & np.isfinite(totals)]
            factors[day] = (values.sum() / overall + 1) / (len(values) + 1)  # one 'average' week of caution
    return np.maximum(factors, 0.05)


def predict(values: np.ndarray, weekdays: np.ndarray, target_weekday: int, outlet_factor: np.ndarray) -> float:
    """Forecast one item from its past daily units (NaN = closed or not yet on the menu)."""
    is_open = np.isfinite(values)
    if not is_open.any():
        return 0.0
    same_days = weekdays == target_weekday
    if same_days[-28:].sum() >= 3 and not (is_open & same_days)[-28:].any() and is_open[-28:].sum() >= 7:
        return 0.0  # the outlet has been closed on this weekday for weeks
    recent, recent_days = values[-SEASON_DAYS:], weekdays[-SEASON_DAYS:]
    mean = np.nanmean(recent) if np.isfinite(recent).any() else 0.0
    factor = outlet_factor.copy()
    if mean > 0:  # blend the item's own weekday pattern with the steadier outlet pattern
        for day in range(7):
            own = recent[(recent_days == day) & np.isfinite(recent)]
            factor[day] = (own.sum() / mean + 4 * outlet_factor[day]) / (len(own) + 4)
    level_values, level_days = values[is_open][-LEVEL_DAYS:], weekdays[is_open][-LEVEL_DAYS:]
    weights = LEVEL_DECAY ** np.arange(len(level_values))[::-1]
    level = (weights * level_values).sum() / max((weights * factor[level_days]).sum(), 1e-9)
    from_level = level * factor[target_weekday]

    same = values[is_open & same_days][-SAME_WEEKDAYS:]
    if not len(same):
        return float(from_level)
    weights = SAME_DECAY ** np.arange(len(same))[::-1]
    from_weekday = (weights * same).sum() / weights.sum()
    trust = len(same) / (len(same) + 6)
    return float(trust * from_weekday + (1 - trust) * from_level)


def backtest(history: OutletHistory, horizon: int = 1, days: int = BACKTEST_DAYS * 2) -> pd.DataFrame:
    """Replay recent days, forecasting each one only from data available `horizon` days earlier."""
    units = history.units
    matrix, weekdays = units.to_numpy(float), units.index.weekday.to_numpy()
    totals = np.where(np.isfinite(matrix).any(axis=1), np.nansum(matrix, axis=1), np.nan)
    naive_gap = 7 * math.ceil(horizon / 7)
    rows = []
    for target in range(max(len(units) - days, MIN_HISTORY_DAYS + horizon - 1), len(units)):
        if np.isnan(totals[target]):
            continue
        known = target - horizon + 1
        factor = weekday_strength(totals[:known], weekdays[:known])
        for column, item in enumerate(units.columns):
            actual = matrix[target, column]
            past = matrix[:known, column]
            if np.isnan(actual) or np.isfinite(past).sum() < 7:
                continue
            naive = matrix[target - naive_gap, column] if target >= naive_gap else np.nan
            rows.append((units.index[target], item, actual, predict(past, weekdays[:known], weekdays[target], factor), naive))
    return pd.DataFrame(rows, columns=["date", "item", "actual", "forecast", "naive"])


def wape(actual: pd.Series, forecast: pd.Series) -> float:
    """Total absolute error as a share of total sales. 0.25 means 25% off on average."""
    total = actual.abs().sum()
    return float((actual - forecast).abs().sum() / total) if total else float("nan")


def accuracy(test: pd.DataFrame, items: list[str] | None = None) -> dict:
    """WAPE for the last four weeks, for both methods on exactly the same item-days."""
    empty = {"model": float("nan"), "naive": float("nan"), "item_days": 0}
    if test.empty:
        return empty
    recent = test[test["date"] > test["date"].max() - pd.Timedelta(days=BACKTEST_DAYS)].dropna()
    if items is not None:
        recent = recent[recent["item"].isin(items)]
    if recent.empty:
        return empty
    return {"model": wape(recent["actual"], recent["forecast"]), "naive": wape(recent["actual"], recent["naive"]),
            "item_days": len(recent)}


def _spread(errors: pd.Series, forecast: float) -> float:
    """Typical miss in units. The floor stops a lucky streak from producing no buffer at all."""
    measured = math.sqrt((errors**2).mean()) if len(errors) else 0.0
    floor = math.sqrt(max(forecast, 0.0))
    return max(measured, 0.7 * floor) if len(errors) >= 7 else max(measured, 1.2 * floor)


def prep_quantity(forecast: float, spread: float, service_level: float) -> int:
    buffer = NormalDist().inv_cdf(min(max(service_level, 0.5), 0.99)) * spread
    return max(0, math.ceil(round(forecast + buffer, 6)))


def service_check(test: pd.DataFrame, service_level: float, items: list[str] | None = None) -> float | None:
    """How often the recommended quantity would really have been enough in the last four weeks.

    Each day's buffer uses only errors from before that day, so this is a fair test.
    """
    if items is not None:
        test = test[test["item"].isin(items)]
    if test.empty:
        return None
    start = test["date"].max() - pd.Timedelta(days=BACKTEST_DAYS)
    enough = []
    for _, group in test.groupby("item"):
        errors = group["actual"] - group["forecast"]
        for position in np.flatnonzero((group["date"] > start).to_numpy()):
            earlier = errors.iloc[max(0, position - BACKTEST_DAYS):position]
            if len(earlier) >= 7:
                row = group.iloc[position]
                enough.append(prep_quantity(row["forecast"], _spread(earlier, row["forecast"]), service_level) >= row["actual"])
    return float(np.mean(enough)) if enough else None


def forecast_day(history: OutletHistory, test: pd.DataFrame, target: date, service_level: float = 0.8,
                 change_pct: float = 0.0) -> pd.DataFrame:
    """Forecast and prep quantity for every item sold in the last four weeks."""
    units = history.units[history.units.index < pd.Timestamp(target)]
    columns = ["item", "forecast", "buffer", "prep", "recent_daily"]
    if units.empty:
        return pd.DataFrame(columns=columns)
    matrix, weekdays = units.to_numpy(float), units.index.weekday.to_numpy()
    totals = np.where(np.isfinite(matrix).any(axis=1), np.nansum(matrix, axis=1), np.nan)
    factor = weekday_strength(totals, weekdays)
    scale = 1 + change_pct / 100
    rows = []
    for column, item in enumerate(units.columns):
        values = matrix[:, column]
        if not np.nansum(values[-28:]):
            continue  # not sold for four weeks: treated as off the menu
        expected = predict(values, weekdays, target.weekday(), factor)
        past = test[test["item"] == item].tail(BACKTEST_DAYS)
        spread = _spread(past["actual"] - past["forecast"], expected)
        prep = prep_quantity(expected * scale, spread * scale, service_level) if expected > 0 else 0
        rows.append((item, expected * scale, max(prep - expected * scale, 0.0), prep, float(np.nanmean(values[-28:]))))
    return pd.DataFrame(rows, columns=columns).sort_values("forecast", ascending=False).reset_index(drop=True)


def average_waste(path, outlet: str, until: date, days: int = 28) -> pd.Series:
    """Units wasted per day over the last four weeks, by item."""
    start = until - timedelta(days=days - 1)
    waste = db.query(path, "SELECT item, SUM(quantity) q FROM wastage WHERE outlet = ? AND date BETWEEN ? AND ? GROUP BY item",
                     (outlet, start.isoformat(), until.isoformat()))
    return waste.set_index("item")["q"].astype(float) / days


def get_event(path, outlet: str, day: date) -> tuple[str, float] | None:
    with db.connect(path) as conn:
        row = conn.execute("SELECT name, change_pct FROM events WHERE outlet = ? AND date = ?", (outlet, day.isoformat())).fetchone()
    return (row["name"], row["change_pct"]) if row else None


def measure_change(path, outlet: str, start: date, end: date) -> float | None:
    """How far units sold from start to end were above or below normal, in percent.

    Normal is the same weekdays in the four weeks before, so a festival on a Sunday is
    compared with Sundays.
    """
    daily = db.query(path, "SELECT date, SUM(quantity) q FROM sales WHERE outlet = ? AND date BETWEEN ? AND ? GROUP BY date",
                     (outlet, (start - timedelta(days=28)).isoformat(), end.isoformat()))
    sold = {date.fromisoformat(d): q for d, q in zip(daily["date"], daily["q"])}
    actual = usual = 0.0
    day = start
    while day <= end:
        earlier = [sold[d] for back in range(1, 9) if (d := day - timedelta(days=7 * back)) in sold and d < start]
        if day in sold and earlier:
            actual, usual = actual + sold[day], usual + float(np.mean(earlier))
        day += timedelta(days=1)
    return None if not usual else max((actual / usual - 1) * 100, -90.0)


def save_past_event(path, outlets: list[str], start: date, end: date, name: str) -> dict[str, float | None]:
    """Mark a past festival with the change measured from sales. Returns the change per outlet."""
    changes = {outlet: measure_change(path, outlet, start, end) for outlet in outlets}
    for outlet, change in changes.items():
        if change is not None:
            for offset in range((end - start).days + 1):
                save_event(path, outlet, start + timedelta(days=offset), name, round(change, 1))
    return changes


def list_events(path) -> pd.DataFrame:
    """One row per event and outlet, with its first and last day."""
    return db.query(path, "SELECT name, outlet, MIN(date) first_day, MAX(date) last_day, AVG(change_pct) change_pct"
                          " FROM events GROUP BY name, outlet, strftime('%Y', date) ORDER BY first_day DESC, outlet")


def delete_event(path, outlet: str, name: str, first_day: str, last_day: str) -> None:
    with db.connect(path) as conn:
        conn.execute("DELETE FROM events WHERE outlet = ? AND name = ? AND date BETWEEN ? AND ?", (outlet, name, first_day, last_day))


def save_event(path, outlet: str, day: date, name: str, change_pct: float) -> None:
    """Save an adjustment. A change of zero removes it."""
    with db.connect(path) as conn:
        conn.execute("DELETE FROM events WHERE outlet = ? AND date = ?", (outlet, day.isoformat()))
        if change_pct:
            conn.execute("INSERT INTO events (date, outlet, name, change_pct) VALUES (?,?,?,?)",
                         (day.isoformat(), outlet, name.strip() or "Event", change_pct))
