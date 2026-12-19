"""Ask the local model to read a file layout that the column-name rules do not understand.

The model only proposes: which kind of file it is, which row holds the headings and which column
is which. Every proposal is then tested against the cells themselves, so a "date" column without
dates or a "quantity" column full of text is thrown away. The owner still sees the preview.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass

from . import importer
from .column_rules import FIELDS
from .llm import LLMError
from .parsing import clean_text, is_blank, parse_date, parse_number, parse_rating, parse_time

SAMPLE_ROWS, SAMPLE_COLUMNS = 14, 30
_NUMERIC = {"quantity", "amount", "unit_price", "unit_cost", "waste_value"}

_MEANINGS = """sales (one line per item sold): date, item (name of the dish, never a code), quantity (number of units sold), amount (money for the whole line, after discount), unit_price (price of ONE unit), bill_no, time, category, outlet (shop or branch), payment_mode, channel (dine-in, delivery app), status (cancelled or not)
wastage (food thrown away): date, item, quantity (units wasted), reason, outlet, unit_cost, waste_value, logged_by
reviews (customer opinions): date, outlet, source (Google, Zomato), rating (stars), review_text
items (price or cost list without dates): item, category, unit_cost (cost to make, not the selling price), is_perishable"""


@dataclass
class Layout:
    kind: str
    header_row: int  # index in the grid
    mapping: dict[str, str]
    rejected: list[str]  # proposals that the cells contradicted


def needs_help(kind: str | None, mapping: dict[str, str]) -> bool:
    """True when the rules could not place everything that an import needs."""
    if kind is None or any(f.required and n not in mapping for n, f in FIELDS[kind].items()):
        return True
    return kind == "sales" and "amount" not in mapping and "unit_price" not in mapping


def describe(grid: importer.Grid) -> str:
    """The first filled rows, with row and column numbers the model can refer to."""
    lines = []
    for number, row in enumerate(grid[:importer.HEADER_SEARCH_ROWS], start=1):
        cells = [f"[{c}] {clean_text(v)[:40]}" for c, v in enumerate(row[:SAMPLE_COLUMNS], start=1) if not is_blank(v)]
        if cells:
            lines.append(f"row {number}: " + " ".join(cells))
        if len(lines) == SAMPLE_ROWS:
            break
    rows = [r for r in grid[:importer.HEADER_SEARCH_ROWS] if sum(not is_blank(c) for c in r) > 1][:7]
    width = min(max((len(r) for r in rows), default=0), SAMPLE_COLUMNS)
    columns = [f"column {c + 1}: " + " | ".join(clean_text(r[c])[:30] if c < len(r) and not is_blank(r[c]) else "(empty)" for r in rows)
               for c in range(width)]
    return "\n".join(lines) + "\n\nThe same cells, column by column:\n" + "\n".join(columns)


def _schema(kinds: list[str]) -> dict:
    fields = sorted({name for kind in kinds for name in FIELDS[kind]})
    return {"type": "object", "required": ["kind", "header_row", "columns"], "properties": {
        "kind": {"type": "string", "enum": kinds},
        "header_row": {"type": "integer"},
        "columns": {"type": "array", "items": {"type": "object", "required": ["column", "field"], "properties": {
            "column": {"type": "integer"}, "field": {"type": "string", "enum": [*fields, "ignore"]}}}},
    }}


def fits(field: str, cells: list[object]) -> bool:
    """Do the cells under a heading look like this field? Optional fields may be empty."""
    filled = [c for c in cells if not is_blank(c)]
    if not filled:
        return field not in {"date", "item", "quantity", "rating", "unit_cost"}
    if field == "date":
        good = sum(1 for c in filled if not isinstance(c, (int, float)) and parse_date(c))
    elif field == "time":
        good = sum(1 for c in filled if parse_time(c) or (parse_date(c) or (None, None))[1])
    elif field in _NUMERIC:
        good = sum(1 for c in filled if parse_number(c) is not None)
    elif field == "rating":
        good = sum(1 for c in filled if parse_rating(c) is not None)
    elif field in {"item", "review_text", "reason", "category", "outlet"}:  # words, not codes
        good = sum(1 for c in filled if isinstance(c, str) and parse_number(c) is None and not parse_date(c))
    else:
        return True
    return good / len(filled) >= 0.7


def _untangle_prices(mapping: dict[str, str], cells: dict[str, list[object]]) -> None:
    """Quantity x price must give the line amount. If it only works the other way round, swap the two."""
    if not {"quantity", "unit_price", "amount"} <= mapping.keys():
        return
    normal = swapped = 0
    for q, price, amount in zip(*(map(parse_number, cells[mapping[f]]) for f in ("quantity", "unit_price", "amount"))):
        if q and price and amount and q != 1:
            normal += abs(q * price - amount) <= 0.25 * abs(amount)  # leaves room for tax and discount
            swapped += abs(q * amount - price) <= 0.25 * abs(price)
    if swapped > normal:
        mapping["unit_price"], mapping["amount"] = mapping["amount"], mapping["unit_price"]


def possible_kinds(grid: importer.Grid) -> list[str]:
    """Sales, wastage and reviews always have a column of dates; a cost list never does."""
    for column in range(min(max(map(len, grid)), SAMPLE_COLUMNS)):
        cells = [r[column] for r in grid[:200] if column < len(r) and not is_blank(r[column])]
        is_date = [not isinstance(c, (int, float)) and bool(parse_date(c)) for c in cells]
        below = is_date[is_date.index(True):] if True in is_date else []  # ignore title and heading lines
        if sum(below) >= 2 and sum(below) / len(below) > 0.5:
            return [k for k in FIELDS if k != "items"]
    return ["items"]


def read_layout(grid: importer.Grid, client, kind: str | None = None) -> Layout | None:
    """The model's checked reading of the file, or None when it gave nothing usable."""
    kinds = [kind] if kind else possible_kinds(grid)
    prompt = f"""A cafe owner uploaded a spreadsheet. Work out what each column means. Headings may be short forms, in Hindi or another language, or misleading, so look at the values below them too.

Kinds of file and their fields:
{_MEANINGS}

First rows of the file, with the column number in brackets:
{describe(grid)}

Return JSON: kind ({', '.join(kinds)}), header_row (the row number that holds the column headings, not a title line), and columns: one entry for every column of the heading row, with its column number and field. Use "ignore" for columns that fit no field, such as serial numbers, item codes, tax or discount. Use each field at most once."""
    messages = [{"role": "user", "content": prompt}]
    best = None
    for _ in range(2):  # one correction, with the reasons the first answer did not hold up
        try:
            reply = client.chat_json(messages, _schema(kinds), 900)
        except LLMError:
            return best
        layout = _checked(grid, kinds, reply)
        if layout and (best is None or len(layout.mapping) > len(best.mapping)):
            best = layout
        if layout and not layout.rejected and not needs_help(layout.kind, layout.mapping):
            return layout
        wrong = [f"the values do not fit {r}" for r in layout.rejected] if layout else ["the heading row is wrong"]
        if layout:
            wrong += [f"no column was given for {n}" for n, f in FIELDS[layout.kind].items() if f.required and n not in layout.mapping]
            if layout.kind == "sales" and not {"amount", "unit_price"} & layout.mapping.keys():
                wrong.append("no column was given for amount")
        messages += [{"role": "assistant", "content": json.dumps(reply)},
                     {"role": "user", "content": f"That does not match the file: {'; '.join(wrong)}. Compare each column number with the values below it and return the corrected JSON."}]
    return best


def _checked(grid: importer.Grid, kinds: list[str], reply: dict) -> Layout | None:
    """Keep only what the cells confirm."""
    found, header_row = reply.get("kind"), reply.get("header_row")
    if found not in kinds or not isinstance(header_row, int) or not 1 <= header_row <= len(grid):
        return None
    header_row -= 1
    headers = importer.headers_of(grid, header_row)
    body = grid[header_row + 1: header_row + 200]
    cells = {h: [r[i] if i < len(r) else None for r in body] for i, h in enumerate(headers)}

    mapping: dict[str, str] = {}
    rejected: list[str] = []
    entries = reply.get("columns")
    for entry in entries if isinstance(entries, list) else []:
        field, column = (entry.get("field"), entry.get("column")) if isinstance(entry, dict) else (None, None)
        if field not in FIELDS[found] or not isinstance(column, int) or not 1 <= column <= len(headers):
            continue
        header = headers[column - 1]
        if field in mapping or header in mapping.values():
            continue
        # A selling price taken for a cost would make every waste figure wrong.
        is_price = field == "unit_cost" and re.search(r"\b(mrp|sell\w*|sale|menu price|charge\w*)\b", header, re.I)
        if fits(field, cells[header]) and not is_price:
            mapping[field] = header
        else:
            rejected.append(f"{header} as {FIELDS[found][field].label.lower()}")
    # Models often call a combined date and time column just "time".
    if "date" in FIELDS[found] and "date" not in mapping and "time" in mapping and fits("date", cells[mapping["time"]]):
        mapping["date"] = mapping.pop("time")
    # The name rules fill fields that the model left out, if the column is still free.
    for field, header in importer.suggest_mapping(grid, header_row, found).items():
        if field not in mapping and header not in mapping.values() and fits(field, cells[header]):
            mapping[field] = header
    _untangle_prices(mapping, cells)
    return Layout(found, header_row, mapping, rejected) if mapping else None
