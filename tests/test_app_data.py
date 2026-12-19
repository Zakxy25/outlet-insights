import json
import shutil
from datetime import date

import pandas as pd
import pytest

from outlet_insights import config, db, demo, metrics, wastage

DAY = date(2026, 6, 15)


def test_waste_value_and_later_cost(empty_db):
    wastage.log_waste(empty_db, DAY, "Outlet 1", "Puff", 3, "expired", "Ravi")
    assert wastage.load_waste(empty_db, DAY, DAY)["waste_value"].isna().all()
    items = pd.DataFrame({"item": ["Puff"], "category": [None], "unit_cost": [30.0], "is_perishable": [True]})
    wastage.save_items(empty_db, items)
    wastage.log_waste(empty_db, DAY, "Outlet 1", "PUFF", 1, "damaged")
    wastage.save_items(empty_db, items.assign(unit_cost=40.0))
    assert sorted(wastage.load_waste(empty_db, DAY, DAY)["waste_value"]) == [30, 90]  # history keeps its cost
    wastage.save_items(empty_db, items.assign(unit_cost=40.0), reprice_history=True)
    assert sorted(wastage.load_waste(empty_db, DAY, DAY)["waste_value"]) == [40, 120]


@pytest.mark.parametrize("change", [{"quantity": 0}, {"quantity": float("nan")}, {"reason": "lost"}, {"item": " "}, {"outlet": "Nowhere"}])
def test_bad_waste_entries_are_refused(empty_db, change):
    entry = {"day": DAY, "outlet": "Outlet 1", "item": "Puff", "quantity": 1, "reason": "other"} | change
    with pytest.raises(ValueError):
        wastage.log_waste(empty_db, **entry)
    assert db.query(empty_db, "SELECT COUNT(*) n FROM wastage")["n"][0] == 0


def test_waste_summaries(demo_db):
    waste = wastage.load_waste(demo_db, date(2026, 5, 1), date(2026, 5, 31), "City Mall")
    for by in ("item", "reason", "outlet"):
        assert wastage.summarise(waste, by)["waste_value"].sum() == pytest.approx(waste["waste_value"].sum())
    assert wastage.weekly_waste(waste)["week"].dt.weekday.eq(0).all()


def test_home_summary_matches_direct_totals(demo_db):
    end = metrics.latest_day(demo_db)
    now, before = metrics.home_summary(demo_db, db.ALL_OUTLETS, end)
    parts = [metrics.home_summary(demo_db, o, end)[0] for o in db.outlets(demo_db)]
    assert now["revenue"] == pytest.approx(sum(p["revenue"] for p in parts))
    assert now["orders"] == sum(p["orders"] for p in parts)
    assert metrics.change_text(110, 100) == "+10.0%" and metrics.change_text(1, None) is None
    assert metrics.change_text(1, 0) is None


def test_metrics_on_empty_database(empty_db):
    assert metrics.latest_day(empty_db) is None
    assert metrics.home_summary(empty_db, "Outlet 1", DAY)[0]["revenue"] is None
    assert metrics.usage_summary(empty_db)["success_rate"] is None
    assert metrics.questions_per_week(empty_db).empty and metrics.waste_before_after(empty_db, DAY) is None


def test_usage_metrics(demo_db):
    usage = metrics.usage_summary(demo_db)
    assert 0 < usage["success_rate"] <= 1 and 0 < usage["thumbs_up_rate"] <= 1
    assert metrics.questions_per_week(demo_db)["questions"].sum() == usage["questions"]
    assert metrics.waste_before_after(demo_db, date(2026, 5, 7))["days_before"] > 30


def test_settings_round_trip_and_damage(isolated_data_folder):
    assert config.load_settings().demo_mode is True
    config.save_settings(config.Settings(demo_mode=False, model="qwen2.5:7b"))
    assert config.load_settings().model == "qwen2.5:7b"
    assert config.load_settings().db_path.name == "outlet_insights.db"
    file = isolated_data_folder / "settings.json"
    file.write_text(json.dumps({"model": 5, "ollama_url": "http://evil.example", "extra": 1}))
    assert config.load_settings() == config.Settings()
    file.write_text("{broken")
    assert config.load_settings() == config.Settings()
    with pytest.raises(ValueError):
        config.save_settings(config.Settings(ollama_url="http://192.168.1.5:11434"))


def test_backup_and_restore(demo_db, empty_db, tmp_path):
    content = db.backup_bytes(demo_db)
    safety = db.restore_backup(empty_db, content)
    assert db.outlets(empty_db) == demo.DEMO_OUTLETS and safety.exists()
    for bad in (b"not a database", b""):
        with pytest.raises(ValueError):
            db.restore_backup(empty_db, bad)
    assert db.outlets(empty_db) == demo.DEMO_OUTLETS


def test_demo_is_repeatable_and_realistic(demo_db, tmp_path):
    again = tmp_path / "again.db"
    demo.build_demo(again, end=date(2026, 6, 17))
    total = "SELECT COUNT(*) n, SUM(amount) a, COUNT(DISTINCT date) d FROM sales"
    assert db.query(demo_db, total).equals(db.query(again, total))
    assert db.query(demo_db, total)["d"][0] == 120


def test_old_demo_is_refreshed(tmp_path):
    path = tmp_path / "demo.db"
    demo.build_demo(path, end=date(2026, 1, 31), days=20)
    demo.ensure_demo(path)
    assert (date.today() - metrics.latest_day(path)).days <= 1


@pytest.mark.parametrize("names", [["A", "a"], ["", "B"], ["A"], ["All outlets", "B"]])
def test_bad_outlet_names(demo_db, tmp_path, names):
    with pytest.raises(ValueError):
        db.rename_outlets(shutil.copy(demo_db, tmp_path / "c.db"), names)


def test_outlets_are_set_up_from_a_file(empty_db):
    db.set_up_outlets(empty_db, {"Lake View": None})
    assert db.outlets(empty_db) == ["Lake View"]  # one outlet is enough: the unused placeholder is gone
    db.set_up_outlets(empty_db, {"Old Town": None, "MI Road": None})
    assert db.outlets(empty_db) == ["Lake View", "Old Town", "MI Road"]
    with pytest.raises(ValueError):
        db.set_up_outlets(empty_db, {f"Shop {n}": None for n in range(5)})
    assert len(db.outlets(empty_db)) == 3  # nothing was half done


def test_outlet_with_data_cannot_be_removed(empty_db):
    with db.connect(empty_db) as conn:
        conn.execute("INSERT INTO events (date, outlet, name, change_pct) VALUES ('2026-01-01', 'Outlet 1', 'x', 5)")
    with pytest.raises(ValueError):
        db.remove_outlet(empty_db, "Outlet 1")
    db.remove_outlet(empty_db, "Outlet 2")
    assert db.outlets(empty_db) == ["Outlet 1"]
