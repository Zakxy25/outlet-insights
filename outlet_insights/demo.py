"""Realistic, fully invented demo data, so real figures never need to be shown.

The generator is seeded: the same end date always gives the same database, which is
what makes the question-answering evaluation in scripts/ repeatable.
"""

from __future__ import annotations

import os
import sqlite3
from datetime import date, datetime, timedelta
from pathlib import Path

import numpy as np

from . import db
from .config import WEEKDAYS

DEMO_OUTLETS = ["City Mall", "Tech Park"]
DAYS = 120

# item: (category, price, unit cost, popularity, is_perishable, morning share)
MENU = {
    "Cappuccino": ("Hot Coffee", 190, 52, 13, 0, 0.5),
    "Cafe Latte": ("Hot Coffee", 200, 56, 10, 0, 0.5),
    "Americano": ("Hot Coffee", 170, 34, 6, 0, 0.6),
    "Espresso": ("Hot Coffee", 130, 28, 3, 0, 0.6),
    "Masala Chai": ("Tea", 120, 24, 7, 0, 0.45),
    "Green Tea": ("Tea", 130, 20, 2, 0, 0.5),
    "Cold Coffee": ("Cold Beverages", 220, 64, 11, 0, 0.2),
    "Iced Latte": ("Cold Beverages", 230, 66, 6, 0, 0.25),
    "Peach Iced Tea": ("Cold Beverages", 190, 42, 4, 0, 0.2),
    "Chocolate Frappe": ("Cold Beverages", 260, 82, 5, 0, 0.15),
    "Paneer Tikka Sandwich": ("Sandwiches", 230, 88, 7, 1, 0.35),
    "Chicken Club Sandwich": ("Sandwiches", 260, 104, 6, 1, 0.3),
    "Veg Grilled Sandwich": ("Sandwiches", 190, 66, 5, 1, 0.45),
    "Butter Croissant": ("Bakery", 140, 48, 6, 1, 0.7),
    "Chocolate Muffin": ("Bakery", 150, 50, 5, 1, 0.35),
    "Banana Walnut Cake": ("Bakery", 160, 54, 3, 1, 0.35),
    "Chocolate Truffle Pastry": ("Desserts", 210, 78, 5, 1, 0.1),
    "Blueberry Cheesecake": ("Desserts", 270, 108, 3, 1, 0.1),
    "Veg Puff": ("Snacks", 90, 30, 6, 1, 0.4),
    "Choco Chip Cookie": ("Snacks", 90, 26, 4, 0, 0.3),
}

# Monday..Sunday: a mall peaks at the weekend, an office park on weekdays.
WEEKDAY_LEVEL = {
    "City Mall": [0.80, 0.82, 0.88, 0.92, 1.10, 1.45, 1.50],
    "Tech Park": [1.12, 1.18, 1.20, 1.15, 1.05, 0.55, 0.45],
}
BASE_BILLS = {"City Mall": 78, "Tech Park": 64}
HOURS = np.arange(9, 22)
MORNING = np.array([6, 9, 10, 7, 4, 2, 1, 0, 0, 0, 0, 0, 0], dtype=float)
EVENING = np.array([0, 0, 1, 3, 5, 5, 5, 8, 10, 10, 8, 5, 2], dtype=float)
PAYMENT = (["UPI", "Card", "Cash"], [0.62, 0.23, 0.15])
CHANNELS = ["Dine-in", "Takeaway", "Swiggy", "Zomato"]

REVIEWS = [
    (5, "Best cappuccino in the area, strong and perfectly hot."),
    (5, "Staff was so polite and remembered my order. Lovely place to sit and work."),
    (5, "Quick service even during office rush. Cold coffee was superb."),
    (5, "Very clean cafe, comfortable seating and great latte."),
    (4, "Good coffee and friendly staff. Prices are slightly high."),
    (4, "Paneer tikka sandwich was fresh and filling. Nice music too."),
    (4, "Delivery was on time and the packing was neat, no spills."),
    (4, "Nice ambience for meetings. Wifi worked well."),
    (3, "Coffee is fine but the sandwich was cold in the middle."),
    (3, "Okay experience. Had to wait 20 minutes for two coffees."),
    (3, "Decent place but overpriced for the portion size."),
    (2, "Ordered a latte and got an americano. Had to send it back."),
    (2, "Tables were sticky and nobody came to clean them."),
    (2, "Very slow service, only one person at the counter."),
    (2, "The croissant was stale and dry. Expected better."),
    (1, "Cold coffee leaked everywhere, packaging was terrible. One item missing too."),
    (1, "Rude staff at the billing counter. Not coming back."),
    (1, "Waited 35 minutes and the order was still wrong."),
    (5, "Chocolate truffle pastry is amazing, must try."),
    (4, "Good value combo and quick takeaway."),
]
QUESTIONS = [
    "Which are the top 5 items by revenue this month?",
    "How much did we waste last week by reason?",
    "What were total sales by outlet last week?",
    "Show daily revenue for the last 30 days",
    "Which hour is busiest at Tech Park?",
]


def build_demo(path: Path | str, end: date | None = None, days: int = DAYS, seed: int = 7) -> None:
    """Create the demo database from scratch, replacing it only once it is complete."""
    path = Path(path)
    temp = path.with_suffix(".building")
    temp.unlink(missing_ok=True)
    end = end or date.today() - timedelta(days=1)
    rng = np.random.default_rng(seed)
    db.init_db(temp)
    dates = [end - timedelta(days=i) for i in range(days - 1, -1, -1)]
    with db.connect(temp) as conn:
        conn.executemany(
            "UPDATE outlets SET outlet = ? WHERE outlet_id = ?",
            [(name, i) for i, name in enumerate(DEMO_OUTLETS, start=1)],
        )
        conn.executemany(
            "INSERT INTO items (item, category, unit_cost, is_perishable) VALUES (?, ?, ?, ?)",
            [(item, m[0], m[2], m[4]) for item, m in MENU.items()],
        )
        _sales(conn, rng, dates)
        _wastage(conn, rng, dates)
        _reviews(conn, rng, dates)
        _usage(conn, rng, end)
        conn.execute("UPDATE meta SET value = ? WHERE key = 'started_on'",
                     ((end - timedelta(days=41)).isoformat(),))
        conn.execute("INSERT INTO meta VALUES ('demo_end', ?)", (end.isoformat(),))
    os.replace(temp, path)


def ensure_demo(path: Path | str) -> None:
    """Build the demo on first use, and rebuild it when its dates have become old."""
    path = Path(path)
    if path.exists():
        try:
            demo_end = date.fromisoformat(db.get_meta(path, "demo_end") or "")
            if (date.today() - demo_end).days <= 3:
                return
        except (ValueError, sqlite3.DatabaseError):
            pass  # unreadable or half-built: it is only demo data, so rebuild it
    build_demo(path)


def _sales(conn, rng, dates) -> None:
    names = list(MENU)
    popularity = np.array([MENU[n][3] for n in names], dtype=float)
    morning_share = np.array([MENU[n][5] for n in names])
    rows = []
    for outlet_id, outlet in enumerate(DEMO_OUTLETS, start=1):
        taste = popularity * rng.uniform(0.75, 1.25, len(names))
        trend = rng.uniform(-0.25, 0.25, len(names))  # items slowly gain or lose popularity
        for d_index, day in enumerate(dates):
            progress = d_index / len(dates)
            level = WEEKDAY_LEVEL[outlet][day.weekday()] * (0.95 + 0.12 * progress)
            bills = rng.poisson(BASE_BILLS[outlet] * level * rng.normal(1, 0.06))
            is_morning = rng.random(bills) < (0.38 if outlet == "City Mall" else 0.52)
            weekday, weekend = WEEKDAYS[day.weekday()], int(day.weekday() >= 5)
            weights = taste * (1 + trend * (2 * progress - 1))
            probs = {m: w / w.sum() for m, w in
                     ((True, weights * morning_share), (False, weights * (1 - morning_share)))}
            hour_probs = {True: MORNING / MORNING.sum(), False: EVENING / EVENING.sum()}
            moments = sorted(
                (int(rng.choice(HOURS, p=hour_probs[bool(m)])), int(rng.integers(0, 60)), bool(m))
                for m in is_morning
            )
            for number, (hour, minute, morning) in enumerate(moments, start=1):
                bill = f"{'CM' if outlet_id == 1 else 'TP'}{day:%d%m}{number:03d}"
                channel = str(rng.choice(CHANNELS, p=[0.52, 0.24, 0.12, 0.12]))
                online = channel in ("Swiggy", "Zomato")
                payment = "Online" if online else str(rng.choice(PAYMENT[0], p=PAYMENT[1]))
                lines = min(1 + rng.poisson(0.75), 5)
                for item_index in rng.choice(len(names), size=lines, replace=False, p=probs[morning]):
                    item = names[item_index]
                    category, price = MENU[item][0], MENU[item][1]
                    qty = int(rng.choice([1, 2, 3], p=[0.82, 0.15, 0.03]))
                    rows.append((
                        day.isoformat(), f"{hour:02d}:{minute:02d}", hour, weekday, weekend, outlet,
                        bill, f"{outlet_id}|{day.isoformat()}|{bill}", item, category, qty,
                        round(qty * price * (1.1 if online else 1), 2), payment, channel,
                        f"demo-{len(rows)}",
                    ))
    conn.executemany(
        "INSERT INTO sales (date, time, hour, weekday, is_weekend, outlet, bill_no, order_id, item,"
        " category, quantity, amount, payment_mode, channel, row_key)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)


def _wastage(conn, rng, dates) -> None:
    """Waste has no built-in improvement: the demo must not imply a result that never happened."""
    perishable = [n for n in MENU if MENU[n][4]]
    rows = []
    for outlet in DEMO_OUTLETS:
        for day in dates:
            for item in perishable:
                quantity = int(rng.poisson(0.16 * MENU[item][3]))
                if quantity:
                    reason = str(rng.choice(
                        ["unsold at closing", "expired", "damaged", "prep error", "other"],
                        p=[0.56, 0.22, 0.09, 0.10, 0.03]))
                    cost = MENU[item][2]
                    rows.append((day.isoformat(), WEEKDAYS[day.weekday()], outlet, item, quantity,
                                 reason, cost, quantity * cost,
                                 str(rng.choice(["Opening shift", "Closing shift"], p=[0.2, 0.8]))))
    conn.executemany(
        "INSERT INTO wastage (date, weekday, outlet, item, quantity, reason, unit_cost, waste_value,"
        " logged_by) VALUES (?,?,?,?,?,?,?,?,?)", rows)


def _reviews(conn, rng, dates) -> None:
    from .reviews import keyword_themes, save_analysis

    by_rating = np.array([r for r, _ in REVIEWS])
    for outlet in DEMO_OUTLETS:
        weights = np.where(by_rating >= 4, 1.5 if outlet == "City Mall" else 1.0, 0.8)
        for day in dates:
            for _ in range(rng.poisson(0.9)):
                rating, text = REVIEWS[int(rng.choice(len(REVIEWS), p=weights / weights.sum()))]
                source = str(rng.choice(["Google", "Zomato", "Swiggy"], p=[0.5, 0.3, 0.2]))
                cursor = conn.execute(
                    "INSERT INTO reviews (date, outlet, source, rating, review_text) VALUES (?,?,?,?,?)",
                    (day.isoformat(), outlet, source, rating, text))
                # The newest reviews stay unprocessed so the analysis step can be demonstrated.
                if (dates[-1] - day).days >= 4:
                    save_analysis(conn, cursor.lastrowid, keyword_themes(text, rating), "keyword")


def _usage(conn, rng, end) -> None:
    rows = []
    for offset in range(41, -1, -1):
        for _ in range(rng.poisson(1.3)):
            moment = datetime.combine(end - timedelta(days=offset), datetime.min.time()) + timedelta(
                hours=int(rng.integers(9, 22)), minutes=int(rng.integers(0, 60)))
            success = int(rng.random() < 0.9)
            feedback = int(rng.random() < 0.85) if success and rng.random() < 0.6 else None
            rows.append((moment.isoformat(sep=" "), str(rng.choice(QUESTIONS)), success,
                         int(rng.normal(6500, 1600)), "demo", feedback))
    conn.executemany("INSERT INTO usage_log (asked_at, question, success, response_ms, model, feedback)"
                     " VALUES (?,?,?,?,?,?)", rows)
