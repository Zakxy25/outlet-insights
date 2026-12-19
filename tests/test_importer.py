import io
from datetime import datetime

import pytest
from openpyxl import Workbook

from outlet_insights import db, importer
from outlet_insights.importer import Options, UnreadableFile

OUTLETS = ["Outlet 1", "Outlet 2"]

MESSY = """SAMPLE CAFE,,,,,,,
Item Wise Sales Report,,,,,,,
Period: 31/01/2026 to 01/02/2026,,,,,,,
,,,,,,,
Bill No,Bill Date,Item Name,Category,Qty,Net Amount,Payment Mode,Order Type
1001,31/01/2026 09:15 AM,Cappuccino,Coffee,1,"₹1,190.00",UPI - GPay,Dine In
1001,31/01/2026 09:15 AM,Cappuccino,Coffee,1,"₹1,190.00",UPI - GPay,Dine In
1002,31/01/2026 07:40 PM,Veg Puff,Snacks,2,₹180.00,Cash,Swiggy Order
1003,31/01/2026 07:45 PM,Veg Puff,Snacks,-1,-90,Cash,Take Away
1004,31/01/2026 07:50 PM,Veg Puff,Snacks,0,0,Cash,Take Away
,,,,,,,
,,Total,,3,"₹2,560.00",,
1005,01/02/2026 10:00 AM,LATTE,Coffee,1,200,Card,Zomato
Grand Total,,,,4,"₹2,760.00",,
"""


def run(path, text, kind="sales", outlet="Outlet 1", name="pos.csv", options=None, mapping=None):
    content = text if isinstance(text, bytes) else text.encode()
    sheet, grid = next(iter(importer.read_file(name, content).items()))
    header = importer.find_header(grid, kind)
    mapping = mapping or importer.suggest_mapping(grid, header, kind)
    if options is None:
        options, _ = importer.suggest_options(grid, header, mapping)
        options.default_outlet = outlet
    prepared = importer.prepare(grid, header, kind, mapping, options, db.outlets(path))
    layout = importer.layout_key(kind, importer.headers_of(grid, header))
    return prepared, importer.commit(path, prepared, name, importer.file_key(kind, sheet, content), layout)


def workbook(rows, merged=()):
    book = Workbook()
    for row in rows:
        book.active.append(row)
    for area in merged:
        book.active.merge_cells(area)
    buffer = io.BytesIO()
    book.save(buffer)
    return buffer.getvalue()


def test_messy_export(empty_db):
    prepared, result = run(empty_db, MESSY)
    assert prepared.skip_reasons == {"total row": 2, "zero or negative quantity (return)": 2, "blank row": 1}
    assert (result.added, result.duplicates, result.skipped) == (4, 0, 5)
    assert prepared.rows_read == 9
    sales = db.query(empty_db, "SELECT * FROM sales ORDER BY sale_id")
    assert sales["amount"].sum() == 1190 * 2 + 180 + 200
    assert sales["date"].tolist() == ["2026-01-31"] * 3 + ["2026-02-01"]
    assert sales["hour"].tolist() == [9, 9, 19, 10]
    assert sales["channel"].tolist() == ["Dine-in", "Dine-in", "Swiggy", "Zomato"]
    assert sales["payment_mode"].tolist() == ["UPI", "UPI", "Cash", "Card"]
    assert sales["weekday"].iloc[0] == "Saturday" and sales["is_weekend"].iloc[0] == 1
    assert sales["order_id"].nunique() == 3


def test_header_found_below_title_lines():
    grid = importer.read_file("x.csv", MESSY.encode())["Data"]
    assert importer.find_header(grid, "sales") == 4
    assert importer.suggest_mapping(grid, 4, "sales") == {
        "bill_no": "Bill No", "date": "Bill Date", "item": "Item Name", "category": "Category", "quantity": "Qty",
        "amount": "Net Amount", "payment_mode": "Payment Mode", "channel": "Order Type"}


@pytest.mark.parametrize("headers, field, expected", [
    (["Date", "Item", "Item Code", "Qty", "Rate", "Amount", "CGST"], "item", "Item"),
    (["Date", "Item", "Qty", "Rate", "Amount", "CGST Amount"], "amount", "Amount"),
    (["Date", "Item", "Qty", "Rate", "Amount"], "unit_price", "Rate"),
    (["Invoice No.", "Invoice Date", "Product", "Units", "Total"], "bill_no", "Invoice No."),
    (["Invoice No.", "Invoice Date", "Product", "Units", "Total"], "date", "Invoice Date"),
    (["Date", "Store Name", "Item", "Qty", "Total"], "outlet", "Store Name"),
    (["Date", "Payment Type", "Order Type", "Item", "Qty", "Total"], "channel", "Order Type"),
])
def test_column_suggestions(headers, field, expected):
    assert importer.suggest_mapping([headers], 0, "sales")[field] == expected


def test_same_file_twice_adds_nothing(empty_db):
    run(empty_db, MESSY)
    _, again = run(empty_db, MESSY)
    assert again.added == 0 and again.already_imported
    assert db.query(empty_db, "SELECT COUNT(*) n FROM sales")["n"][0] == 4


def test_same_rows_in_a_resaved_or_overlapping_file_add_only_new_rows(empty_db):
    run(empty_db, MESSY)
    _, result = run(empty_db, MESSY + "1006,02/02/2026 10:00 AM,Latte,Coffee,1,200,Card,Zomato\n", name="renamed.csv")
    assert (result.added, result.duplicates) == (1, 4)


def test_identical_lines_on_one_bill_are_both_kept_and_a_third_is_added_later(empty_db):
    head = "Bill No,Date,Item,Qty,Amount\n"
    line = "7,31/01/2026,Latte,1,200\n"
    assert run(empty_db, head + line * 2)[1].added == 2
    assert run(empty_db, head + line * 3)[1].added == 1


def test_same_bill_number_at_the_other_outlet_is_a_different_sale(empty_db):
    text = "Outlet,Bill No,Date,Item,Qty,Amount\nOutlet 1,7,31/01/2026,Latte,1,200\nOutlet 2,7,31/01/2026,Latte,1,200\n"
    assert run(empty_db, text, outlet=None)[1].added == 2


def test_renaming_an_outlet_does_not_break_deduplication(empty_db):
    run(empty_db, MESSY)
    db.rename_outlets(empty_db, ["Outlet 2", "Outlet 1"])  # swap, the hardest case
    assert db.query(empty_db, "SELECT DISTINCT outlet FROM sales")["outlet"].tolist() == ["Outlet 2"]
    assert run(empty_db, MESSY + "\n", outlet="Outlet 2")[1].added == 0


def test_unknown_outlet_is_reported_and_can_be_matched(empty_db):
    text = "Store,Bill No,Date,Item,Qty,Amount\nCafe - Sec 18,7,31/01/2026,Latte,1,200\n"
    prepared, _ = run(empty_db, text, outlet=None)
    assert prepared.unknown_outlets == ["Cafe - Sec 18"] and not prepared.rows
    prepared, _ = run(empty_db, text + "\n", options=Options(outlet_aliases={"Cafe - Sec 18": "Outlet 2"}))
    assert prepared.rows[0]["outlet"] == "Outlet 2"


def test_excel_register_with_merged_dates_and_section_totals(empty_db):
    content = workbook([
        ["Daily Register", None, None, None],
        ["Date", "Item", "Qty", "Amount"],
        [datetime(2026, 1, 31), "Latte", 2, 400],
        [None, "Puff", 1, 90],
        ["Total", None, 3, 490],
        [datetime(2026, 2, 1), "Latte", 1, 200],
        [None, "Total Detox Juice", 1, 150],
    ], merged=["A1:D1", "A3:A4"])
    prepared, result = run(empty_db, content, name="register.xlsx")
    assert result.added == 4 and prepared.skip_reasons == {"total row": 1}
    assert [r["date"] for r in prepared.rows] == ["2026-01-31"] * 2 + ["2026-02-01"] * 2


def test_excel_swapped_dates_are_detected():
    grid = [["Date", "Item", "Qty", "Amount"], ["31/01/2026", "Latte", 1, 200],
            [datetime(2026, 1, 2), "Latte", 1, 200], [datetime(2026, 2, 2), "Latte", 1, 200]]
    options, notes = importer.suggest_options(grid, 0, importer.suggest_mapping(grid, 0, "sales"))
    assert options.swap_excel_dates and any("swapped" in n for n in notes)
    options.default_outlet = "Outlet 1"
    rows = importer.prepare(grid, 0, "sales", importer.suggest_mapping(grid, 0, "sales"), options, OUTLETS).rows
    assert [r["date"] for r in rows] == ["2026-01-31", "2026-02-01", "2026-02-02"]


def test_month_first_file_is_detected():
    grid = [["Date", "Item", "Qty"], ["01/31/2026", "Latte", 1], ["02/01/2026", "Latte", 1]]
    options, _ = importer.suggest_options(grid, 0, importer.suggest_mapping(grid, 0, "sales"))
    assert options.day_first is False


def test_unreadable_values_cancelled_bills_and_repeated_headings(empty_db):
    text = ("Bill No,Date,Item,Qty,Rate,Amount,Status\n1,31/01/2026,Latte,2,200,,Paid\n2,99/99/2026,Latte,1,200,200,Paid\n"
            "Bill No,Date,Item,Qty,Rate,Amount,Status\n3,31/01/2026,,1,200,200,Paid\n4,31/01/2026,Latte,x,200,200,Paid\n"
            "5,31/01/2026,Latte,1,200,200,Cancelled\n6,31/01/2026,Latte,1,200,n/a!,Paid\n")
    prepared, _ = run(empty_db, text)
    assert prepared.rows[0]["amount"] == 400  # quantity x rate when the total is empty
    assert prepared.skip_reasons == {"unreadable date": 1, "repeated heading row": 1, "missing item name": 1,
                                     "unreadable quantity": 1, "cancelled bill": 1, "unreadable amount": 1}


def test_mapping_is_remembered_but_the_outlet_is_not(empty_db):
    key = importer.layout_key("sales", ["Bill No", "Date"])
    importer.save_layout(empty_db, key, {"date": "Date"}, Options(day_first=False, default_outlet="Outlet 1"))
    mapping, options = importer.load_layout(empty_db, importer.layout_key("sales", [" bill no. ", "DATE"]))
    assert mapping == {"date": "Date"} and options.day_first is False and options.default_outlet is None
    assert importer.load_layout(empty_db, "other") is None


def test_html_saved_as_xls_semicolons_and_utf16(empty_db):
    html = ("<html><table><tr><td colspan=3>Report</td></tr><tr><th>Date</th><th>Item</th><th>Qty</th><th>Amount</th></tr>"
            "<tr><td>31/01/2026</td><td>Tea &amp; Toast</td><td>1</td><td>150</td></tr></table></html>")
    assert run(empty_db, html, name="r.xls")[0].rows[0]["item"] == "Tea & Toast"
    assert run(empty_db, "Date;Item;Qty;Amount\n31/01/2026;Latte;1;1,200\n")[0].rows[0]["amount"] == 1200
    assert run(empty_db, "Date\tItem\tQty\tAmount\n31/01/2026\tMocha\t1\t220\n".encode("utf-16"))[1].added == 1


@pytest.mark.parametrize("content", [b"", b"   ", b"PK\x03\x04broken", b"%PDF-1.7 x", b"\x00\x01\x02\x00", b"hello"])
def test_unreadable_files_give_a_clear_message(content):
    with pytest.raises(UnreadableFile):
        importer.read_file("bad.xlsx", content)


def test_wastage_import_costs_and_reasons(empty_db):
    with db.connect(empty_db) as conn:
        conn.execute("INSERT INTO items (item, unit_cost) VALUES ('Veg Puff', 30)")
    text = ("Date,Item,Wastage Qty,Reason,Staff\n31/01/2026,VEG PUFF,3,Left over at night,Ravi\n"
            "31/01/2026,Muffin,1,expired,Ravi\nTotal,,4,,\n")
    prepared, result = run(empty_db, text, kind="wastage")
    assert result.added == 2 and prepared.skip_reasons == {"total row": 1}
    waste = db.query(empty_db, "SELECT * FROM wastage ORDER BY wastage_id")
    assert waste["item"][0] == "Veg Puff" and waste["waste_value"][0] == 90
    assert waste["reason"].tolist() == ["unsold at closing", "expired"]
    assert waste["waste_value"].isna()[1]  # unknown cost stays unknown, not zero


def test_review_import(empty_db):
    text = "Review Date,Platform,Rating,Review\n31/01/2026,Google Maps,4/5,Total waste of time\n31/01/2026,Zomato,12,x\n"
    prepared, result = run(empty_db, text, kind="reviews")
    assert result.added == 1 and prepared.rows[0]["source"] == "Google" and prepared.rows[0]["rating"] == 4
    assert prepared.skip_reasons == {"unreadable rating": 1}


def test_preview_counts_duplicates_and_warns_about_a_second_source(empty_db):
    run(empty_db, MESSY)
    grid = [["Date", "Item", "Qty"], ["31/01/2026", "Latte", 5]]
    prepared = importer.prepare(grid, 0, "sales", {"date": "Date", "item": "Item", "quantity": "Qty"},
                                Options(default_outlet="Outlet 1"), OUTLETS)
    stored, warnings = importer.check_existing(empty_db, prepared, "another-layout")
    assert stored == 0 and "counted twice" in warnings[0]


def test_undo_import(empty_db):
    run(empty_db, MESSY)
    assert importer.undo_import(empty_db, 1) == 4
    assert db.query(empty_db, "SELECT COUNT(*) n FROM sales")["n"][0] == 0
    assert run(empty_db, MESSY)[1].added == 4


def test_failed_import_leaves_nothing_behind(empty_db, monkeypatch):
    monkeypatch.setitem(importer._INSERTS, "sales", "INSERT INTO missing_table VALUES (1)")
    with pytest.raises(Exception):
        run(empty_db, MESSY)
    assert db.query(empty_db, "SELECT COUNT(*) n FROM imports")["n"][0] == 0


def test_missing_fields():
    assert importer.missing_fields("sales", {"date": "D"}, Options()) == ["Item", "Quantity", "Outlet"]
