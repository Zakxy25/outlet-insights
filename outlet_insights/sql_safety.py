"""Run model-written SQL without trusting it.

Independent layers, so one mistake is not enough to cause harm:
1. the text must be a single SELECT (or WITH ... SELECT) statement;
2. the connection is opened read-only;
3. SQLite's own authorizer refuses everything except reading the listed tables;
4. results are capped and slow queries are stopped.
"""

from __future__ import annotations

import re
import sqlite3
import time
from pathlib import Path

import pandas as pd

ALLOWED_TABLES = {"sales", "wastage", "reviews", "review_themes", "items"}
MAX_ROWS = 1000
TIMEOUT_SECONDS = 10

# Anything not listed is refused, e.g. load_extension, or randomblob(999999999) which eats memory.
ALLOWED_FUNCTIONS = {
    "abs", "avg", "coalesce", "count", "cume_dist", "date", "datetime", "dense_rank", "first_value", "format",
    "glob", "group_concat", "ifnull", "iif", "instr", "julianday", "lag", "last_value", "lead", "length", "like",
    "lower", "ltrim", "max", "min", "nth_value", "ntile", "nullif", "percent_rank", "printf", "rank", "replace",
    "round", "row_number", "rtrim", "sign", "strftime", "string_agg", "substr", "substring", "sum", "time", "total",
    "trim", "typeof", "unixepoch", "upper", "ceil", "ceiling", "floor", "cast",
}


class UnsafeSQL(ValueError):
    """The statement is not a plain read of the allowed tables."""


class QueryFailed(ValueError):
    """The statement is allowed but did not run, e.g. a wrong column name."""


def _without_strings_and_comments(sql: str) -> str:
    """Blank out quoted text and comments so that only real SQL syntax is inspected."""
    pattern = r"'(?:[^']|'')*'|\"(?:[^\"]|\"\")*\"|`[^`]*`|\[[^\]]*\]|--[^\n]*|/\*.*?(?:\*/|$)"
    return re.sub(pattern, lambda m: " " if m[0][:2] in ("--", "/*") else "''", sql, flags=re.S)


def check_statement(sql: str) -> str:
    """Return the statement without its trailing semicolon, or raise UnsafeSQL."""
    cleaned = sql.strip()
    skeleton = _without_strings_and_comments(cleaned).strip()
    if not skeleton:
        raise UnsafeSQL("No SQL was produced.")
    if ";" in skeleton.rstrip("; \n\t"):
        raise UnsafeSQL("Only one statement is allowed.")
    if not re.match(r"(select|with)\b", skeleton, re.I):
        raise UnsafeSQL("Only SELECT questions are allowed.")
    return cleaned.rstrip("; \n\t")


def _authorize(action, arg1, arg2, database, trigger):
    if action in (sqlite3.SQLITE_SELECT, sqlite3.SQLITE_RECURSIVE):
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_READ and (arg1 or "").lower() in ALLOWED_TABLES and database in ("main", None):
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_FUNCTION and (arg2 or "").lower() in ALLOWED_FUNCTIONS:
        return sqlite3.SQLITE_OK
    return sqlite3.SQLITE_DENY


def open_restricted(path: Path | str) -> sqlite3.Connection:
    conn = sqlite3.connect(f"{Path(path).resolve().as_uri()}?mode=ro", uri=True, timeout=5)
    conn.set_authorizer(_authorize)
    return conn


def run_select(path: Path | str, sql: str, timeout: float = TIMEOUT_SECONDS) -> tuple[pd.DataFrame, bool]:
    """Run one SELECT. Returns (rows, whether the result was cut at MAX_ROWS)."""
    statement = check_statement(sql)
    conn = open_restricted(path)
    deadline = time.monotonic() + timeout
    conn.set_progress_handler(lambda: int(time.monotonic() > deadline), 10_000)
    try:
        cursor = conn.execute(statement)
        rows = cursor.fetchmany(MAX_ROWS + 1)
        names = _unique([c[0] for c in cursor.description])
    except (sqlite3.Error, sqlite3.Warning) as exc:
        message = str(exc)
        if "not authorized" in message or "prohibited" in message:
            raise UnsafeSQL(f"The query tried to use something that is not allowed ({message}).") from exc
        if "interrupted" in message:
            raise QueryFailed("The query took too long and was stopped.") from exc
        raise QueryFailed(message) from exc
    finally:
        conn.close()
    return pd.DataFrame(rows[:MAX_ROWS], columns=names), len(rows) > MAX_ROWS


def _unique(names: list[str]) -> list[str]:
    result: list[str] = []
    for name in names:
        candidate, copy = name, 2
        while candidate in result:
            candidate, copy = f"{name} ({copy})", copy + 1
        result.append(candidate)
    return result
