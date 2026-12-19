"""Findings on data where the truth is known, and the guards around the model's wording."""

from datetime import date, timedelta

import numpy as np
import pytest

from outlet_insights import db, forecast, insights
from outlet_insights.llm import LLMError

START = date(2026, 9, 1)  # 84 days: 1 September to 23 November


def build(path, seed=1, change=lambda outlet, day, item: 1.0):
    """Two outlets and ten items with weekday and random variation, plus any planted change."""
    rng = np.random.default_rng(seed)
    rows = []
    for outlet in db.outlets(path):
        for n in range(84):
            day = START + timedelta(days=n)
            weekday, weekend = db.weekday_fields(day.isoformat())
            level = (1.4 if weekend else 1.0) * rng.normal(1, 0.06)
            for item in range(10):
                units = rng.poisson((10 + 3 * item) * level * change(outlet, n, item))
                if units:
                    rows.append((day.isoformat(), weekday, weekend, outlet, f"Item {chr(65 + item)}", int(units), units * 100.0, f"{outlet}{n}{item}"))
    with db.connect(path) as conn:
        conn.executemany("INSERT INTO sales (date, weekday, is_weekend, outlet, item, quantity, amount, row_key) VALUES (?,?,?,?,?,?,?,?)", rows)
    return path


def keys(path):
    return {f.key: f for f in insights.analyse(path).findings}


@pytest.mark.parametrize("seed", range(5))
def test_nothing_changed_means_no_change_is_reported(empty_db, seed):
    found = keys(build(empty_db, seed))
    assert not [k for k in found if k.startswith(("revenue", "items", "missing", "channel"))]


def test_falling_item_is_found_with_the_right_numbers(empty_db):
    found = keys(build(empty_db, change=lambda o, n, i: 0.5 if i == 9 and n >= 56 else 1.0))
    assert "Item J" in found["items-down"].title and "items-up" not in found
    assert "-5" in found["items-down"].detail or "-4" in found["items-down"].detail  # about half


def test_falling_outlet_is_found(empty_db):
    found = keys(build(empty_db, change=lambda o, n, i: 0.75 if o == "Outlet 2" and n >= 56 else 1.0))
    assert "down" in found["revenue-Outlet 2"].title and "revenue-Outlet 1" not in found


def test_festival_is_found_until_it_is_marked(empty_db):
    build(empty_db, change=lambda o, n, i: 1.8 if 40 <= n <= 43 else 1.0)
    found = keys(empty_db)
    assert "11 to 14 Oct" in found["days-2026-10-11"].title
    assert not [k for k in found if k.startswith("revenue")]  # and it does not look like a trend
    forecast.save_past_event(empty_db, db.outlets(empty_db), date(2026, 10, 11), date(2026, 10, 14), "Fair")
    assert "days-2026-10-11" not in keys(empty_db)


def test_missing_days_are_reported_but_a_weekly_holiday_is_not(empty_db):
    build(empty_db, change=lambda o, n, i: 0.0 if (START + timedelta(days=n)).weekday() == 0 or (o == "Outlet 1" and n in (15, 16)) else 1.0)
    found = keys(empty_db)
    assert "2 days" in found["missing-Outlet 1"].title and "missing-Outlet 2" not in found


def test_waste_gap(empty_db):
    build(empty_db)
    with db.connect(empty_db) as conn:
        for outlet, units in (("Outlet 1", 1), ("Outlet 2", 5)):
            conn.executemany("INSERT INTO wastage (date, weekday, outlet, item, quantity, reason, unit_cost, waste_value) VALUES (?,?,?,?,?,?,?,?)",
                             [((START + timedelta(days=n)).isoformat(), "x", outlet, "Item A", units, "expired", 50, units * 50) for n in range(84)])
    assert keys(empty_db)["waste-gap"].title.startswith("Outlet 2 wastes")


def test_short_or_empty_history_explains_itself(empty_db):
    assert insights.analyse(empty_db) is None
    with db.connect(empty_db) as conn:
        conn.execute("INSERT INTO sales (date, weekday, is_weekend, outlet, item, quantity, amount, row_key) VALUES ('2026-09-01','Tuesday',0,'Outlet 1','Tea',1,50,'a')")
    result = insights.analyse(empty_db)
    assert result.findings == [] and "Only 1 days" in result.gaps[0]


class Model:
    def __init__(self, action, number=1):
        self.action, self.number = action, number

    def chat_json(self, messages, schema, max_tokens=0):
        if isinstance(self.action, Exception):
            raise self.action
        return {"priorities": [{"id": f"F{self.number}", "action": self.action}]}


@pytest.fixture
def analysis():
    finding = insights.Finding("waste-gap", "problem", "Outlet 2 wastes 2.3 times as much as Lake View", "Waste costs 1.8% of revenue.", "Standard step.")
    return insights.Analysis(START, START, [finding], outlets=["Lake View", "Outlet 2", "Old Town"])


def test_good_action_is_kept(analysis):
    action = "Ask the manager at Outlet 2 to bake muffins in two smaller batches."
    briefing = insights.write_briefing(analysis, Model(action))
    assert briefing.method == "ai" and briefing.actions == {"waste-gap": action}


@pytest.mark.parametrize("action", [
    "Reduce waste at Outlet 2 by 40% this week.",                  # an invented target
    "Ask Outlet 2 to prepare 12 fewer sandwiches every day.",       # an invented number
    "Ask the manager at Old Town to prepare smaller batches.",      # an outlet the fact does not mention
    "Retrain the staff because they are careless with the stock.",  # an invented cause
    "ok"])
def test_unsupported_actions_are_replaced(analysis, action):
    assert insights.write_briefing(analysis, Model(action)).actions == {"waste-gap": "Standard step."}


@pytest.mark.parametrize("model", [None, Model(LLMError("off")), Model("Ask the manager to check the batches.", number=9)])
def test_without_a_usable_answer_the_rules_choose(analysis, model):
    briefing = insights.write_briefing(analysis, model)
    assert briefing.method == "standard" and briefing.actions == {"waste-gap": "Standard step."}


def test_saved_briefing_is_dropped_when_the_data_changes(empty_db):
    build(empty_db)
    insights.save_briefing(empty_db, insights.Briefing({"menu": "Do it."}, "ai"))
    assert insights.load_briefing(empty_db).actions == {"menu": "Do it."}
    with db.connect(empty_db) as conn:
        conn.execute("DELETE FROM sales WHERE sale_id = 1")
    assert insights.load_briefing(empty_db) is None


def test_download_contains_every_finding(demo_db):
    analysis = insights.analyse(demo_db)
    text = insights.as_markdown(analysis, insights.standard_briefing(analysis))
    assert analysis.findings and all(f.title in text for f in analysis.findings)
