"""Turn the many ways people write dates, times and rupee amounts into plain values."""

from __future__ import annotations

import math
import re
from datetime import date, datetime, time, timedelta

_MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], start=1)}
_ISO = re.compile(r"^(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})(?!\d)")
_NUMERIC = re.compile(r"^(\d{1,2})\s*[-/. ]\s*(\d{1,2})\s*[-/. ]\s*(\d{4}|\d{2})(?!\d)")
_DAY_NAME = re.compile(r"^(\d{1,2})(?:st|nd|rd|th)?[\s\-/,.]*([a-z]{3,9})[\s\-/,.']*(\d{4}|\d{2})(?!\d)")
_NAME_DAY = re.compile(r"^([a-z]{3,9})[\s\-/.]*(\d{1,2})(?:st|nd|rd|th)?[\s\-/,.]+(\d{4})(?!\d)")
_COMPACT = re.compile(r"^(20\d{2})(\d{2})(\d{2})$")
_WEEKDAY = re.compile(r"^(?:mon|tues?|wed(?:nes)?|thu(?:rs)?|fri|sat(?:ur)?|sun)(?:day)?[\s,.\-]+")
_TIME = re.compile(r"^(\d{1,2})[:.](\d{2})(?:[:.](\d{2})(?:\.\d+)?)?\s*([ap]\.?\s?m\.?)?\b")
_HOUR_ONLY = re.compile(r"^(\d{1,2})\s*([ap])\.?m\.?$")
_NUMBER = re.compile(r"^[-+]?(?:\d+(?:\.\d*)?|\.\d+)")


def is_blank(value: object) -> bool:
    if value is None:
        return True
    if isinstance(value, float):
        return math.isnan(value)
    return isinstance(value, str) and not value.strip()


def clean_text(value: object) -> str:
    """Trimmed text; 101.0 (how Excel stores bill 101) becomes '101'."""
    if is_blank(value):
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return " ".join(str(value).replace("\u00a0", " ").split())


def parse_date(value: object, day_first: bool = True, swap_excel: bool = False) -> tuple[date, str | None] | None:
    """Return (date, 'HH:MM' or None), or None when the value is not a date.

    An impossible date such as 01/31/2026 in day-first mode is rejected, never silently
    reinterpreted, because guessing row by row would mix up months.

    swap_excel undoes a known Excel problem: on a US-format computer Excel reads 05/02/2026
    as 2 May and stores it as a real date, while leaving 31/01/2026 as text.
    """
    if is_blank(value) or isinstance(value, bool):
        return None
    if isinstance(value, datetime):
        day = value.date()
        if swap_excel and day.day <= 12:
            day = day.replace(month=day.day, day=day.month)
        clock = value.time()
        return day, None if clock == time(0, 0) else clock.strftime("%H:%M")
    if isinstance(value, date):
        return value, None
    if isinstance(value, (int, float)):
        return _from_serial(float(value))
    text = clean_text(value).lower()
    text = _WEEKDAY.sub("", text)
    match, parts = _ISO.match(text), None
    if match:
        parts = (match[1], match[2], match[3])
    elif match := _NUMERIC.match(text):
        parts = (match[3], match[2], match[1]) if day_first else (match[3], match[1], match[2])
    elif match := _DAY_NAME.match(text):
        parts = (match[3], _MONTHS.get(match[2][:3], 0), match[1])
    elif match := _NAME_DAY.match(text):
        parts = (match[3], _MONTHS.get(match[1][:3], 0), match[2])
    elif match := _COMPACT.match(text):
        parts = (match[1], match[2], match[3])
    elif re.fullmatch(r"\d{5}(\.\d+)?", text):
        return _from_serial(float(text))
    if not parts:
        return None
    year, month, day_number = (int(p) for p in parts)
    try:
        parsed = date(year + 2000 if year < 100 else year, month, day_number)
    except ValueError:
        return None
    return parsed, parse_time(text[match.end():].strip(" t,-|"))


def _from_serial(number: float) -> tuple[date, str | None] | None:
    if not 36526 <= number < 73051:  # years 2000 to 2099 as Excel day numbers
        return None
    moment = datetime(1899, 12, 30) + timedelta(days=int(number), seconds=round((number % 1) * 86400))
    return moment.date(), moment.strftime("%H:%M") if number % 1 else None


def parse_time(value: object) -> str | None:
    """Return 'HH:MM' in 24-hour form, or None."""
    if is_blank(value):
        return None
    if isinstance(value, (datetime, time)):
        return value.strftime("%H:%M")
    if isinstance(value, timedelta):
        minutes = int(value.total_seconds() // 60) % 1440
        return f"{minutes // 60:02d}:{minutes % 60:02d}"
    if isinstance(value, (int, float)):
        if 0 <= value < 1:
            minutes = round(value * 1440) % 1440
            return f"{minutes // 60:02d}:{minutes % 60:02d}"
        return f"{int(value):02d}:00" if float(value).is_integer() and 1 <= value <= 23 else None
    text = clean_text(value).lower()
    if match := _HOUR_ONLY.match(text):
        hour, minute, half = int(match[1]), 0, match[2]
    elif match := _TIME.match(text):
        hour, minute, half = int(match[1]), int(match[2]), (match[4] or "")[:1]
    else:
        parsed = parse_date(value)
        return parsed[1] if parsed else None
    if half and not 1 <= hour <= 12:
        half = ""  # '19:05 PM' is written by some systems; trust the 24-hour clock
    if half == "p" and hour < 12:
        hour += 12
    elif half == "a" and hour == 12:
        hour = 0
    return f"{hour:02d}:{minute:02d}" if hour < 24 and minute < 60 else None


def parse_number(value: object) -> float | None:
    """Read '₹ 1,23,456.50', 'Rs. 250/-', '(250)' or '2 nos'. None when there is no number."""
    if is_blank(value) or isinstance(value, (bool, date, time)):
        return None
    if isinstance(value, (int, float)):
        return float(value) if math.isfinite(value) else None
    text = clean_text(value).lower()
    text = re.sub(r"₹|\brs\.?|\binr\b", "", text).replace(",", "").replace("/-", "").replace("−", "-")
    text = re.sub(r"\s+", "", text)
    negative = text.startswith("(") and text.endswith(")") or text.endswith("-")
    text = text.strip("()") if negative else text
    match = _NUMBER.match(text)
    if not match or not re.fullmatch(r"-?|[a-z.]*", text[match.end():]):
        return None
    number = float(match[0])
    return -abs(number) if negative else number


def parse_rating(value: object) -> float | None:
    """Read '4', '4.5', '4/5', '8/10', '5 stars' or '★★★★' as a 0-5 rating."""
    text = clean_text(value).lower()
    if "★" in text or "⭐" in text:
        return float(min(text.count("★") + text.count("⭐"), 5))
    if match := re.fullmatch(r"(\d+(?:\.\d+)?)\s*(?:/|out of)\s*(5|10)", text):
        number = float(match[1]) * 5 / float(match[2])
    else:
        number = parse_number(value)
    return round(number, 2) if number is not None and 0 <= number <= 5 else None


def escape_markdown(text: str) -> str:
    """Show model or customer text as plain words: no links, images, HTML or formulas."""
    return re.sub(r"([\\\[\]<>$`*_#|~])", r"\\\1", text)


def rupees(value: float | None, decimals: int = 0) -> str:
    """₹12,34,567 in Indian digit grouping."""
    if value is None or math.isnan(value):
        return "–"
    number = f"{abs(value):.{decimals}f}"
    sign = "-" if value < 0 and float(number) else ""
    digits, _, fraction = number.partition(".")
    if len(digits) > 3:
        digits = re.sub(r"(?<=\d)(?=(\d\d)+$)", ",", digits[:-3]) + "," + digits[-3:]
    return f"{sign}₹{digits}{'.' + fraction if fraction else ''}"
