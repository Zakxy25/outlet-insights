"""Import sales, wastage and reviews from files whose layout we do not control.

The flow, used by the Import page and by the tests:

    sheets   = read_file(name, content)          raw cells, exactly as in the file
    header   = find_header(grid, kind)           skips logo and title lines
    mapping  = suggest_mapping(...)              owner corrects this on screen
    prepared = prepare(...)                      clean rows + every skipped row with a reason
    result   = commit(...)                       one transaction, duplicates ignored
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import sqlite3
import zipfile
from collections import Counter
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta
from functools import lru_cache
from html.parser import HTMLParser

from . import db
from .column_rules import FIELDS, match_score, normalise
from .config import WASTE_REASONS
from .parsing import clean_text, is_blank, parse_date, parse_number, parse_rating, parse_time

Grid = list[list[object]]
HEADER_SEARCH_ROWS = 40

_TOTAL_WORDS = r"(?:amount|amt|sales?|qty|quantity|items?|bills?|value|collection|revenue|wastage|cost|rs|inr)"
_TOTAL = re.compile(
    r"^(?:(?:grand|sub|net|bill|day|daily|page|outlet|store|category|overall|gross|final)[\s-]*)?totals?"
    rf"(?:\s+{_TOTAL_WORDS})*\s*(?:(?:for|of|on)\b.*)?[\s:.\-=₹\d,/]*$", re.I)
_CANCELLED = re.compile(r"\b(cancel\w*|void\w*|refund\w*|return\w*|deleted)\b", re.I)


class UnreadableFile(ValueError):
    """The file cannot be read. The message is written for the owner, not a developer."""


@dataclass
class Options:
    day_first: bool = True
    swap_excel_dates: bool = False
    fill_down: bool = False
    default_outlet: str | None = None
    default_source: str | None = None
    outlet_aliases: dict[str, str] = field(default_factory=dict)


@dataclass
class Skipped:
    file_row: int
    reason: str
    content: str


@dataclass
class Prepared:
    kind: str
    rows: list[dict]
    skipped: list[Skipped]
    warnings: list[str]
    unknown_outlets: list[str]
    rows_read: int
    returns_value: float = 0.0  # rupees on skipped return lines
    file_total: float | None = None  # the amount on the file's own (grand) total row

    @property
    def skip_reasons(self) -> dict[str, int]:
        return dict(Counter(s.reason for s in self.skipped).most_common())

    def total_check(self) -> tuple[bool, float] | None:
        """(agrees, difference) between the file's own total and the rows read, or None without a total.

        Some systems subtract returns from the total and some do not, so either is accepted.
        """
        if self.kind != "sales" or self.file_total is None:
            return None
        gross = sum(r["amount"] or 0 for r in self.rows)
        difference = min((self.file_total - gross, self.file_total - gross + self.returns_value), key=abs)
        return abs(difference) <= max(1.0, 0.00001 * abs(self.file_total)), difference


@dataclass
class ImportResult:
    added: int
    duplicates: int
    skipped: int
    already_imported: bool = False


# ---------------------------------------------------------------- reading files

def read_file(name: str, content: bytes) -> dict[str, Grid]:
    """Return {sheet name: rows of cells}. The real file type is detected from its content,
    because many billing systems save HTML or text with an .xls name."""
    if not content.strip():
        raise UnreadableFile("This file is empty. Please export it again.")
    try:
        if content[:4] == b"PK\x03\x04":
            sheets = _read_xlsx(content)
        elif content[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
            sheets = _read_xls(content)
        elif content[:5] == b"%PDF-":
            raise UnreadableFile("This is a PDF. Please export the report as Excel or CSV instead.")
        else:
            text = _decode(content)
            start = text.lstrip()[:2000].lower()
            is_html = start.startswith("<") and ("<table" in text.lower() or "<html" in start)
            sheets = _read_html(text) if is_html else {"Data": _read_csv(text)}
    except UnreadableFile:
        raise
    except Exception as exc:  # damaged files fail in many library-specific ways
        raise UnreadableFile(
            f"'{name}' could not be read. It may be damaged or password protected. "
            "Open it in Excel, choose Save As > CSV UTF-8, and upload that file."
        ) from exc
    sheets = {title: grid for title, grid in sheets.items() if any(not is_blank(c) for r in grid for c in r)}
    if not sheets:
        raise UnreadableFile("No data was found in this file.")
    return sheets


def _read_xlsx(content: bytes) -> dict[str, Grid]:
    from openpyxl import load_workbook

    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        if sum(info.file_size for info in archive.infolist()) > 1_500_000_000:
            raise UnreadableFile("This workbook is too large. Please export a shorter date range.")
    book = load_workbook(io.BytesIO(content), data_only=True)
    return {sheet.title: [list(row) for row in sheet.iter_rows(values_only=True)] for sheet in book.worksheets}


def _read_xls(content: bytes) -> dict[str, Grid]:
    import xlrd

    book = xlrd.open_workbook(file_contents=content)

    def convert(cell):
        if cell.ctype == xlrd.XL_CELL_DATE:
            if cell.value < 1:
                return cell.value
            return xlrd.xldate_as_datetime(cell.value, book.datemode)
        return None if cell.ctype in (xlrd.XL_CELL_EMPTY, xlrd.XL_CELL_BLANK, xlrd.XL_CELL_ERROR) else cell.value

    return {s.name: [[convert(c) for c in s.row(i)] for i in range(s.nrows)] for s in book.sheets()}


def _decode(content: bytes) -> str:
    if content[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return content.decode("utf-16")
    if b"\x00" in content[:2000]:
        raise UnreadableFile("This file type is not supported. Please upload a CSV or Excel file.")
    for encoding in ("utf-8-sig", "cp1252"):
        try:
            return content.decode(encoding)
        except UnicodeDecodeError:
            continue
    return content.decode("latin-1")


def _read_csv(text: str) -> Grid:
    """Pick the separator that splits most lines into the same number of columns (above one)."""
    best: tuple[int, int, Grid] | None = None
    for separator in (",", ";", "\t", "|"):
        rows = list(csv.reader(io.StringIO(text, newline=""), delimiter=separator))
        widths = Counter(len(r) for r in rows[:500] if len(r) > 1)
        if widths:
            width, count = widths.most_common(1)[0]
            if best is None or (count, width) > best[:2]:
                best = (count, width, rows)
    if best is None:
        raise UnreadableFile("Only one column was found. Please export the report as CSV or Excel.")
    return best[2]


class _TableParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.rows: Grid = []
        self.cell: list[str] | None = None
        self.span = 1

    def handle_starttag(self, tag, attrs):
        if tag == "tr":
            self._close_cell()
            self.rows.append([])
        elif tag in ("td", "th"):
            self._close_cell()
            self.cell = []
            span = dict(attrs).get("colspan") or "1"
            self.span = min(int(span), 100) if span.isdigit() else 1

    def handle_data(self, data):
        if self.cell is not None:
            self.cell.append(data)

    def handle_endtag(self, tag):
        if tag in ("td", "th", "tr", "table"):
            self._close_cell()

    def _close_cell(self):
        if self.cell is not None:
            if not self.rows:
                self.rows.append([])
            self.rows[-1] += ["".join(self.cell).strip()] + [None] * (self.span - 1)
            self.cell = None


def _read_html(text: str) -> dict[str, Grid]:
    parser = _TableParser()
    parser.feed(text)
    parser.close()
    return {"Data": parser.rows}


# ------------------------------------------------------- understanding the layout

def find_header(grid: Grid, kind: str) -> int:
    """Index of the row that looks most like column headings."""
    best_row, best_score = 0, float("-inf")
    for index, row in enumerate(grid[:HEADER_SEARCH_ROWS]):
        cells = [c for c in row if not is_blank(c)]
        if len(cells) < 2:
            continue
        hits = sum(1 for f in FIELDS[kind].values() if any(match_score(c, f) for c in cells))
        values = sum(1 for c in cells if not isinstance(c, str) or parse_number(c) is not None or parse_date(c))
        score = 3 * hits + 0.1 * len(cells) - 2 * values
        if score > best_score:
            best_row, best_score = index, score
    return best_row


def guess_kind(grid: Grid, sheet: str = "") -> str | None:
    """What the file seems to contain. A wastage register has a date, item and quantity too,
    so without this check it could be imported as sales by mistake."""
    def found(kind: str) -> tuple[set[str], list[str], Grid]:
        header = find_header(grid, kind)
        return set(suggest_mapping(grid, header, kind)), [normalise(h) for h in headers_of(grid, header)], grid[:header]

    reviews, _, _ = found("reviews")
    if {"date", "rating"} <= reviews:
        return "reviews"
    sales, headers, title = found("sales")
    words = " ".join([normalise(sheet), *headers, *(normalise(c) for row in title for c in row)])
    if re.search(r"\b(wast\w*|spoil\w*)\b", words) or ("reason" in found("wastage")[0] and "amount" not in sales):
        return "wastage"
    if "date" not in sales:
        return "items" if {"item", "unit_cost"} <= found("items")[0] else None
    return "sales" if {"item", "quantity"} <= sales else None


def match_outlet(text: str, outlet_names: list[str]) -> str | None:
    """The one outlet that a longer or shorter name clearly refers to: 'Outlet 1 - Lake View' is 'Outlet 1'."""
    words = f" {normalise(text)} "
    hits = [n for n in outlet_names if f" {normalise(n)} " in words or (len(words) > 4 and words in f" {normalise(n)} ")]
    return hits[0] if len(hits) == 1 else None


def title_outlet(grid: Grid, header_row: int) -> str | None:
    """The outlet named in the lines above the headings, e.g. 'Outlet: Outlet 1 - Lake View'."""
    for row in grid[:header_row]:
        for position, cell in enumerate(row):
            match = re.match(r"^\s*(?:outlet|store|branch|location)(?:\s+name)?\s*[:=]\s*(.*)$", cell, re.I) if isinstance(cell, str) else None
            if match:
                following = next((clean_text(c) for c in row[position + 1:] if not is_blank(c)), "")
                return clean_text(match[1]) or following or None
    return None


def headers_of(grid: Grid, header_row: int) -> list[str]:
    """Unique, non-empty column names for the header row."""
    width = max(len(r) for r in grid)
    cells = list(grid[header_row]) + [None] * (width - len(grid[header_row]))
    names: list[str] = []
    for position, cell in enumerate(cells, start=1):
        base = clean_text(cell) or f"Column {position}"
        name, copy = base, 2
        while name in names:
            name, copy = f"{base} ({copy})", copy + 1
        names.append(name)
    return names


def suggest_mapping(grid: Grid, header_row: int, kind: str) -> dict[str, str]:
    """Best guess of {field: column name}. Each column is used at most once."""
    headers = headers_of(grid, header_row)
    candidates = sorted(
        ((match_score(h, f), name, h) for name, f in FIELDS[kind].items() for h in headers),
        key=lambda c: -c[0])
    mapping: dict[str, str] = {}
    for score, name, header in candidates:
        if score > 0 and name not in mapping and header not in mapping.values():
            mapping[name] = header
    if "date" not in mapping:  # unhelpful heading: look for a column full of dates
        sample = grid[header_row + 1: header_row + 60]
        for position, header in enumerate(headers):
            cells = [r[position] for r in sample if position < len(r) and not is_blank(r[position])]
            dated = sum(1 for c in cells if not isinstance(c, (int, float)) and parse_date(c))
            if header not in mapping.values() and len(cells) >= 2 and dated / len(cells) > 0.7:
                mapping["date"] = header
                break
    return mapping


def suggest_options(grid: Grid, header_row: int, mapping: dict[str, str]) -> tuple[Options, list[str]]:
    """Detect date order, Excel-swapped dates and bills whose details appear only on their first line."""
    options, notes = Options(), []
    headers = headers_of(grid, header_row)
    if "date" not in mapping or mapping["date"] not in headers:
        return options, notes
    date_col = headers.index(mapping["date"])
    item_col = headers.index(mapping["item"]) if mapping.get("item") in headers else None
    body = [r + [None] * (len(headers) - len(r)) for r in grid[header_row + 1:]]
    cells = [r[date_col] for r in body if not is_blank(r[date_col])]
    texts = [c for c in cells if isinstance(c, str)]
    only_day_first = sum(1 for t in texts if parse_date(t, True) and not parse_date(t, False))
    only_month_first = sum(1 for t in texts if parse_date(t, False) and not parse_date(t, True))
    if only_month_first and not only_day_first:
        options.day_first = False
        notes.append("Dates in this file look month-first (01/31/2026), so that order was selected. Please check.")
    real = [c for c in cells if isinstance(c, datetime)]
    if only_day_first and len(real) >= 2 and all(c.day <= 12 for c in real):
        options.swap_excel_dates = True
        notes.append("Excel appears to have swapped day and month in some dates. The fix is switched on below. "
                     "Please check the dates in the preview.")
    if item_col is not None:
        options.fill_down = any(
            is_blank(r[date_col]) and not is_blank(r[item_col]) and not _is_total([r[item_col]]) for r in body)
    if options.fill_down:
        notes.append("Some rows have an item but no date. They will use the date and bill details from the row above.")
    return options, notes


def layout_key(kind: str, headers: list[str]) -> str:
    joined = "|".join([kind] + [normalise(h) for h in headers])
    return hashlib.sha256(joined.encode()).hexdigest()


def save_layout(db_path, key: str, mapping: dict[str, str], options: Options) -> None:
    """Remember a confirmed mapping. The chosen outlet is deliberately not remembered: exports from
    both outlets often share one layout, and reusing the last choice would misfile sales."""
    stored = asdict(options) | {"default_outlet": None}
    with db.connect(db_path) as conn:
        conn.execute("INSERT OR REPLACE INTO column_mappings VALUES (?, ?, ?)",
                     (key, json.dumps({"mapping": mapping, "options": stored}), db.now_text()))


def load_layout(db_path, key: str) -> tuple[dict[str, str], Options] | None:
    with db.connect(db_path) as conn:
        row = conn.execute("SELECT mapping FROM column_mappings WHERE layout_key = ?", (key,)).fetchone()
    if not row:
        return None
    saved = json.loads(row["mapping"])
    return saved["mapping"], Options(**saved["options"])


# ------------------------------------------------------------- cleaning the rows

def missing_fields(kind: str, mapping: dict[str, str], options: Options) -> list[str]:
    """What the owner still has to choose before importing."""
    missing = [f.label for name, f in FIELDS[kind].items() if f.required and not mapping.get(name)]
    if kind != "items" and not mapping.get("outlet") and not options.default_outlet:
        missing.append("Outlet")
    if kind == "reviews" and not mapping.get("source") and not options.default_source:
        missing.append("Source")
    return missing


def _is_total(cells: list[object]) -> bool:
    return any(isinstance(c, str) and _TOTAL.match(" ".join(c.split())) for c in cells)


def _pick(text: str, choices: dict[str, str], default: str) -> str:
    """First choice whose pattern occurs in the text."""
    return next((name for name, pattern in choices.items() if re.search(pattern, text, re.I)), default)


_CHANNELS = {"Swiggy": "swiggy", "Zomato": "zomato", "Dine-in": r"dine|table|eat.?in",
             "Takeaway": r"take.?a?way|take.?out|parcel|pick.?up|to.?go|counter"}
_PAYMENTS = {"UPI": r"\bupi\b|g.?pay|google pay|phone.?pe|paytm|bhim", "Card": "card|visa|master|rupay", "Cash": "cash"}
_REASONS = {"expired": "expir|stale|spoil|rotten|out ?dated", "unsold at closing": "unsold|clos|left.?over|excess|not sold|day end",
            "damaged": "damag|broke|spill|drop|fell|crush|leak", "prep error": "prep|wrong|mistake|error|burn|over.?cook|remake"}
_SOURCES = {"Google": "google|gmb", "Zomato": "zomato", "Swiggy": "swiggy"}


def waste_reason(text: str) -> str:
    lowered = text.strip().lower()
    return lowered if lowered in WASTE_REASONS else _pick(lowered, _REASONS, "other")


def prepare(grid: Grid, header_row: int, kind: str, mapping: dict[str, str], options: Options,
            outlet_names: list[str]) -> Prepared:
    """Clean every row below the header. Nothing is dropped without a recorded reason."""
    headers = headers_of(grid, header_row)
    columns = {name: headers.index(h) for name, h in mapping.items() if h in headers}
    known = {normalise(n): n for n in outlet_names}
    known |= {normalise(k): v for k, v in options.outlet_aliases.items() if v in outlet_names}
    header_cells = [normalise(c) for c in grid[header_row]]
    rows, skipped, unknown = [], [], Counter()
    context: dict[str, object] = {}
    returns_value, totals = 0.0, []
    cached_date = lru_cache(maxsize=None)(
        lambda text: parse_date(text, options.day_first, options.swap_excel_dates))

    for index, raw in enumerate(grid[header_row + 1:], start=header_row + 2):
        cells = list(raw) + [None] * (len(headers) - len(raw))

        def skip(reason: str) -> None:
            shown = " | ".join(clean_text(c) for c in cells if not is_blank(c))
            skipped.append(Skipped(index, reason, shown[:160]))

        filled = [c for c in cells if not is_blank(c)]
        if not filled:
            skip("blank row")
            continue
        if sum(1 for a, b in zip([normalise(c) for c in cells], header_cells) if a and a == b) >= max(2, len(filled) / 2):
            skip("repeated heading row")
            continue
        get = {name: cells[position] for name, position in columns.items()}
        # Only label columns are checked, so a 'Total' mentioned in a remark does not drop the row.
        labels = [get.get(n) for n in ("date", "item", "bill_no", "outlet", "category")]
        if kind != "reviews" and _is_total(labels + filled[:1]):
            skip("total row")
            if (amount := parse_number(get.get("amount"))) is not None:
                totals.append((any("grand" in normalise(c) for c in filled), amount))
            continue
        if kind == "items":
            row = {}
            if problem := _clean_master_item(row, get):
                skip(problem)
            else:
                rows.append(row)
            continue

        raw_date = get.get("date")
        found = cached_date(raw_date)
        if options.fill_down:
            if found:
                context = {n: get.get(n) for n in ("date", "time", "bill_no", "outlet", "payment_mode", "channel", "status")}
            elif is_blank(raw_date) and context:
                for name, value in context.items():
                    if is_blank(get.get(name)):
                        get[name] = value
                found = cached_date(get.get("date"))
        if len(filled) == 1 and len(columns) > 2:
            skip("heading or note")
            continue
        if not found:
            skip("missing date" if is_blank(raw_date) else "unreadable date")
            continue
        day, clock = found
        row: dict[str, object] = {"date": day.isoformat()}

        outlet_text = clean_text(get.get("outlet"))
        outlet = known.get(normalise(outlet_text)) if outlet_text else options.default_outlet
        if outlet is None:
            unknown[outlet_text or "(blank)"] += 1
            skip("outlet not recognised")
            continue
        row["outlet"] = outlet

        problem = _CLEANERS[kind](row, get, clock, options)
        if problem:
            skip(problem)
            if "(return)" in problem:
                returns_value += abs(parse_number(get.get("amount")) or 0)
            continue
        rows.append(row)

    warnings = [] if kind == "items" else _warnings(kind, rows, columns)
    rows_read = len(rows) + len(skipped)
    # Several plain 'Total' rows are subtotals, so only a grand total or a single total is used.
    grand = [amount for is_grand, amount in totals if is_grand]
    file_total = grand[-1] if grand else totals[0][1] if len(totals) == 1 else None
    return Prepared(kind, rows, skipped, warnings, [u for u, _ in unknown.most_common() if u != "(blank)"], rows_read,
                    returns_value, file_total)


def _clean_master_item(row: dict, get: dict) -> str | None:
    row["item"] = clean_text(get.get("item"))
    if not row["item"]:
        return "missing item name"
    cost = parse_number(get.get("unit_cost"))
    if cost is None and not is_blank(get.get("unit_cost")):
        return "unreadable cost"
    if cost is not None and cost < 0:
        return "negative cost"
    flag = normalise(get.get("is_perishable"))
    row |= {"category": clean_text(get.get("category")) or None, "unit_cost": cost,
            "is_perishable": None if not flag else int(flag in {"1", "1 0", "yes", "y", "true", "perishable", "x"})}
    return None


def _clean_item_and_quantity(row: dict, get: dict) -> str | None:
    row["item"] = clean_text(get.get("item"))
    if not row["item"]:
        return "missing item name"
    quantity = parse_number(get.get("quantity"))
    if quantity is None:
        return "missing quantity" if is_blank(get.get("quantity")) else "unreadable quantity"
    if quantity <= 0:
        return "zero or negative quantity (return)"
    row["quantity"] = quantity
    return None


def _clean_sale(row: dict, get: dict, clock: str | None, options: Options) -> str | None:
    if _CANCELLED.search(clean_text(get.get("status"))):
        return "cancelled bill"
    if problem := _clean_item_and_quantity(row, get):
        return problem
    raw_amount, amount = get.get("amount"), parse_number(get.get("amount"))
    if amount is None and not is_blank(raw_amount) and clean_text(raw_amount) not in {"-", "--"}:
        return "unreadable amount"
    if amount is None and (price := parse_number(get.get("unit_price"))) is not None:
        amount = round(price * row["quantity"], 2)
    if amount is not None and amount < 0:
        return "negative amount (return)"
    channel, payment = clean_text(get.get("channel")), clean_text(get.get("payment_mode"))
    row |= {
        "amount": amount,
        "time": parse_time(get.get("time")) or clock,
        "bill_no": clean_text(get.get("bill_no")) or None,
        "category": clean_text(get.get("category")) or None,
        "channel": _pick(channel, _CHANNELS, channel) or None,
        "payment_mode": _pick(payment, _PAYMENTS, payment) or None,
    }
    return None


def _clean_waste(row: dict, get: dict, clock: str | None, options: Options) -> str | None:
    if problem := _clean_item_and_quantity(row, get):
        return problem
    value, unit_cost = parse_number(get.get("waste_value")), parse_number(get.get("unit_cost"))
    if unit_cost is None and value is not None:
        unit_cost = value / row["quantity"]
    if unit_cost is not None and unit_cost < 0:
        return "negative cost"
    row |= {"reason": waste_reason(clean_text(get.get("reason"))), "unit_cost": unit_cost,
            "logged_by": clean_text(get.get("logged_by")) or None}
    return None


def _clean_review(row: dict, get: dict, clock: str | None, options: Options) -> str | None:
    rating, text = parse_rating(get.get("rating")), clean_text(get.get("review_text"))
    if rating is None and not is_blank(get.get("rating")):
        return "unreadable rating"
    if rating is None and not text:
        return "no rating or text"
    source = clean_text(get.get("source"))
    row |= {"rating": rating, "review_text": text,
            "source": _pick(source, _SOURCES, "Other") if source else (options.default_source or "Other")}
    return None


_CLEANERS = {"sales": _clean_sale, "wastage": _clean_waste, "reviews": _clean_review}


def _warnings(kind: str, rows: list[dict], columns: dict[str, int]) -> list[str]:
    warnings = []
    tomorrow = (date.today() + timedelta(days=1)).isoformat()
    future = sum(1 for r in rows if r["date"] > tomorrow)
    if future:
        warnings.append(f"{future:,} rows have a date in the future. Day and month may be swapped: check the date order.")
    if kind == "sales":
        if "bill_no" not in columns:
            warnings.append("No bill number column, so orders cannot be counted from this file.")
            if "time" not in columns and all(r["time"] is None for r in rows):
                warnings.append("Without a bill number or time, identical lines for the same day in a different file "
                                "are treated as the same sale. Import complete days only.")
        unpriced = sum(1 for r in rows if r["amount"] is None)
        if unpriced:
            warnings.append(f"{unpriced:,} rows have no amount. Quantities are counted, but their revenue is not.")
    return warnings


# ------------------------------------------------------------------ saving rows

_KEY_FIELDS = {
    "sales": ("date", "time", "bill_no", "item", "quantity", "amount"),
    "wastage": ("date", "item", "quantity", "reason"),
    "reviews": ("date", "source", "rating", "review_text"),
}


def add_row_keys(rows: list[dict], kind: str, ids: dict[str, int]) -> None:
    """Give each row an identity: its content plus its position among identical rows in the file.

    Two identical lines on one bill become copies 1 and 2, so both are kept. The same lines
    uploaded again produce the same two keys, so nothing is added.
    """
    seen: Counter = Counter()
    for row in rows:
        content = (ids[row["outlet"]],) + tuple(
            v.lower() if isinstance(v := row.get(f), str) else v for f in _KEY_FIELDS[kind])
        seen[content] += 1
        row["row_key"] = hashlib.sha256(repr((content, seen[content])).encode()).hexdigest()


def file_key(kind: str, sheet: str, content: bytes) -> str:
    return f"{kind}|{sheet}|{hashlib.sha256(content).hexdigest()}"


def check_existing(db_path, prepared: Prepared, layout: str) -> tuple[int, list[str]]:
    """(rows already stored, warnings about days that were also imported from another kind of file)."""
    kind = prepared.kind
    with db.connect(db_path) as conn:
        add_row_keys(prepared.rows, kind, db.outlet_ids(conn))
        conn.execute("CREATE TEMP TABLE incoming (row_key TEXT PRIMARY KEY, date TEXT, outlet TEXT)")
        conn.executemany("INSERT INTO incoming VALUES (:row_key, :date, :outlet)", prepared.rows)
        stored = conn.execute(f"SELECT COUNT(*) FROM incoming JOIN {kind} USING (row_key)").fetchone()[0]
        overlap = conn.execute(
            f"""SELECT COUNT(DISTINCT n.date || n.outlet) FROM incoming n
                JOIN {kind} s ON s.date = n.date AND s.outlet = n.outlet
                JOIN imports i ON i.import_id = s.import_id
                WHERE i.layout_key <> ? AND n.row_key NOT IN (SELECT row_key FROM {kind} WHERE row_key IS NOT NULL)""",
            (layout,)).fetchone()[0]
    if overlap and kind != "reviews":
        return stored, [f"{overlap} outlet-day(s) in this file already have {kind} from a file with a different layout. "
                        "If both files record the same entries, they would be counted twice."]
    return stored, []


def find_import(db_path, key: str) -> sqlite3.Row | None:
    with db.connect(db_path) as conn:
        return conn.execute("SELECT * FROM imports WHERE file_key = ?", (key,)).fetchone()


def commit(db_path, prepared: Prepared, file_name: str, key: str, layout: str) -> ImportResult:
    """Save the rows in one transaction: either the whole file is imported or nothing is."""
    kind, skipped = prepared.kind, len(prepared.skipped)
    with db.connect(db_path) as conn:
        if conn.execute("SELECT 1 FROM imports WHERE file_key = ?", (key,)).fetchone():
            return ImportResult(0, len(prepared.rows), skipped, already_imported=True)
        ids = db.outlet_ids(conn)
        add_row_keys(prepared.rows, kind, ids)
        import_id = conn.execute(
            "INSERT INTO imports (imported_at, kind, file_name, file_key, layout_key, rows_read, rows_added,"
            " rows_duplicate, rows_skipped, skip_reasons) VALUES (?,?,?,?,?,?,0,0,?,?)",
            (db.now_text(), kind, file_name, key, layout, prepared.rows_read, skipped,
             json.dumps(prepared.skip_reasons))).lastrowid
        names: dict[str, str] = {}
        records = []
        for row in prepared.rows:
            record = {**row, "import_id": import_id}
            if kind != "reviews":
                item = row["item"]
                if item.lower() not in names:
                    names[item.lower()] = db.ensure_item(conn, item, row.get("category"))
                record["item"] = names[item.lower()]
                record["weekday"], record["is_weekend"] = db.weekday_fields(row["date"])
            if kind == "sales":
                record["hour"] = int(row["time"][:2]) if row["time"] else None
                record["order_id"] = (f"{ids[row['outlet']]}|{row['date']}|{row['bill_no']}" if row["bill_no"] else None)
            records.append(record)
        if kind == "wastage":
            _fill_costs(conn, records)
        before = conn.total_changes
        conn.executemany(_INSERTS[kind], records)
        added = conn.total_changes - before
        conn.execute("UPDATE imports SET rows_added = ?, rows_duplicate = ? WHERE import_id = ?",
                     (added, len(records) - added, import_id))
    return ImportResult(added, len(records) - added, skipped)


def _fill_costs(conn: sqlite3.Connection, records: list[dict]) -> None:
    """Use the cost in the file, else the item list. A cost seen in a file fills an empty item cost."""
    for r in records:
        if r["unit_cost"] is not None:
            conn.execute("UPDATE items SET unit_cost = ? WHERE item = ? AND unit_cost IS NULL", (r["unit_cost"], r["item"]))
    costs = {r["item"]: r["unit_cost"] for r in conn.execute("SELECT item, unit_cost FROM items")}
    for r in records:
        if r["unit_cost"] is None:
            r["unit_cost"] = costs.get(r["item"])
        r["waste_value"] = None if r["unit_cost"] is None else round(r["unit_cost"] * r["quantity"], 2)


def _insert_sql(table: str, columns: str) -> str:
    names = columns.split()
    return (f"INSERT INTO {table} ({', '.join(names)}) VALUES ({', '.join(':' + n for n in names)})"
            " ON CONFLICT(row_key) DO NOTHING")


_INSERTS = {
    "sales": _insert_sql("sales", "date time hour weekday is_weekend outlet bill_no order_id item category quantity"
                                  " amount payment_mode channel import_id row_key"),
    "wastage": _insert_sql("wastage", "date weekday outlet item quantity reason unit_cost waste_value logged_by"
                                      " import_id row_key"),
    "reviews": _insert_sql("reviews", "date outlet source rating review_text import_id row_key"),
}


def commit_items(db_path, prepared: Prepared) -> int:
    """Create or update items. Empty cells keep what is stored. Waste logged without a cost is valued now."""
    with db.connect(db_path) as conn:
        for row in prepared.rows:
            name = db.ensure_item(conn, row["item"], row["category"])
            conn.execute("UPDATE items SET category = COALESCE(?, category), unit_cost = COALESCE(?, unit_cost),"
                         " is_perishable = COALESCE(?, is_perishable) WHERE item = ?",
                         (row["category"], row["unit_cost"], row["is_perishable"], name))
            if row["unit_cost"] is not None:
                conn.execute("UPDATE wastage SET unit_cost = ?1, waste_value = ROUND(quantity * ?1, 2)"
                             " WHERE item = ?2 AND unit_cost IS NULL", (row["unit_cost"], name))
    return len(prepared.rows)


def undo_import(db_path, import_id: int) -> int:
    """Remove the rows one import added. Returns how many were removed."""
    with db.connect(db_path) as conn:
        row = conn.execute("SELECT kind FROM imports WHERE import_id = ?", (import_id,)).fetchone()
        if row is None:
            return 0
        if row["kind"] == "reviews":
            conn.execute("DELETE FROM review_themes WHERE review_id IN"
                         " (SELECT review_id FROM reviews WHERE import_id = ?)", (import_id,))
        removed = conn.execute(f"DELETE FROM {row['kind']} WHERE import_id = ?", (import_id,)).rowcount
        conn.execute("DELETE FROM imports WHERE import_id = ?", (import_id,))
    return removed
