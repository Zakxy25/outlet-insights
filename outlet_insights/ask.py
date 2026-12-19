"""Answer plain-English questions: question -> SQL -> checked result -> short answer."""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from datetime import date, timedelta

import pandas as pd

from . import db
from .llm import LLMError, LLMUnavailable
from .parsing import rupees
from .sql_safety import QueryFailed, UnsafeSQL, run_select

SCHEMA_TEXT = """sales: one row per bill line
  date TEXT 'YYYY-MM-DD', time TEXT 'HH:MM', hour INTEGER 0-23, weekday TEXT 'Monday'..'Sunday',
  is_weekend INTEGER 1 on Saturday/Sunday else 0, outlet TEXT, order_id TEXT (unique per bill), bill_no TEXT,
  item TEXT, category TEXT, quantity REAL (units sold), amount REAL (line revenue in rupees),
  payment_mode TEXT, channel TEXT
wastage: one row per wasted item entry
  date TEXT, weekday TEXT, outlet TEXT, item TEXT, quantity REAL (units wasted), reason TEXT,
  unit_cost REAL, waste_value REAL (rupees lost), logged_by TEXT
reviews: one row per customer review
  review_id INTEGER, date TEXT, outlet TEXT, source TEXT, rating REAL 1-5, review_text TEXT
review_themes: one row per theme found in a review
  review_id INTEGER, date TEXT, outlet TEXT, theme TEXT, sentiment TEXT 'positive'/'neutral'/'negative'
items: item TEXT, category TEXT, unit_cost REAL, is_perishable INTEGER"""

SQL_SCHEMA = {"type": "object", "properties": {"sql": {"type": "string"}}, "required": ["sql"]}
ANSWER_SCHEMA = {"type": "object", "properties": {"answer": {"type": "string"}}, "required": ["answer"]}


@dataclass
class Answer:
    question: str
    text: str = ""
    sql: str = ""
    table: pd.DataFrame | None = None
    truncated: bool = False
    error: str | None = None
    retried: bool = False
    response_ms: int = 0
    log_id: int | None = None
    note: str | None = None  # a doubt about the query that the owner should know about
    caveat: str | None = None  # something true about the data, such as an incomplete month

    @property
    def success(self) -> bool:
        return self.error is None


def example_questions(outlets: list[str]) -> list[str]:
    place = f" at {outlets[1]}" if len(outlets) > 1 else ""
    return [
        "Which items sold less on weekdays this month than last month?",
        f"What is the best-selling item between 4 and 7 pm{place}?",
        "Show daily revenue for the last 30 days",
        "Compare revenue and number of orders by outlet for the last 7 days",
        "Which 5 items cost us the most in waste this month?",
        "What is the average bill value by channel this month?",
        "Which hour of the day is busiest at each outlet?",
        "What do customers complain about most?",
    ]


@dataclass(frozen=True)
class Periods:
    """Date ranges around the latest day, because small models are unreliable at date arithmetic."""
    as_of: date

    @property
    def month_start(self) -> date:
        return self.as_of.replace(day=1)

    @property
    def last_month_end(self) -> date:
        return self.month_start - timedelta(days=1)

    @property
    def last_month_start(self) -> date:
        return self.last_month_end.replace(day=1)

    @property
    def last_month_same_day(self) -> date:
        return self.last_month_start.replace(day=min(self.as_of.day, self.last_month_end.day))

    @property
    def week_start(self) -> date:
        return self.as_of - timedelta(days=self.as_of.weekday())


def date_facts(as_of: date) -> str:
    p, day = Periods(as_of), timedelta(days=1)
    return "\n".join([
        f"- today / latest day: {as_of} ({as_of:%A}); yesterday: {as_of - day}",
        f"- this month (so far): {p.month_start} to {as_of}",
        f"- last month (full): {p.last_month_start} to {p.last_month_end}",
        f"- last month, same days as this month so far: {p.last_month_start} to {p.last_month_same_day}",
        f"- this week (so far, from Monday): {p.week_start} to {as_of}",
        f"- last week (full): {p.week_start - 7 * day} to {p.week_start - day}",
        f"- last week, same days as this week so far: {p.week_start - 7 * day} to {as_of - 7 * day}",
        f"- last 7 days: {as_of - 6 * day} to {as_of}; the 7 days before: {as_of - 13 * day} to {as_of - 7 * day}",
        f"- last 30 days: {as_of - 29 * day} to {as_of}",
    ])


_PERIOD_WORDS = re.compile(
    r"\b(today|yesterday|days?|weeks?|months?|years?|since|between|from|until|till|before|after|recent\w*|latest|last|past|this|"
    r"jan\w*|feb\w*|mar(?:ch)?|apr\w*|may|june?|july?|aug\w*|sep\w*|oct\w*|nov\w*|dec\w*|diwali|holi|eid|christmas|navratri|festival\w*|\d{4}|\d+[/-]\d+|\d+(?:st|nd|rd|th))\b", re.I)


def doubt_about(question: str, sql: str, as_of: date, event_names: tuple[str, ...] = (),
                double_names: tuple[str, ...] = ()) -> str | None:
    """Spot queries that run without an error but answer a different question.

    These are the silent mistakes seen when measuring small models with scripts/evaluate_questions.py.
    """
    q, p = question.lower(), Periods(as_of)
    if "this month" in q and "last month" in q and p.last_month_same_day != p.last_month_end and str(p.last_month_end) in sql:
        return ("It compares this month so far with all of last month. For a fair comparison, last month must be "
                f"{p.last_month_start} to {p.last_month_same_day}.")
    if "this week" in q and "last week" in q and as_of.weekday() != 6 and str(p.week_start - timedelta(days=1)) in sql:
        return ("It compares this week so far with all of last week. For a fair comparison, last week must be "
                f"{p.week_start - timedelta(days=7)} to {as_of - timedelta(days=7)}.")
    for name in double_names:
        if name.lower() in q and "categor" not in q and re.search(rf"category\s*(=|in\s*\(|like)\s*'{re.escape(name)}", sql, re.I):
            return f"'{name}' is both an item and a category. The question means the item: filter on item = '{name}'."
    if re.search(r"'\d{4}-\d{2}-\d{2}'", sql) and not _PERIOD_WORDS.search(q) and not any(n.lower() in q for n in event_names):
        return "It looks at a limited period although the question does not mention one. Remove the date filter to use all data."
    if re.search(r"\b(orders?|bills?)\b", q) and re.search(r"\bfrom\s+sales\b", sql, re.I) and "order_id" not in sql.lower():
        return "It counts bill lines instead of orders. One order has several lines: use COUNT(DISTINCT order_id)."
    return None


def incomplete_period(question: str, sql: str, as_of: date) -> str | None:
    """Mention missing days when the latest month is named in the question, or the query reaches past the data."""
    month_is_complete = (as_of + timedelta(days=1)).day == 1
    named = re.search(rf"\b({as_of:%B}|{as_of:%b})\b", question, re.I) and f"{as_of:%Y-%m}" in sql
    if (named and not month_is_complete) or any(day > as_of.isoformat() for day in re.findall(r"'(\d{4}-\d{2}-\d{2})'", sql)):
        return f"The data ends on {as_of:%d %b %Y}, so the last period is incomplete. Compare averages per day, not totals."
    return None


def worked_examples(outlets: list[str], as_of: date, event: tuple[str, str, str] | None = None) -> str:
    """Patterns small models get wrong without an example."""
    p, first = Periods(as_of), outlets[0].replace("'", "''")
    this = f"date BETWEEN '{p.month_start}' AND '{as_of}'"
    last = f"date BETWEEN '{p.last_month_start}' AND '{p.last_month_same_day}'"
    pairs = [
        ("Which categories earned less this month than last month?",
         f"SELECT category, ROUND(SUM(CASE WHEN {this} THEN amount ELSE 0 END), 2) AS this_month, "
         f"ROUND(SUM(CASE WHEN {last} THEN amount ELSE 0 END), 2) AS last_month "
         "FROM sales GROUP BY category HAVING this_month < last_month ORDER BY this_month - last_month"),
        ("Top item by revenue at each outlet",
         "WITH t AS (SELECT outlet, item, ROUND(SUM(amount), 2) AS revenue, ROW_NUMBER() OVER (PARTITION BY outlet ORDER BY SUM(amount) DESC) AS r "
         "FROM sales GROUP BY outlet, item) SELECT outlet, item, revenue FROM t WHERE r = 1"),
        (f"What percentage of orders at {outlets[0]} are takeaway?",
         "SELECT ROUND(100.0 * COUNT(DISTINCT CASE WHEN channel = 'Takeaway' THEN order_id END) / COUNT(DISTINCT order_id), 2) AS percent_of_orders "
         f"FROM sales WHERE outlet = '{first}'"),
        ("Average units sold per day by category",
         "SELECT category, ROUND(SUM(quantity) / COUNT(DISTINCT date), 2) AS units_per_day FROM sales GROUP BY category ORDER BY units_per_day DESC"),
        ("What do customers praise most?",
         "SELECT theme, COUNT(*) AS mentions FROM review_themes WHERE sentiment = 'positive' GROUP BY theme ORDER BY mentions DESC"),
    ]
    if event:
        name, start, end = event
        during = f"date BETWEEN '{start}' AND '{end}'"
        before = f"date BETWEEN '{_shift(start, 7)}' AND '{_shift(start, 1)}'"
        pairs.append((f"How did revenue change during {name} compared to the week before?",
                      f"WITH t AS (SELECT SUM(CASE WHEN {during} THEN amount END) / COUNT(DISTINCT CASE WHEN {during} THEN date END) AS a, "
                      f"SUM(CASE WHEN {before} THEN amount END) / COUNT(DISTINCT CASE WHEN {before} THEN date END) AS b FROM sales) "
                      "SELECT ROUND(a, 2) AS revenue_per_day_during, ROUND(b, 2) AS revenue_per_day_before, "
                      "ROUND(100.0 * (a - b) / b, 1) AS percent_change FROM t"))
    return "\n".join(f"Q: {q}\nSQL: {sql}" for q, sql in pairs)


def _shift(iso_date: str, days: int) -> str:
    return (date.fromisoformat(iso_date) - timedelta(days=days)).isoformat()


def names_used_twice(path) -> tuple[str, ...]:
    """Names that are both an item and a category, such as 'Cold Coffee'."""
    return tuple(db.query(path, "SELECT item FROM items WHERE LOWER(item) IN (SELECT LOWER(category) FROM sales)")["item"])


def build_system_prompt(path) -> tuple[str, date]:
    """Schema plus the real values in the data, so that names in the SQL match exactly.

    Also returns the latest day in the data, which is what 'today' means in a question.
    """
    with db.connect(path) as conn:
        def values(sql: str) -> list[str]:
            return [str(r[0]) for r in conn.execute(sql) if r[0] not in (None, "")]

        first, last = conn.execute("SELECT MIN(date), MAX(date) FROM sales").fetchone()
        if last is None:  # no sales yet, but wastage or reviews may exist
            first, last = conn.execute("SELECT MIN(date), MAX(date) FROM (SELECT date FROM wastage"
                                       " UNION ALL SELECT date FROM reviews)").fetchone()
        names = values("SELECT outlet FROM outlets ORDER BY outlet_id")
        items = values("SELECT i.item FROM items i LEFT JOIN (SELECT item, SUM(quantity) q FROM sales GROUP BY item) s"
                       " ON s.item = i.item ORDER BY s.q DESC LIMIT 150")
        categories = values("SELECT DISTINCT category FROM sales ORDER BY 1 LIMIT 40")
        channels = values("SELECT DISTINCT channel FROM sales ORDER BY 1 LIMIT 20")
        payments = values("SELECT DISTINCT payment_mode FROM sales ORDER BY 1 LIMIT 20")
        reasons = values("SELECT DISTINCT reason FROM wastage ORDER BY 1")
        marked = [tuple(r) for r in conn.execute(
            "SELECT name, MIN(date) a, MAX(date) b FROM events GROUP BY name, strftime('%Y', date) ORDER BY a DESC LIMIT 12")]
        themes = values("SELECT DISTINCT theme FROM review_themes ORDER BY 1")
    as_of = date.fromisoformat(last) if last else date.today()
    outlets = "; ".join(f"Outlet {i} = '{n}'" for i, n in enumerate(names, start=1))
    events = "; ".join(f"'{n}' = {a} to {b} (the week before it: {_shift(a, 7)} to {_shift(a, 1)})" for n, a, b in marked)
    doubles = "".join(f"\n'{n}' is both an item and a category: use item = '{n}' unless the question says category." for n in names_used_twice(path))
    past_event = next((e for e in marked if e[2] <= as_of.isoformat()), None)
    prompt = f"""You write one SQLite SELECT query that answers a cafe owner's question. Reply as JSON: {{"sql": "..."}}.

TABLES
{SCHEMA_TEXT}

VALUES IN THE DATA (copy spelling exactly)
outlets: {outlets}
items: {'; '.join(items)}
categories: {'; '.join(categories)}
channels: {'; '.join(channels)}
payment modes: {'; '.join(payments)}{doubles}
waste reasons: {'; '.join(reasons)}
review themes: {'; '.join(themes)}
data covers: {first} to {last}

DATE RANGES (use these literal dates, never date('now'))
{date_facts(as_of)}
- festivals and events: {events or 'none recorded'}

RULES
1. Only SELECT or WITH. Only the tables above. One statement, written on one line with single spaces.
2. Revenue = SUM(amount). Units sold = SUM(quantity). Number of orders = COUNT(DISTINCT order_id), never COUNT(*).
   Average bill value = SUM(amount) / COUNT(DISTINCT order_id). Average per day = SUM(...) / COUNT(DISTINCT date).
3. "Best-selling", "popular" and "sold less/more" mean units, unless the question mentions revenue or rupees.
4. Filter only on what the question mentions. If it names no period, do not filter by date. If it names no outlet, cover all outlets.
5. Comparing this month with last month: use "last month, same days as this month so far". The same applies to weeks.
6. "Between 4 and 7 pm" means hour >= 16 AND hour < 19. Weekdays means is_weekend = 0.
7. "Each outlet", "by outlet" or "per outlet": GROUP BY outlet.
8. Never join sales to wastage or reviews directly: aggregate each one in its own WITH clause first.
9. Give columns clear names (revenue, units_sold, this_month, last_month). ROUND rupees and averages to 2 decimals.
   Always include the measure you sort by. ORDER BY date for daily results; otherwise put the most relevant row first.
10. A column name created in a SELECT cannot be used in the same SELECT. Use a WITH clause first.
    When two periods have different lengths, compare averages per day.
11. "Which items" asks for a list: show up to 10 rows, not 1. Name every SUM(amount) column so that it contains "revenue".
12. Complaints are review_themes with sentiment = 'negative', counted by theme.

EXAMPLES
{worked_examples(names, as_of, past_event)}"""
    return prompt, as_of


def _numbers(text: str) -> list[float]:
    text = re.sub(r"\d{4}-\d{2}-\d{2}|\b\d{1,2}:\d{2}\b", " ", text)
    return [float(n.replace(",", "")) for n in re.findall(r"\d[\d,]*(?:\.\d+)?", text)]


def numbers_are_supported(answer: str, table: pd.DataFrame, question: str) -> bool:
    """True when every number in the answer is in the result or the question.

    A fluent sentence with an invented figure is worse than a plain one, so answers that
    fail this check are replaced by a sentence built directly from the table.
    """
    allowed = _numbers(question) + [float(len(table))]
    for position, column in enumerate(table.columns):
        allowed += _numbers(str(column))
        for value in table.iloc[:1000, position]:
            if isinstance(value, str):
                allowed += _numbers(value) + [float(p) for p in re.findall(r"\d+", value)]
            elif pd.notna(value):
                allowed.append(abs(float(value)))
    return all(any(abs(n - a) <= max(0.51 if float(n).is_integer() else 0.06, 0.0) for a in allowed)
               for n in _numbers(answer))


_MONEY = re.compile(r"revenue|amount|value|cost|rupee|spend", re.I)


def is_money(column: object) -> bool:
    return bool(_MONEY.search(str(column)))


def format_value(value, column: str = "") -> str:
    if value is None or (not isinstance(value, str) and pd.isna(value)):
        return "not available"
    if isinstance(value, str):
        return value
    if column == "hour":
        return f"{(int(value) - 1) % 12 + 1} {'am' if value < 12 else 'pm'}"
    whole = float(value).is_integer()
    if is_money(column):
        return rupees(float(value), 0 if whole else 2)
    return f"{value:,.0f}" if whole else f"{value:,.2f}"


def plain_answer(table: pd.DataFrame) -> str:
    """A factual sentence built from the result, used when the model's own wording is not safe."""
    if table.empty:
        return "No matching records were found for this question."
    plan = chart_plan(table)
    if plan and plan["type"] == "line" and not plan["color"]:
        day, measure = plan["x"], plan["y"]
        values = table.dropna(subset=[measure])
        low, high = values.loc[values[measure].idxmin()], values.loc[values[measure].idxmax()]
        return (f"Over {len(values):,} dates, {_words(measure)} ranged from {format_value(low[measure], measure)} on {low[day]} "
                f"to {format_value(high[measure], measure)} on {high[day]}.")
    if plan and plan["color"] and isinstance(plan["y"], str):
        # One series per outlet (or similar): name the peak of each.
        label, measure, group = plan["x"], plan["y"], plan["color"]
        peaks = table.dropna(subset=[measure]).sort_values(measure, ascending=False).drop_duplicates(group)
        parts = [f"{r[group]}: {format_value(r[label], label)} ({format_value(r[measure], measure)})"
                 for _, r in peaks.iterrows()]
        return f"Highest {_words(measure)} for each {_words(group)}: {'; '.join(parts)}."
    first = ", ".join(f"{_words(c)}: {format_value(table.iloc[0][c], str(c))}" for c in table.columns[:5])
    if len(table) == 1:
        return f"The result is {first}."
    return f"Found {len(table):,} rows. The first is {first}."


def _words(column: object) -> str:
    return str(column).replace("_", " ")


def _write_answer(client, question: str, table: pd.DataFrame) -> str:
    if table.empty or table.isna().all(axis=None):
        return "No matching records were found for this question."
    plan = chart_plan(table)
    if len(table) > 20 or (plan and plan["type"] == "line"):
        return plain_answer(table)  # the model would only see part of the rows, or guess at a trend
    shown = pd.DataFrame({c: [format_value(v, str(c)) for v in table[c]] for c in table.columns})
    prompt = (
        f"Question: {question}\n\nQuery result, {len(table)} rows:\n{shown.to_csv(index=False, sep='|')}\n"
        "Answer the question in 1 or 2 short sentences for a cafe owner. Use only names and numbers shown in the result, "
        "copied exactly. If there are many rows, mention only the first 3. Do not calculate totals, differences or percentages. "
        'Reply as JSON: {"answer": "..."}')
    try:
        text = str(client.chat_json([{"role": "user", "content": prompt}], ANSWER_SCHEMA, 200).get("answer", "")).strip()
    except LLMError:
        return plain_answer(table)
    wrong_unit = "₹" in text and not any(is_money(c) for c in table.columns)
    return text if text and not wrong_unit and numbers_are_supported(text, pd.concat([table, shown], axis=1), question) else plain_answer(table)


def _label_money(table: pd.DataFrame, sql: str) -> pd.DataFrame:
    """Call a rupee column 'total_sales' by its clear name 'total_revenue', so that it is shown with a ₹ sign."""
    if "waste_value" in sql.lower() and "amount" not in sql.lower():
        return table.rename(columns={c: re.sub("revenue", "value", c, flags=re.I) for c in table.columns})
    if "amount" not in sql.lower() or "quantity" in sql.lower():
        return table
    return table.rename(columns={c: re.sub("sales", "revenue", c, flags=re.I) for c in table.columns
                                 if pd.api.types.is_numeric_dtype(table[c]) and not re.search("percent|share|pct", c, re.I)})


def ask(path, question: str, client) -> Answer:
    """Answer one question and log it. Never raises for model or SQL problems."""
    answer = Answer(question=" ".join(question.split())[:500])
    started = time.perf_counter()
    try:
        prompt, as_of = build_system_prompt(path)
        event_names = tuple(db.query(path, "SELECT DISTINCT name FROM events")["name"])
        double_names = names_used_twice(path)
        messages = [{"role": "system", "content": prompt},
                    {"role": "user", "content": answer.question}]
        for attempt in (1, 2):
            problem = None
            try:
                answer.sql = str(client.chat_json(messages, SQL_SCHEMA).get("sql", "")).strip()
                answer.table, answer.truncated = run_select(path, answer.sql)
                answer.table = _label_money(answer.table, answer.sql)
                answer.caveat = incomplete_period(answer.question, answer.sql, as_of)
                answer.note = doubt_about(answer.question, answer.sql, as_of, event_names, double_names)
                if answer.note is None or attempt == 2:
                    break
                problem = answer.note
            except LLMUnavailable:
                raise
            except (QueryFailed, UnsafeSQL, LLMError) as exc:
                problem = str(exc)
                if attempt == 2:
                    raise
            answer.retried = True
            messages += [{"role": "assistant", "content": answer.sql or "(no SQL)"},
                         {"role": "user", "content": f"That failed: {problem}\nReturn a corrected single SELECT query as JSON."}]
        answer.text = _write_answer(client, answer.question, answer.table)
    except UnsafeSQL as exc:
        answer.error = f"The question could not be answered safely. {exc}"
    except QueryFailed as exc:
        answer.error = f"The generated SQL did not work, even after one retry. Try rewording the question. ({exc})"
    except LLMError as exc:
        answer.error = str(exc)
    answer.response_ms = int((time.perf_counter() - started) * 1000)
    answer.log_id = _log(path, answer, getattr(client, "model", ""))
    return answer


def _log(path, answer: Answer, model: str) -> int:
    with db.connect(path) as conn:
        return conn.execute(
            "INSERT INTO usage_log (asked_at, question, sql, answer, success, error, retried, row_count, response_ms, model)"
            " VALUES (?,?,?,?,?,?,?,?,?,?)",
            (db.now_text(), answer.question, answer.sql, answer.text, int(answer.success), answer.error,
             int(answer.retried), None if answer.table is None else len(answer.table), answer.response_ms, model),
        ).lastrowid


def save_feedback(path, log_id: int, thumbs_up: bool | None) -> None:
    with db.connect(path) as conn:
        conn.execute("UPDATE usage_log SET feedback = ? WHERE log_id = ?",
                     (None if thumbs_up is None else int(thumbs_up), log_id))


def chart_plan(table: pd.DataFrame | None) -> dict | None:
    """Choose a chart: line for dates, bars for categories, none when a chart would not help."""
    if table is None or len(table) < 2:
        return None
    numeric = [c for c in table.columns if pd.api.types.is_numeric_dtype(table[c])]
    others = [c for c in table.columns if c not in numeric]
    dates = [c for c in others if table[c].astype(str).str.fullmatch(r"\d{4}-\d{2}(-\d{2})?").all()]
    measures = [c for c in numeric if c != "hour"]
    if dates and measures:
        labels = [c for c in others if c not in dates]
        split = labels[0] if len(labels) == 1 and table[labels[0]].nunique() <= 6 else None
        if table.duplicated([dates[0]] + ([split] if split else [])).any():
            return None
        return {"type": "line", "x": dates[0], "y": measures[0], "color": split}
    if "hour" in numeric and measures:
        labels = [c for c in others if table[c].nunique() <= 4]
        split = labels[0] if labels else None
        if len(table) >= 4 and not table.duplicated(["hour"] + ([split] if split else [])).any():
            return {"type": "bar", "x": "hour", "y": measures[0], "color": split}
        return None
    if others and measures:
        label = max(others, key=lambda c: table[c].nunique())
        split = next((c for c in others if c != label and 1 < table[c].nunique() <= 4), None)
        if table.duplicated([label] + ([split] if split else [])).any():
            return None
        pair = {"this_month", "last_month", "this_week", "last_week", "this_period", "last_period"} & set(measures)
        if len(pair) == 2 and not split:
            return {"type": "bar", "x": label, "y": sorted(pair), "color": None}
        return {"type": "bar", "x": label, "y": measures[0], "color": split}
    return None
