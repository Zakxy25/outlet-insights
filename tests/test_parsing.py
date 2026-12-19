from datetime import date, datetime, time

import pytest

from outlet_insights.parsing import parse_date, parse_number, parse_rating, parse_time


@pytest.mark.parametrize("value, expected", [
    ("31/01/2026", (date(2026, 1, 31), None)),
    ("05/02/2026", (date(2026, 2, 5), None)),  # day first, not 2 May
    ("5-2-26", (date(2026, 2, 5), None)),
    ("31.01.2026", (date(2026, 1, 31), None)),
    ("2026-02-05", (date(2026, 2, 5), None)),  # ISO must not be flipped
    ("31-Jan-2026", (date(2026, 1, 31), None)),
    ("1st February 2026", (date(2026, 2, 1), None)),
    ("Sat, 31 Jan 2026", (date(2026, 1, 31), None)),
    ("Jan 31, 2026", (date(2026, 1, 31), None)),
    ("20260131", (date(2026, 1, 31), None)),
    ("31/01/2026 07:05 PM", (date(2026, 1, 31), "19:05")),
    ("31/01/2026 19:05:44", (date(2026, 1, 31), "19:05")),
    ("2026-01-31T19:05:44", (date(2026, 1, 31), "19:05")),
    (datetime(2026, 1, 31, 19, 5), (date(2026, 1, 31), "19:05")),
    (46053, (date(2026, 1, 31), None)),  # Excel day number
    (46053.5, (date(2026, 1, 31), "12:00")),
])
def test_dates(value, expected):
    assert parse_date(value) == expected


@pytest.mark.parametrize("value", ["", None, "Total", "31/02/2026", "01/31/2026", "Cappuccino", 12, "12", True])
def test_not_dates(value):
    assert parse_date(value) is None


def test_month_first_and_excel_swap():
    assert parse_date("01/31/2026", day_first=False)[0] == date(2026, 1, 31)
    assert parse_date(datetime(2026, 5, 2), swap_excel=True)[0] == date(2026, 2, 5)


@pytest.mark.parametrize("value, expected", [
    ("7:05 PM", "19:05"), ("12:10 am", "00:10"), ("12:10 PM", "12:10"), ("19:05:30", "19:05"), ("7 pm", "19:00"),
    (time(7, 5), "07:05"), (0.5, "12:00"), ("25:00", None), ("", None), ("abc", None), ("19:05 PM", "19:05"),
])
def test_times(value, expected):
    assert parse_time(value) == expected


@pytest.mark.parametrize("value, expected", [
    ("₹ 1,23,456.50", 123456.5), ("Rs. 250/-", 250), ("Rs 250", 250), ("INR 99", 99), ("(250)", -250), ("-2", -2),
    ("2 nos", 2), ("250-", -250), (3, 3), ("abc", None), ("", None), ("12/13", None), ("1.2.3", None), ("-", None),
])
def test_numbers(value, expected):
    assert parse_number(value) == expected


@pytest.mark.parametrize("value, expected", [
    ("4", 4), ("4/5", 4), ("8/10", 4), ("★★★", 3), ("5 stars", 5), ("4.5", 4.5), ("9", None), ("good", None)])
def test_ratings(value, expected):
    assert parse_rating(value) == expected
