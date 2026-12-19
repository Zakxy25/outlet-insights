"""Measure how often the local model answers questions correctly.

Runs fixed questions on seeded demo data and compares each result with hand-written SQL.
Usage:  python scripts/evaluate_questions.py [model name]
"""

from __future__ import annotations

import sys
import tempfile
from datetime import date
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from outlet_insights import ask, db, demo  # noqa: E402
from outlet_insights.config import Settings  # noqa: E402
from outlet_insights.llm import OllamaClient  # noqa: E402

# Data ends on Wednesday 17 June 2026. (question, reference SQL)
# The prompt was improved using these questions, so their score is optimistic.
TUNED = [
    ("What was total revenue last week?", "SELECT SUM(amount) FROM sales WHERE date BETWEEN '2026-06-08' AND '2026-06-14'"),
    ("Best-selling item between 4 and 7 pm at Outlet 2?",
     "SELECT item, SUM(quantity) FROM sales WHERE outlet='Tech Park' AND hour IN (16,17,18) GROUP BY item ORDER BY SUM(quantity) DESC LIMIT 1"),
    ("Which items sold less on weekdays this month than last month?",
     "SELECT item FROM sales WHERE is_weekend=0 GROUP BY item HAVING SUM(CASE WHEN date BETWEEN '2026-06-01' AND '2026-06-17' THEN quantity ELSE 0 END)"
     " < SUM(CASE WHEN date BETWEEN '2026-05-01' AND '2026-05-17' THEN quantity ELSE 0 END)"),
    ("Show daily revenue for the last 30 days", "SELECT date, SUM(amount) FROM sales WHERE date >= '2026-05-19' GROUP BY date"),
    ("How many orders did each outlet get yesterday?",
     "SELECT outlet, COUNT(DISTINCT order_id) FROM sales WHERE date='2026-06-16' GROUP BY outlet"),
    ("Which 5 items cost us the most in waste this month?",
     "SELECT item FROM wastage WHERE date >= '2026-06-01' GROUP BY item ORDER BY SUM(waste_value) DESC LIMIT 5"),
    ("What is the average bill value at City Mall this month?",
     "SELECT SUM(amount)/COUNT(DISTINCT order_id) FROM sales WHERE outlet='City Mall' AND date >= '2026-06-01'"),
    ("How much revenue came from Swiggy and Zomato last month?",
     "SELECT channel, SUM(amount) FROM sales WHERE channel IN ('Swiggy','Zomato') AND date BETWEEN '2026-05-01' AND '2026-05-31' GROUP BY channel"),
    ("Which hour is busiest at each outlet by number of orders?",
     "WITH t AS (SELECT outlet, hour, ROW_NUMBER() OVER (PARTITION BY outlet ORDER BY COUNT(DISTINCT order_id) DESC) r FROM sales GROUP BY outlet, hour)"
     " SELECT outlet, hour FROM t WHERE r = 1"),
    ("How many units were thrown away because they expired last month, by outlet?",
     "SELECT outlet, SUM(quantity) FROM wastage WHERE reason='expired' AND date BETWEEN '2026-05-01' AND '2026-05-31' GROUP BY outlet"),
    ("What is the average Google rating for each outlet?", "SELECT outlet, AVG(rating) FROM reviews WHERE source='Google' GROUP BY outlet"),
    ("What do customers complain about most?",
     "SELECT theme FROM review_themes WHERE sentiment='negative' GROUP BY theme ORDER BY COUNT(*) DESC LIMIT 1"),
    ("Which category earns the most revenue on weekends?",
     "SELECT category, SUM(amount) FROM sales WHERE is_weekend=1 GROUP BY category ORDER BY SUM(amount) DESC LIMIT 1"),
    ("How many cappuccinos did we sell in the last 7 days?",
     "SELECT SUM(quantity) FROM sales WHERE item='Cappuccino' AND date >= '2026-06-11'"),
    ("What share of orders is paid by UPI at Tech Park?",
     "SELECT 100.0*COUNT(DISTINCT CASE WHEN payment_mode='UPI' THEN order_id END)/COUNT(DISTINCT order_id) FROM sales WHERE outlet='Tech Park'"),
    ("Which weekday has the highest average daily revenue at City Mall?",
     "SELECT weekday, SUM(amount)/COUNT(DISTINCT date) FROM sales WHERE outlet='City Mall' GROUP BY weekday ORDER BY SUM(amount)/COUNT(DISTINCT date) DESC LIMIT 1"),
]

# Written before they were ever run, and not used to change the prompt. This is the score to quote.
HELD_OUT = [
    ("What was our revenue yesterday at each outlet?", "SELECT outlet, SUM(amount) FROM sales WHERE date='2026-06-16' GROUP BY outlet"),
    ("Which 3 items earn the least revenue overall?", "SELECT item, SUM(amount) FROM sales GROUP BY item ORDER BY 2 LIMIT 3"),
    ("How many Veg Puffs did Tech Park sell last week?",
     "SELECT SUM(quantity) FROM sales WHERE item='Veg Puff' AND outlet='Tech Park' AND date BETWEEN '2026-06-08' AND '2026-06-14'"),
    ("Is average bill value higher on weekends or weekdays?",
     "SELECT is_weekend, SUM(amount)/COUNT(DISTINCT order_id) FROM sales GROUP BY is_weekend"),
    ("How many orders came through Zomato last month at City Mall?",
     "SELECT COUNT(DISTINCT order_id) FROM sales WHERE channel='Zomato' AND outlet='City Mall' AND date BETWEEN '2026-05-01' AND '2026-05-31'"),
    ("Which items sold more this week than last week at City Mall?",
     "SELECT item FROM sales WHERE outlet='City Mall' GROUP BY item HAVING SUM(CASE WHEN date BETWEEN '2026-06-15' AND '2026-06-17' THEN quantity ELSE 0 END)"
     " > SUM(CASE WHEN date BETWEEN '2026-06-08' AND '2026-06-10' THEN quantity ELSE 0 END)"),
    ("What is the total value of waste by reason?", "SELECT reason, SUM(waste_value) FROM wastage GROUP BY reason"),
    ("Which dessert sells best?", "SELECT item, SUM(quantity) FROM sales WHERE category='Desserts' GROUP BY item ORDER BY 2 DESC LIMIT 1"),
    ("How many 1-star reviews did we get in the last 30 days?", "SELECT COUNT(*) FROM reviews WHERE rating=1 AND date >= '2026-05-19'"),
    ("Show weekly or daily orders at Tech Park for the last 7 days",
     "SELECT date, COUNT(DISTINCT order_id) FROM sales WHERE outlet='Tech Park' AND date >= '2026-06-11' GROUP BY date"),
    ("Which payment mode brings in the most money?", "SELECT payment_mode, SUM(amount) FROM sales GROUP BY payment_mode ORDER BY 2 DESC LIMIT 1"),
    ("How much coffee do we sell before 11 am, in units?",
     "SELECT SUM(quantity) FROM sales WHERE category='Hot Coffee' AND hour < 11"),
    ("Which outlet wastes more, in rupees?", "SELECT outlet, SUM(waste_value) FROM wastage GROUP BY outlet ORDER BY 2 DESC LIMIT 1"),
    ("How many negative comments about service speed did each outlet get?",
     "SELECT outlet, COUNT(*) FROM review_themes WHERE theme='service speed' AND sentiment='negative' GROUP BY outlet"),
]


def _same(a, b) -> bool:
    if isinstance(a, str) or isinstance(b, str):
        return str(a).lower() == str(b).lower()
    if pd.isna(a) or pd.isna(b):
        return False
    return any(abs(x - float(b)) <= max(0.011, abs(float(b)) * 0.0002) for x in (float(a), float(a) * 100))


def matches(got: pd.DataFrame, want: pd.DataFrame, top_one: bool) -> bool:
    """Every expected row must appear, and no extra rows (except below a correct 'top' row)."""
    if got is not None and len(got) == 1 and len(want) > 1 and want.shape[1] == 2:
        # One row with a column per group ('swiggy_revenue', 'zomato_revenue') is also a correct answer.
        return all(any(_same(v, e) for v in got.iloc[0]) for e in want.iloc[:, 1])
    if got is None or len(got) < len(want) or (len(got) != len(want) and not top_one):
        return False
    remaining = got.head(1) if top_one else got
    rows = remaining.to_numpy().tolist()
    for expected in want.to_numpy().tolist():
        hit = next((r for r in rows if all(any(_same(v, e) for v in r) for e in expected)), None)
        if hit is None:
            return False
        rows.remove(hit)
    return True


def main() -> None:
    client = OllamaClient(Settings(model=sys.argv[1] if len(sys.argv) > 1 else "qwen3:8b"))
    if problem := client.problem():
        sys.exit(problem)
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "eval.db"
        demo.build_demo(path, end=date(2026, 6, 17))
        times, scores = [], []
        for label, cases in (("tuned", TUNED), ("held-out", HELD_OUT)):
            print(f"--- {label} questions ---")
            correct = 0
            for question, reference in cases:
                want = db.query(path, reference)
                answer = ask.ask(path, question, client)
                good = answer.success and matches(answer.table, want, reference.endswith("LIMIT 1"))
                correct += good
                times.append(answer.response_ms)
                flag = " (warned)" if answer.note else ""
                print(f"{'PASS' if good else 'FAIL'}  {answer.response_ms / 1000:5.1f}s  {question}{flag}\n      {answer.text or answer.error}", flush=True)
                if not good:
                    print(f"      SQL: {' '.join(answer.sql.split())}\n      expected: {want.head(4).to_dict('records')}", flush=True)
            scores.append(f"{label} {correct}/{len(cases)}")
        print(f"\n{client.model}: {', '.join(scores)}, average {sum(times) / len(times) / 1000:.1f}s")


if __name__ == "__main__":
    main()
