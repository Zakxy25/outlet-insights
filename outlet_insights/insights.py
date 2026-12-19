"""Find what matters in the data without being asked.

Two steps, kept apart on purpose:

    findings(path)            code measures everything: changes, patterns, odd days, waste, reviews
    write_briefing(...)       the model picks the most important findings and suggests actions

The model never calculates. A number in its text that is not in the findings causes that text to be
replaced by the standard wording. Without a model the page still works, in the standard wording.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import date, timedelta

import numpy as np
import pandas as pd

from . import db
from .ask import _numbers
from .llm import LLMError
from .parsing import rupees

MIN_DAYS = 14
TOTAL_LIMIT = 3.0  # how many standard errors a change in a total must exceed
ITEM_LIMIT = 4.0   # stricter, because dozens of items are tested at once
MIN_CHANGE = 0.10
AREAS = {"problem": "Needs attention", "opportunity": "Opportunities", "pattern": "Patterns to plan around"}


@dataclass
class Finding:
    key: str
    area: str       # problem, opportunity or pattern
    title: str
    detail: str     # every figure the model may repeat is in the title or here
    action: str     # standard suggestion, used when the model is off
    weekly_value: float = 0.0  # rupees a week at stake, for ranking
    question: str | None = None
    chart: dict | None = None  # {"data", "x", "y", "color", "money", "type"}


@dataclass
class Analysis:
    start: date
    end: date
    findings: list[Finding] = field(default_factory=list)
    gaps: list[str] = field(default_factory=list)  # what the data cannot show, and how to fix it
    outlets: list[str] = field(default_factory=list)


@dataclass
class Briefing:
    actions: dict[str, str]  # finding key -> suggested action, most important first
    method: str              # "ai" or "standard"


# ------------------------------------------------------------------ measuring

def compare(values: pd.Series, recent: pd.DatetimeIndex, earlier: pd.DatetimeIndex) -> tuple[float, float, float] | None:
    """(earlier level, recent level, change in standard errors) of a daily series.

    Each weekday counts equally, so a period with an extra Sunday does not look better, and noise
    is measured around the weekday averages.
    """
    now, before = values.reindex(recent).dropna(), values.reindex(earlier).dropna()
    now_days, before_days = now.groupby(now.index.weekday), before.groupby(before.index.weekday)
    shared = sorted(set(now_days.groups) & set(before_days.groups))
    if len(shared) < 5 or len(now) + len(before) < len(shared) * 2 + 5:
        return None
    level_now, level_before = now_days.mean()[shared].mean(), before_days.mean()[shared].mean()
    noise = np.concatenate([now - now_days.transform("mean"), before - before_days.transform("mean")])
    spread = np.sqrt((noise ** 2).sum() / max(len(noise) - 2 * len(shared), 1))
    error = max(spread * np.sqrt(1 / len(now) + 1 / len(before)), 1e-9)
    return float(level_before), float(level_now), float((level_now - level_before) / error)


def unusual_days(revenue: pd.Series) -> pd.Series:
    """Days far from the usual level of their weekday, as a share above (+) or below (-) it."""
    ratios = {}
    for day in revenue.index:
        near = [revenue.get(day + timedelta(days=7 * k)) for k in range(-4, 5) if k]
        near = [v for v in near if v is not None and not pd.isna(v)]
        if len(near) >= 3 and np.median(near) > 0:
            ratios[day] = revenue[day] / np.median(near) - 1
    ratios = pd.Series(ratios, dtype=float)
    if len(ratios) < MIN_DAYS:
        return ratios.iloc[:0]
    spread = max(1.4826 * (ratios - ratios.median()).abs().median(), 0.05)
    return ratios[(ratios.abs() > 0.25) & ((ratios - ratios.median()).abs() > 3.5 * spread)]


def _runs(days) -> list[tuple[pd.Timestamp, pd.Timestamp]]:
    """Group days into stretches, allowing one ordinary day in between."""
    runs: list[list[pd.Timestamp]] = []
    for day in sorted(days):
        if runs and (day - runs[-1][1]).days <= 2:
            runs[-1][1] = day
        else:
            runs.append([day, day])
    return [(a, b) for a, b in runs]


def _span(a, b) -> str:
    if a == b:
        return f"{a.day} {a:%b}"
    return f"{a.day} to {b.day} {b:%b}" if a.month == b.month else f"{a.day} {a:%b} to {b.day} {b:%b}"


def _pct(now: float, before: float) -> str:
    return f"{abs(now / before - 1):.0%}"


def _join(parts: list[str]) -> str:
    return parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " and " + parts[-1]


def _clock(hour: int) -> str:
    hour %= 24
    return f"{(hour - 1) % 12 + 1} {'am' if hour < 12 else 'pm'}"


class _Data:
    """Daily tables shared by the checks below."""

    def __init__(self, path):
        self.path = path
        sales = db.query(path, "SELECT date, outlet, item, SUM(quantity) units, SUM(amount) revenue FROM sales GROUP BY date, outlet, item")
        sales["date"] = pd.to_datetime(sales["date"])
        self.sales = sales
        self.end, self.first = sales["date"].max(), sales["date"].min()
        self.outlets = [o for o in db.outlets(path) if o in set(sales["outlet"])]
        self.daily = sales.groupby(["date", "outlet"])["revenue"].sum(min_count=1).unstack()[self.outlets]
        days = (self.end - self.first).days + 1
        self.window = 28 if days >= 56 else 14 if days >= 28 else 0
        # Items drift slowly with the season, so they are compared with two months earlier when possible.
        self.item_gap = 28 if days >= 84 else 0
        self.recent_start = self.end - timedelta(days=(self.window or 28) - 1)
        events = db.query(path, "SELECT date, outlet FROM events")
        self.marked = {o: set(pd.to_datetime(g["date"])) for o, g in events.groupby("outlet")}
        self.odd = {o: unusual_days(self.daily[o].dropna()) for o in self.outlets}

    def windows(self, outlets: list[str], gap: int = 0) -> tuple[pd.DatetimeIndex, pd.DatetimeIndex]:
        """Recent and earlier days, without festivals and other exceptional days."""
        leave_out = set()
        for o in outlets:
            leave_out |= self.marked.get(o, set()) | set(self.odd[o].index)
        recent = pd.date_range(self.recent_start, self.end)
        earlier = pd.date_range(self.recent_start - timedelta(days=self.window + gap), self.recent_start - timedelta(days=gap + 1))
        return (pd.DatetimeIndex([d for d in recent if d not in leave_out]),
                pd.DatetimeIndex([d for d in earlier if d not in leave_out]))

    @property
    def label(self) -> str:
        return f"the last {self.window // 7} weeks against the {self.window // 7} weeks before"


# ------------------------------------------------------------------- checks

def _revenue_change(d: _Data) -> list[Finding]:
    found = []
    for outlet in d.outlets if d.window else []:
        result = compare(d.daily[outlet], *d.windows([outlet]))
        if not result or result[0] <= 0:
            continue
        before, now, strength = result
        if abs(strength) < TOTAL_LIMIT or abs(now / before - 1) < 0.05:
            continue
        up = now > before
        chart = d.daily[[outlet]].loc[d.recent_start - timedelta(days=d.window):].rename_axis(columns="outlet").stack().rename("revenue").reset_index()
        found.append(Finding(
            f"revenue-{outlet}", "opportunity" if up else "problem", f"{outlet}: revenue is {'up' if up else 'down'} {_pct(now, before)}",
            f"An ordinary day brought {rupees(now)}, compared with {rupees(before)} ({d.label}, exceptional days left out).",
            "See which items and hours grew, and make sure stock and staff keep up." if up else
            "Compare the falling items and quiet hours with the weeks before, and ask staff what changed.",
            abs(now - before) * 7, f"What was the daily revenue at {outlet} over the last 8 weeks?",
            {"data": chart, "x": "date", "y": "revenue", "color": "outlet", "money": True, "type": "line"}))
    return found


def _item_changes(d: _Data) -> list[Finding]:
    if not d.window:
        return []
    recent, earlier = d.windows(d.outlets, d.item_gap)
    label = "the last 4 weeks against the same length two months earlier" if d.item_gap else d.label
    units = d.sales.groupby(["date", "item"])["units"].sum().unstack().reindex(pd.date_range(d.first, d.end))
    open_days = d.sales["date"].unique()
    units.loc[units.index.isin(open_days)] = units.loc[units.index.isin(open_days)].fillna(0)
    price = d.sales.groupby("item")["revenue"].sum() / d.sales.groupby("item")["units"].sum()
    moves = []
    for item in units:
        result = compare(units[item], recent, earlier)
        if result and result[0] >= 1 and abs(result[2]) >= ITEM_LIMIT and abs(result[1] / result[0] - 1) >= MIN_CHANGE:
            worth = price.get(item)
            moves.append((item, *result[:2], 0.0 if pd.isna(worth) else float((result[1] - result[0]) * 7 * worth)))
    found = []
    for up in (False, True):
        chosen = sorted((m for m in moves if (m[2] > m[1]) == up), key=lambda m: -abs(m[3]))[:4]
        if not chosen:
            continue
        parts = [f"{item} from {before:.0f} to {now:.0f} a day ({'+' if up else '-'}{_pct(now, before)})" for item, before, now, _ in chosen]
        chart = pd.DataFrame([(i, when, round(v, 1)) for i, before, now, _ in chosen for when, v in (("Before", before), ("Now", now))],
                             columns=["item", "period", "units a day"])
        worth = sum(abs(m[3]) for m in chosen)
        names = _join([m[0] for m in chosen[:2]] + ([f"{len(chosen) - 2} more"] if len(chosen) > 2 else []))
        found.append(Finding(
            "items-up" if up else "items-down", "opportunity" if up else "problem",
            f"Selling {'more' if up else 'less'}: {names}",
            f"{'; '.join(parts)}. That is about {rupees(round(worth, -2))} a week {'more' if up else 'less'} ({label}).",
            "Prepare more of these and keep them visible at the counter." if up else
            "Check whether the season explains it. If not, check quality, price and availability, and prepare less until sales recover.",
            worth, f"How many {chosen[0][0]} were sold per week?",
            {"data": chart, "x": "item", "y": "units a day", "color": "period", "money": False, "type": "bar"}))
    return found


def _odd_days(d: _Data) -> list[Finding]:
    stretches: dict[tuple, list] = {}
    for outlet in d.outlets:
        odd = d.odd[outlet][~d.odd[outlet].index.isin(d.marked.get(outlet, set()))]
        for up in (True, False):
            for a, b in _runs(odd[(odd > 0) == up].index):
                stretches.setdefault((a, b, up), []).append((outlet, odd[a:b].mean(), (d.daily[outlet][a:b] * (1 - 1 / (1 + odd[a:b]))).sum()))
    # Join stretches that overlap between outlets, such as a festival felt at both.
    merged: list[list] = []
    for (a, b, up), rows in sorted(stretches.items(), key=lambda s: s[0][0]):
        if merged and merged[-1][2] == up and (a - merged[-1][1]).days <= 1:
            merged[-1][1] = max(merged[-1][1], b)
            merged[-1][3] += rows
        else:
            merged.append([a, b, up, list(rows)])
    merged.sort(key=lambda m: -abs(sum(r[2] for r in m[3])))
    found = []
    for a, b, up, rows in merged[:2]:
        per_outlet = {o: float(np.mean([r[1] for r in rows if r[0] == o])) for o in dict.fromkeys(r[0] for r in rows)}
        where = _join([f"{o} ({abs(change):.0%} {'above' if change > 0 else 'below'} normal)" for o, change in per_outlet.items()])
        chart = d.daily.loc[a - timedelta(days=10): b + timedelta(days=10)].rename_axis(columns="outlet").stack().rename("revenue").reset_index()
        found.append(Finding(
            f"days-{a:%Y-%m-%d}", "pattern" if up else "problem", f"Unusually {'busy' if up else 'quiet'}: {_span(a, b)}",
            f"Revenue was far from the usual level for those weekdays at {where}.",
            "If this was a festival or event, mark it under Demand forecast, Past festivals and events. It then stops distorting the forecast and helps you plan the next one."
            if up else "Check whether the shop closed early or the billing system missed sales. Import those days again if bills are missing.",
            0.0, None, {"data": chart, "x": "date", "y": "revenue", "color": "outlet", "money": True, "type": "line"}))
    return found


def _missing_days(d: _Data) -> list[Finding]:
    found = []
    for outlet in d.outlets:
        days = d.daily[outlet]
        sold = d.sales[d.sales["outlet"] == outlet]["date"]
        expected = pd.date_range(sold.min(), sold.max())
        closed = expected.difference(pd.DatetimeIndex(sold.unique()))
        weekly = {w for w in range(7) if (expected.weekday == w).sum() and (closed.weekday == w).sum() / (expected.weekday == w).sum() > 0.7}
        closed = [c for c in closed if c.weekday() not in weekly]  # a weekly holiday is not a gap
        if closed:
            shown = _join([_span(a, b) for a, b in _runs(closed)[:3]])
            found.append(Finding(
                f"missing-{outlet}", "problem", f"{outlet}: no sales recorded on {len(closed)} {'day' if len(closed) == 1 else 'days'}",
                f"The gap covers {shown}. An ordinary day brings about {rupees(days.median())}.",
                "If the shop was open, export those days from the billing system again and import them.", float(days.median() or 0)))
    return found


def _busy_times(d: _Data) -> list[Finding]:
    found = []
    ordinary = d.daily.sum(axis=1, min_count=1)
    skip = {day for o in d.outlets for day in set(d.odd[o].index) | d.marked.get(o, set())}
    ordinary = ordinary[[day not in skip for day in ordinary.index]]
    by_day = ordinary.groupby(ordinary.index.weekday).mean()
    if len(by_day) >= 5 and by_day.min() > 0 and by_day.max() / by_day.min() > 1.15:
        top, low = by_day.idxmax(), by_day.idxmin()
        chart = by_day.rename(index=dict(enumerate(db.WEEKDAYS))).rename_axis("weekday").rename("revenue").reset_index()
        found.append(Finding(
            "weekdays", "pattern", f"{db.WEEKDAYS[top]} earns {by_day[top] / by_day[low] - 1:.0%} more than {db.WEEKDAYS[low]}",
            f"An average {db.WEEKDAYS[top]} brings {rupees(by_day[top])} and an average {db.WEEKDAYS[low]} {rupees(by_day[low])}, all outlets together.",
            f"Move staff hours and fresh preparation from {db.WEEKDAYS[low]} to {db.WEEKDAYS[top]}, and try offers on the quiet day.",
            0.0, "What is the average revenue for each weekday?", {"data": chart, "x": "weekday", "y": "revenue", "color": None, "money": True, "type": "bar"}))

    hours = db.query(d.path, "SELECT outlet, hour, COUNT(DISTINCT COALESCE(order_id, sale_id)) orders FROM sales WHERE hour IS NOT NULL GROUP BY outlet, hour")
    parts, starts = [], {}
    for outlet in d.outlets:
        by_hour = hours[hours["outlet"] == outlet].set_index("hour")["orders"].reindex(range(24), fill_value=0)
        if by_hour.sum() < 100 or (by_hour > 0).sum() < 5:
            continue
        blocks = by_hour.rolling(3).sum().shift(-2)
        starts[outlet] = int(blocks.idxmax())
        parts.append(f"{outlet} takes {blocks.max() / by_hour.sum():.0%} of its orders from {_clock(starts[outlet])} to {_clock(starts[outlet] + 3)}")
    if parts:
        same = len(set(starts.values())) == 1
        start = next(iter(starts.values()))
        found.append(Finding(
            "hours", "pattern", f"The rush is {_clock(start)} to {_clock(start + 3)}" if same else "Each outlet has its own rush hours",
            ". ".join(parts) + ".", "Finish preparation before the rush and avoid staff breaks during it.", 0.0, "How many orders are there in each hour at each outlet?",
            {"data": hours[hours["outlet"].isin(starts)], "x": "hour", "y": "orders", "color": "outlet", "money": False, "type": "bar"}))
    return found


def _bills(d: _Data) -> list[Finding]:
    """Bill size per outlet, channel shifts, and items that are often bought together."""
    found = []
    lines = db.query(d.path, "SELECT date, outlet, order_id, item, amount, channel FROM sales WHERE date >= ?",
                     ((d.recent_start - timedelta(days=d.window)).date().isoformat(),))
    lines["date"] = pd.to_datetime(lines["date"])
    recent = lines[lines["date"] >= d.recent_start]
    bills = recent.dropna(subset=["order_id"]).groupby(["outlet", "order_id"])["amount"].sum(min_count=1).dropna()
    if len(d.outlets) > 1 and len(bills):
        stats = bills.groupby("outlet").agg(["mean", "std", "count"])
        stats = stats[stats["count"] >= 100]
        if len(stats) > 1:
            high, low = stats["mean"].idxmax(), stats["mean"].idxmin()
            error = np.sqrt(stats.loc[[high, low], "std"].pow(2).div(stats.loc[[high, low], "count"]).sum())
            gap = stats.loc[high, "mean"] - stats.loc[low, "mean"]
            if gap / error > TOTAL_LIMIT and gap / stats.loc[low, "mean"] >= MIN_CHANGE:
                found.append(Finding(
                    "bill-size", "opportunity", f"Bills are {_pct(stats.loc[high, 'mean'], stats.loc[low, 'mean'])} larger at {high}",
                    f"The average bill is {rupees(stats.loc[high, 'mean'])} at {high} and {rupees(stats.loc[low, 'mean'])} at {low}, over the last {(d.end - d.recent_start).days + 1} days.",
                    f"See which add-ons sell at {high} and offer them at the counter in {low}.",
                    0.0, "What is the average bill value at each outlet?"))

    if d.window and lines["channel"].nunique() > 1:
        share = lines.groupby(["date", "channel"])["amount"].sum().unstack(fill_value=0)
        share = share.div(share.sum(axis=1), axis=0)
        moves = []
        for channel in share:
            result = compare(share[channel], *d.windows(d.outlets))
            if result and abs(result[2]) >= ITEM_LIMIT and abs(result[1] - result[0]) >= 0.04:
                moves.append((channel, *result[:2]))
        if moves:
            channel, before, now = max(moves, key=lambda m: abs(m[2] - m[1]))
            found.append(Finding(
                "channel", "pattern", f"{channel} is a {'larger' if now > before else 'smaller'} part of sales",
                f"{channel} moved from {before:.0%} to {now:.0%} of revenue ({d.label}).",
                "Check the commission and packaging cost of each channel before pushing it further.", 0.0, "What is the revenue by channel this month?"))

    baskets = recent.dropna(subset=["order_id"])[["order_id", "item"]].drop_duplicates()
    total = baskets["order_id"].nunique()
    if total >= 300:
        counts = baskets["item"].value_counts()
        common = baskets[baskets["item"].isin(counts[counts >= 50].index)]
        pairs = common.merge(common, on="order_id")
        pairs = pairs[pairs["item_x"] < pairs["item_y"]].groupby(["item_x", "item_y"]).size()
        best = None
        for (a, b), together in pairs.items():
            expected = counts[a] * counts[b] / total
            if together >= 30 and together / expected >= 1.5 and (together - expected) / np.sqrt(expected) >= 5:
                if best is None or together - expected > best[2] - best[3]:
                    best = (a, b, together, expected)
        if best:
            a, b, together, expected = best
            found.append(Finding(
                "pairs", "opportunity", f"{a} and {b} sell together",
                f"They were on the same bill {together} times in the last {(d.end - d.recent_start).days + 1} days, against about {expected:.0f} expected by chance.",
                "Offer them as a combo and suggest the second item when the first is ordered."))
    return found


def _menu(d: _Data) -> list[Finding]:
    recent = d.sales[d.sales["date"] >= d.recent_start]
    revenue = recent.groupby("item")["revenue"].sum().sort_values(ascending=False)
    total = revenue.sum()
    if len(revenue) < 10 or total <= 0:
        return []
    top, weakest = revenue.head(5), revenue.tail(3)
    return [Finding(
        "menu", "pattern", f"Five items bring {top.sum() / total:.0%} of revenue",
        f"They are {_join(list(top.index))}. The weakest of {len(revenue)} items are {_join([f'{i} ({v / total:.1%})' for i, v in weakest.items()])}, over the last {(d.end - d.recent_start).days + 1} days.",
        "Never run out of the top five. Review whether the weakest items earn their place on the menu.",
        0.0, "Which 10 items have the highest revenue this month?",
        {"data": top.rename("revenue").reset_index(), "x": "item", "y": "revenue", "color": None, "money": True, "type": "hbar"})]


def _waste(d: _Data) -> list[Finding]:
    start, days = d.recent_start.date().isoformat(), (d.end - d.recent_start).days + 1
    waste = db.query(d.path, "SELECT outlet, item, SUM(quantity) units, SUM(waste_value) value FROM wastage"
                             " WHERE date BETWEEN ? AND ? GROUP BY outlet, item", (start, d.end.date().isoformat())).dropna(subset=["value"])
    if waste.empty or waste["value"].sum() <= 0:
        return []
    found = []
    revenue = d.daily[d.daily.index >= d.recent_start].sum()
    by_outlet = waste.groupby("outlet")["value"].sum()
    share = {o: by_outlet.get(o, 0) / revenue[o] for o in d.outlets if revenue[o] > 0 and by_outlet.get(o, 0) > 0}
    if len(share) > 1:
        high, low = max(share, key=share.get), min(share, key=share.get)
        if share[high] >= 1.5 * share[low]:
            extra = (share[high] - share[low]) * revenue[high] / days * 7
            found.append(Finding(
                "waste-gap", "problem", f"{high} wastes {share[high] / share[low]:.1f} times as much as {low}",
                f"Waste costs {share[high]:.1%} of revenue at {high} and {share[low]:.1%} at {low}, over the last {days} days. Matching {low} would save about {rupees(round(extra, -1))} a week.",
                f"Use the preparation list on the Demand forecast page at {high}, starting with its most wasted items.",
                extra, "What is the waste value at each outlet this month?"))
    items = waste.groupby("item")[["value", "units"]].sum().sort_values("value", ascending=False).head(3)
    total = waste["value"].sum()
    found.append(Finding(
        "waste-items", "problem", f"{items.index[0]} is the most expensive waste",
        f"{_join([f'{i} cost {rupees(r.value)} ({r.units:.0f} units)' for i, r in items.iterrows()])} in the last {days} days. All waste cost {rupees(total)}.",
        "Prepare these in smaller batches through the day instead of all at once.", float(items["value"].sum()) / days * 7,
        "Which 10 items have the highest waste value this month?",
        {"data": items["value"].rename("waste value").reset_index(), "x": "item", "y": "waste value", "color": None, "money": True, "type": "hbar"}))
    return found


def _reviews(d: _Data) -> list[Finding]:
    reviews = db.query(d.path, "SELECT review_id, date, outlet, rating, analyzed_at FROM reviews")
    if reviews.empty:
        return []
    last = pd.to_datetime(reviews["date"]).max()
    reviews["recent"] = pd.to_datetime(reviews["date"]) > last - timedelta(days=35)
    themes = db.query(d.path, "SELECT review_id, theme FROM review_themes WHERE sentiment = 'negative'")
    found = []
    for outlet, group in reviews[reviews["analyzed_at"].notna()].groupby("outlet"):
        sizes = group["recent"].value_counts()
        if min(sizes.get(True, 0), sizes.get(False, 0)) < 20:
            continue
        joined = group.merge(themes, on="review_id")
        for theme, hits in joined.groupby("theme"):
            now_n, before_n = int(hits["recent"].sum()), int((~hits["recent"]).sum())
            now, before = now_n / sizes[True], before_n / sizes[False]
            pooled = len(hits) / len(group)
            error = np.sqrt(pooled * (1 - pooled) * (1 / sizes[True] + 1 / sizes[False]))
            if now_n >= 5 and now > before and error and (now - before) / error >= 2.6:
                found.append(Finding(
                    f"complaints-{outlet}-{theme}", "problem", f"{outlet}: more complaints about {theme}",
                    f"{now:.0%} of reviews complain about {theme} in the last 5 weeks, up from {before:.0%} before ({now_n} of {sizes[True]} reviews).",
                    "Read these reviews on the Customer reviews page and agree one fix with the outlet manager.", 0.0,
                    f"How many complaints are there for each theme at {outlet}?"))
    for outlet, group in reviews.dropna(subset=["rating"]).groupby("outlet"):
        now, before = group[group["recent"]]["rating"], group[~group["recent"]]["rating"]
        if min(len(now), len(before)) < 20:
            continue
        error = np.sqrt(now.var() / len(now) + before.var() / len(before))
        if error and (now.mean() - before.mean()) / error <= -TOTAL_LIMIT:
            found.append(Finding(
                f"rating-{outlet}", "problem", f"{outlet}: the rating fell to {now.mean():.1f}",
                f"The average rating was {before.mean():.1f} before and is {now.mean():.1f} in the last 5 weeks ({len(now)} reviews).",
                "Look at the most common complaints of these weeks first.", 0.0, f"What is the average rating per month at {outlet}?"))
    return found


CHECKS = (_revenue_change, _item_changes, _waste, _reviews, _missing_days, _odd_days, _bills, _menu, _busy_times)


def analyse(path) -> Analysis | None:
    """Run every check. None when there are no sales yet."""
    if db.query(path, "SELECT 1 FROM sales LIMIT 1").empty:
        return None
    data = _Data(path)
    result = Analysis(data.first.date(), data.end.date(), outlets=data.outlets)
    days = (data.end - data.first).days + 1
    facts = db.query(path, "SELECT COUNT(*) n, COUNT(amount) priced, COUNT(hour) timed, COUNT(order_id) billed FROM sales").iloc[0]
    if days < MIN_DAYS:
        result.gaps.append(f"Only {days} days of sales are stored. At least {MIN_DAYS} are needed for patterns and 28 for changes.")
        return result
    if not data.window:
        result.gaps.append(f"{days} days of sales are stored. Changes over time need at least 28.")
    if facts["priced"] == 0:
        result.gaps.append("The sales have no amounts, so nothing about revenue can be worked out.")
        result.findings = _item_changes(data) if data.window else []
        return result
    if facts["timed"] == 0:
        result.gaps.append("The sales have no times, so rush hours are unknown. Include the bill time in the export.")
    if facts["billed"] == 0:
        result.gaps.append("The sales have no bill numbers, so bill size and combinations are unknown.")
    waste = db.query(path, "SELECT COUNT(*) n, COUNT(waste_value) priced FROM wastage").iloc[0]
    if waste["n"] == 0:
        result.gaps.append("No wastage is recorded, so food cost losses are not covered.")
    elif waste["priced"] < waste["n"]:
        result.gaps.append("Some waste has no cost. Import the item list with costs.")
    reviews = db.query(path, "SELECT COUNT(*) n, COUNT(analyzed_at) done FROM reviews").iloc[0]
    if reviews["n"] == 0:
        result.gaps.append("No customer reviews are stored.")
    elif reviews["done"] < reviews["n"]:
        result.gaps.append(f"{reviews['n'] - reviews['done']:,} reviews have not been sorted into themes yet. Do this on the Customer reviews page.")
    for check in CHECKS:
        result.findings += check(data)
    order = list(AREAS)
    result.findings.sort(key=lambda f: (order.index(f.area), -f.weekly_value))
    return result


# ------------------------------------------------------------------- briefing

def standard_briefing(analysis: Analysis) -> Briefing:
    return Briefing({f.key: f.action for f in analysis.findings[:3]}, "standard")


def _supported(text: str, source: str) -> bool:
    allowed = _numbers(source)
    return all(any(abs(n - a) < 0.005 for a in allowed) for n in _numbers(text))


# Claims the data cannot back up: causes, profit and promised results.
_OVERREACH = re.compile(r"\b(because|due to|caused?|thanks to|profits?|profitab\w*|losing money|loss(?:es)?|will (?:increase|save|improve|reduce|boost)|guarantee\w*)\b", re.I)


def _usable_action(text: str, finding: Finding, outlets: list[str]) -> bool:
    """One plain step. New numbers are refused: models like to turn a measured change into a sales target."""
    fact = f"{finding.title} {finding.detail}".lower()
    if any(o.lower() in text.lower() and o.lower() not in fact for o in outlets):
        return False  # blames an outlet that the fact does not mention
    names = " ".join(re.findall(r"[A-Z]\w* \d+", finding.title + " " + finding.detail))  # 'Outlet 2' is a name
    return 15 <= len(text) <= 260 and _supported(text, names) and not re.search("[%₹]", text) and not _OVERREACH.search(text)


def write_briefing(analysis: Analysis, client) -> Briefing:
    """Let the model choose what matters most. Anything it gets wrong falls back to standard wording."""
    standard = standard_briefing(analysis)
    if client is None or not analysis.findings:
        return standard
    ids = {f"F{n}": f for n, f in enumerate(analysis.findings, start=1)}
    listed = "\n".join(f"{i} [{AREAS[f.area]}] {f.title}. {f.detail} Usual step: {f.action}" for i, f in ids.items())
    wanted = min(3, len(ids))
    schema = {"type": "object", "required": ["priorities"], "properties": {
        "priorities": {"type": "array", "minItems": wanted, "maxItems": wanted, "items": {
            "type": "object", "required": ["id", "action"],
            "properties": {"id": {"type": "string", "enum": list(ids)}, "action": {"type": "string"}}}}}}
    prompt = f"""You advise the owner of a small cafe business. These facts were measured from the owner's data:

{listed}

Choose the {wanted} different facts the owner should act on first. Prefer growing problems with customers and the largest amounts of money. Choose different subjects.
For each, write an action: one sentence of at most 25 words that says who should do what this week. Name the outlet and items. Make the usual step more specific to this fact.
Good: "Ask the manager at Tech Park to bake muffins in two smaller batches and note what is left at closing."
Bad: "Increase muffin sales by 20%." (a wish, not a step)

Rules: use only these facts. Write no numbers. Name an outlet only if the fact itself names it. The facts show what happened, not why, so state no causes. Nothing is known about profit or losses. Promise no results. Do not mention ids such as F1.
Return JSON."""
    try:
        reply = client.chat_json([{"role": "user", "content": prompt}], schema, 600)
    except LLMError:
        return standard
    actions: dict[str, str] = {}
    for entry in reply.get("priorities") if isinstance(reply.get("priorities"), list) else []:
        finding = ids.get(str(entry.get("id"))) if isinstance(entry, dict) else None
        if finding is None or finding.key in actions:
            continue
        text = " ".join(str(entry.get("action") or "").split())
        actions[finding.key] = text if _usable_action(text, finding, analysis.outlets) else finding.action
    if not actions:
        return standard
    return Briefing(actions, "ai")


def fingerprint(path) -> str:
    """Changes when the data changes, so that a saved briefing is never shown for other data."""
    with db.connect(path) as conn:
        parts = [tuple(conn.execute(sql).fetchone()) for sql in (
            "SELECT COUNT(*), MAX(sale_id), MAX(date), SUM(amount) FROM sales", "SELECT COUNT(*), MAX(wastage_id), SUM(waste_value) FROM wastage",
            "SELECT COUNT(*), COUNT(analyzed_at), MAX(review_id) FROM reviews", "SELECT COUNT(*), SUM(change_pct) FROM events")]
    return repr((2, parts, db.outlets(path)))


def save_briefing(path, briefing: Briefing) -> None:
    with db.connect(path) as conn:
        conn.execute("DELETE FROM briefings")
        conn.execute("INSERT INTO briefings VALUES (?, ?, ?)", (fingerprint(path), db.now_text(), json.dumps(vars(briefing))))


def load_briefing(path) -> Briefing | None:
    with db.connect(path) as conn:
        row = conn.execute("SELECT content FROM briefings WHERE fingerprint = ?", (fingerprint(path),)).fetchone()
    return Briefing(**json.loads(row["content"])) if row else None


def as_markdown(analysis: Analysis, briefing: Briefing) -> str:
    """The whole page as text, to download or send to a manager."""
    by_key = {f.key: f for f in analysis.findings}
    lines = ["# What the data shows", "", f"Sales from {analysis.start} to {analysis.end}.", "", "## Start here", ""]
    for number, (key, action) in enumerate(briefing.actions.items(), start=1):
        if key in by_key:
            lines += [f"{number}. **{by_key[key].title}.** {by_key[key].detail}", f"   Suggested action: {action}", ""]
    for area, heading in AREAS.items():
        rows = [f for f in analysis.findings if f.area == area]
        if rows:
            lines += [f"## {heading}", "", *(f"- **{f.title}.** {f.detail}" for f in rows), ""]
    if analysis.gaps:
        lines += ["## What the data cannot show yet", "", *(f"- {g}" for g in analysis.gaps), ""]
    source = "chosen and worded by the local AI model" if briefing.method == "ai" else "chosen by fixed rules"
    return "\n".join(lines + [f"Figures are calculated from the data. The priorities were {source}."])
