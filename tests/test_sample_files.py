"""The five agreed sample layouts, end to end. The fixtures are short extracts of invented data."""

from pathlib import Path

import pytest

from outlet_insights import db, importer

FIXTURES = Path(__file__).parent / "fixtures"
OUTLETS = ["Outlet 1 - Lake View", "Outlet 2 - Old Town"]
FILES = {"01_POS_sales_Outlet1.xlsx": "sales", "02_POS_sales_Outlet2.csv": "sales",
         "03_Wastage_register.xlsx": "wastage", "04_Customer_reviews.csv": "reviews", "05_Item_master_costs.csv": "items"}


def load(name):
    """Every step is automatic: the owner would only press Import."""
    content = (FIXTURES / name).read_bytes()
    (sheet, grid), = importer.read_file(name, content).items()
    kind = importer.guess_kind(grid, sheet)
    header = importer.find_header(grid, kind)
    mapping = importer.suggest_mapping(grid, header, kind)
    options, _ = importer.suggest_options(grid, header, mapping)
    if title := importer.title_outlet(grid, header):
        options.default_outlet = importer.match_outlet(title, OUTLETS)
    assert importer.missing_fields(kind, mapping, options) == []
    layout = importer.layout_key(kind, importer.headers_of(grid, header))
    return importer.prepare(grid, header, kind, mapping, options, OUTLETS), importer.file_key(kind, sheet, content), layout


@pytest.fixture
def shop(empty_db):
    db.rename_outlets(empty_db, OUTLETS)
    return empty_db


@pytest.mark.parametrize("name, kind", FILES.items())
def test_kind_is_recognised(name, kind):
    assert load(name)[0].kind == kind


def test_excel_pos_export():
    prepared, _, _ = load("01_POS_sales_Outlet1.xlsx")
    assert prepared.skip_reasons == {"zero or negative quantity (return)": 2, "total row": 1}
    assert {r["outlet"] for r in prepared.rows} == {OUTLETS[0]}  # only named in the title line
    assert (prepared.rows[0]["date"], prepared.rows[0]["time"]) == ("2026-08-21", "20:05")
    assert prepared.returns_value > 0 and prepared.total_check() == (True, 0)


def test_total_check_notices_the_wrong_amount_column():
    prepared, _, _ = load("01_POS_sales_Outlet1.xlsx")
    prepared.rows[0]["amount"] += 500
    agrees, difference = prepared.total_check()
    assert not agrees and abs(difference) == 500


def test_csv_pos_export():
    prepared, _, _ = load("02_POS_sales_Outlet2.csv")
    assert {r["outlet"] for r in prepared.rows} == {OUTLETS[1]}
    assert prepared.rows[0]["amount"] == 440 and prepared.rows[0]["channel"] == "Takeaway"
    assert prepared.skip_reasons == {"zero or negative quantity (return)": 3} and prepared.total_check() is None


def test_register_then_item_costs(shop):
    prepared, key, layout = load("03_Wastage_register.xlsx")
    assert prepared.skip_reasons == {"blank row": 1, "total row": 1}
    importer.commit(shop, prepared, "register", key, layout)
    items = db.query(shop, "SELECT item FROM items")["item"].str.lower()
    assert items.is_unique  # 'veg club sandwich ' joined the correctly typed item
    assert importer.commit_items(shop, load("05_Item_master_costs.csv")[0]) == 21
    waste = db.query(shop, "SELECT SUM(waste_value IS NULL) missing, SUM(waste_value) total FROM wastage").iloc[0]
    assert waste["missing"] == 0 and waste["total"] > 0
    assert db.query(shop, "SELECT SUM(is_perishable) n FROM items")["n"][0] == 10


def test_reviews():
    prepared, _, _ = load("04_Customer_reviews.csv")
    assert all(1 <= r["rating"] <= 5 for r in prepared.rows) and not prepared.skipped
    assert any(r["review_text"] == "" for r in prepared.rows)
    assert all("reviewer" not in r for r in prepared.rows)  # customer names are never stored


def test_placeholder_outlet_names_are_matched():
    assert importer.match_outlet("Outlet 2 - Old Town", ["Outlet 1", "Outlet 2"]) == "Outlet 2"
    assert importer.match_outlet("Outlet", ["Outlet 1", "Outlet 2"]) is None
    assert importer.match_outlet("Somewhere", ["Outlet 1", "Outlet 2"]) is None
