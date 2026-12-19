import math
from datetime import date, timedelta

import numpy as np
import pandas as pd
import pytest

from outlet_insights import db, forecast

START = date(2026, 1, 5)  # a Monday


def fill(path, quantity, days=70, item="Puff", outlet="Outlet 1", skip=lambda d: False, first=0):
    with db.connect(path) as conn:
        for i in range(first, days):
            day = START + timedelta(days=i)
            units = quantity(i, day)
            if not skip(day) and units:
                name, weekend = db.weekday_fields(day.isoformat())
                conn.execute("INSERT INTO sales (date, weekday, is_weekend, outlet, item, quantity, row_key) VALUES (?,?,?,?,?,?,?)",
                             (day.isoformat(), name, weekend, outlet, item, units, f"{item}{outlet}{i}"))
    return START + timedelta(days=days)


def predict_for(path, target, **options):
    history = forecast.load_history(path, "Outlet 1")
    return forecast.forecast_day(history, forecast.backtest(history), target, **options).set_index("item")


def test_learns_weekday_pattern(empty_db):
    end = fill(empty_db, lambda i, d: 30 if d.weekday() >= 5 else 10)
    assert predict_for(empty_db, end)["forecast"]["Puff"] == pytest.approx(10, abs=0.8)
    assert predict_for(empty_db, end + timedelta(days=5))["forecast"]["Puff"] == pytest.approx(30, abs=1.5)


def test_follows_a_recent_change_in_level(empty_db):
    end = fill(empty_db, lambda i, d: 10 if i < 49 else 20)
    assert predict_for(empty_db, end)["forecast"]["Puff"] > 16


def test_works_with_three_weeks_of_data(empty_db):
    end = fill(empty_db, lambda i, d: 12, days=21)
    assert predict_for(empty_db, end)["forecast"]["Puff"] == pytest.approx(12, abs=0.5)


def test_beats_naive_on_demo_data(demo_db):
    for outlet in db.outlets(demo_db):
        test = forecast.backtest(forecast.load_history(demo_db, outlet))
        score = forecast.accuracy(test)
        assert score["model"] < score["naive"]
        assert 0.72 <= forecast.service_check(test, 0.8) <= 0.92


def test_backtest_never_sees_the_future(empty_db):
    fill(empty_db, lambda i, d: 10)
    history = forecast.load_history(empty_db, "Outlet 1")
    before = forecast.backtest(history).iloc[:-1]
    history.units.iloc[-1] = 9999
    pd.testing.assert_frame_equal(before, forecast.backtest(history).iloc[:-1])


def test_service_level_raises_prep_and_event_scales_it(empty_db):
    rng = np.random.default_rng(1)
    end = fill(empty_db, lambda i, d: int(rng.poisson(20)))
    low, high = (predict_for(empty_db, end, service_level=s)["prep"]["Puff"] for s in (0.5, 0.95))
    plain, festival = (predict_for(empty_db, end, change_pct=p)["forecast"]["Puff"] for p in (0, 20))
    assert high > low and festival == pytest.approx(plain * 1.2)


def test_closed_days_are_not_zero_demand(empty_db):
    end = fill(empty_db, lambda i, d: 10, skip=lambda d: d.weekday() == 6)
    assert predict_for(empty_db, end)["forecast"]["Puff"] == pytest.approx(10, abs=0.5)
    sunday = end + timedelta(days=6 - end.weekday())
    assert predict_for(empty_db, sunday)["prep"]["Puff"] == 0


def test_new_and_discontinued_items(empty_db):
    fill(empty_db, lambda i, d: 10)
    fill(empty_db, lambda i, d: 8, item="New cake", first=58)
    end = fill(empty_db, lambda i, d: 5 if i < 30 else 0, item="Old cake")
    table = predict_for(empty_db, end)
    assert table["forecast"]["New cake"] == pytest.approx(8, abs=0.6) and "Old cake" not in table.index


def test_past_festival_does_not_inflate_the_forecast(empty_db):
    end = fill(empty_db, lambda i, d: 30 if i == 63 else 10)
    inflated = predict_for(empty_db, end)["forecast"]["Puff"]
    forecast.save_event(empty_db, "Outlet 1", START + timedelta(days=63), "Diwali", 200)
    assert predict_for(empty_db, end)["forecast"]["Puff"] < inflated - 1
    forecast.save_event(empty_db, "Outlet 1", START + timedelta(days=63), "", 0)
    assert forecast.get_event(empty_db, "Outlet 1", START + timedelta(days=63)) is None


def test_wape_and_empty_history(empty_db):
    assert forecast.wape(pd.Series([10, 10]), pd.Series([8, 13])) == pytest.approx(0.25)
    assert math.isnan(forecast.accuracy(pd.DataFrame(columns=["date", "item", "actual", "forecast", "naive"]))["model"])
    assert forecast.load_history(empty_db, "Outlet 1") is None


def test_longer_horizon_uses_older_data_only(empty_db):
    fill(empty_db, lambda i, d: i + 1)
    test = forecast.backtest(forecast.load_history(empty_db, "Outlet 1"), horizon=10)
    assert (test["actual"] - test["naive"] == 14).all()


def test_average_waste(demo_db):
    assert forecast.average_waste(demo_db, "City Mall", date(2026, 6, 17)).gt(0).all()


def test_past_festival_is_measured_and_can_be_removed(empty_db):
    fill(empty_db, lambda i, d: 15 if i in (40, 41) else 10)
    days = START + timedelta(days=40), START + timedelta(days=41)
    changes = forecast.save_past_event(empty_db, ["Outlet 1", "Outlet 2"], *days, "Diwali")
    assert changes == {"Outlet 1": pytest.approx(50), "Outlet 2": None}
    row = forecast.list_events(empty_db).iloc[0]
    assert (row["name"], row.first_day, row.last_day) == ("Diwali", days[0].isoformat(), days[1].isoformat())
    assert forecast.load_history(empty_db, "Outlet 1").units["Puff"].iloc[40] == pytest.approx(10)
    forecast.delete_event(empty_db, "Outlet 1", "Diwali", row.first_day, row.last_day)
    assert forecast.list_events(empty_db).empty
