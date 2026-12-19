"""SQLite schema, connections and small data-access helpers."""

from __future__ import annotations

import os
import re
import sqlite3
import tempfile
from collections.abc import Iterator
from contextlib import closing, contextmanager
from datetime import date, datetime
from pathlib import Path

import pandas as pd

from .config import WEEKDAYS

SCHEMA = """
CREATE TABLE IF NOT EXISTS outlets (
    outlet_id INTEGER PRIMARY KEY,
    outlet TEXT NOT NULL UNIQUE COLLATE NOCASE
);
CREATE TABLE IF NOT EXISTS items (
    item TEXT PRIMARY KEY COLLATE NOCASE,
    category TEXT,
    unit_cost REAL CHECK (unit_cost IS NULL OR unit_cost >= 0),
    is_perishable INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS imports (
    import_id INTEGER PRIMARY KEY,
    imported_at TEXT NOT NULL,
    kind TEXT NOT NULL,
    file_name TEXT NOT NULL,
    file_key TEXT NOT NULL UNIQUE,
    layout_key TEXT,
    rows_read INTEGER NOT NULL,
    rows_added INTEGER NOT NULL,
    rows_duplicate INTEGER NOT NULL,
    rows_skipped INTEGER NOT NULL,
    skip_reasons TEXT
);
CREATE TABLE IF NOT EXISTS sales (
    sale_id INTEGER PRIMARY KEY,
    date TEXT NOT NULL,
    time TEXT,
    hour INTEGER,
    weekday TEXT NOT NULL,
    is_weekend INTEGER NOT NULL,
    outlet TEXT NOT NULL,
    bill_no TEXT,
    order_id TEXT,
    item TEXT NOT NULL COLLATE NOCASE,
    category TEXT,
    quantity REAL NOT NULL,
    amount REAL,
    payment_mode TEXT,
    channel TEXT,
    import_id INTEGER,
    row_key TEXT NOT NULL UNIQUE
);
CREATE INDEX IF NOT EXISTS idx_sales_date ON sales(date, outlet);
CREATE INDEX IF NOT EXISTS idx_sales_item ON sales(item, outlet, date);
CREATE TABLE IF NOT EXISTS wastage (
    wastage_id INTEGER PRIMARY KEY,
    date TEXT NOT NULL,
    weekday TEXT NOT NULL,
    outlet TEXT NOT NULL,
    item TEXT NOT NULL COLLATE NOCASE,
    quantity REAL NOT NULL CHECK (quantity > 0),
    reason TEXT NOT NULL,
    unit_cost REAL,
    waste_value REAL,
    logged_by TEXT,
    import_id INTEGER,
    row_key TEXT UNIQUE
);
CREATE INDEX IF NOT EXISTS idx_wastage_date ON wastage(date, outlet);
CREATE TABLE IF NOT EXISTS reviews (
    review_id INTEGER PRIMARY KEY,
    date TEXT NOT NULL,
    outlet TEXT NOT NULL,
    source TEXT NOT NULL,
    rating REAL CHECK (rating IS NULL OR rating BETWEEN 0 AND 5),
    review_text TEXT NOT NULL DEFAULT '',
    analysis_method TEXT,
    analyzed_at TEXT,
    import_id INTEGER,
    row_key TEXT UNIQUE
);
CREATE INDEX IF NOT EXISTS idx_reviews_date ON reviews(date, outlet);
CREATE TABLE IF NOT EXISTS review_themes (
    review_id INTEGER NOT NULL,
    date TEXT NOT NULL,
    outlet TEXT NOT NULL,
    theme TEXT NOT NULL,
    sentiment TEXT NOT NULL,
    PRIMARY KEY (review_id, theme)
);
CREATE TABLE IF NOT EXISTS weekly_reports (
    outlet TEXT NOT NULL,
    week_start TEXT NOT NULL,
    created_at TEXT NOT NULL,
    method TEXT NOT NULL,
    markdown TEXT NOT NULL,
    PRIMARY KEY (outlet, week_start)
);
CREATE TABLE IF NOT EXISTS briefings (fingerprint TEXT PRIMARY KEY, created_at TEXT NOT NULL, content TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS events (
    event_id INTEGER PRIMARY KEY,
    date TEXT NOT NULL,
    outlet TEXT NOT NULL,
    name TEXT NOT NULL,
    change_pct REAL NOT NULL CHECK (change_pct > -100),
    UNIQUE (date, outlet)
);
CREATE TABLE IF NOT EXISTS usage_log (
    log_id INTEGER PRIMARY KEY,
    asked_at TEXT NOT NULL,
    question TEXT NOT NULL,
    sql TEXT,
    answer TEXT,
    success INTEGER NOT NULL,
    error TEXT,
    retried INTEGER NOT NULL DEFAULT 0,
    row_count INTEGER,
    response_ms INTEGER,
    model TEXT,
    feedback INTEGER
);
CREATE TABLE IF NOT EXISTS column_mappings (
    layout_key TEXT PRIMARY KEY,
    mapping TEXT NOT NULL,
    confirmed_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
"""

ALL_OUTLETS = "All outlets"
MAX_OUTLETS = 6  # one clearly different chart colour each
PLACEHOLDER = re.compile(r"Outlet \d+")  # names a new database starts with
_OUTLET_TABLES = ("sales", "wastage", "reviews", "events")
_REQUIRED_TABLES = {"sales", "wastage", "reviews", "items", "imports", "usage_log", "meta", "outlets"}


@contextmanager
def connect(path: Path | str) -> Iterator[sqlite3.Connection]:
    """Read-write connection: commits on success, rolls back on error, always closes."""
    conn = sqlite3.connect(str(path), timeout=15)
    conn.row_factory = sqlite3.Row
    try:
        with conn:
            yield conn
    finally:
        conn.close()


def init_db(path: Path | str) -> None:
    """Create missing tables. A new database starts with two placeholder outlets."""
    with connect(path) as conn:
        conn.executescript(SCHEMA)
        if not conn.execute("SELECT 1 FROM outlets").fetchone():
            conn.executemany(
                "INSERT INTO outlets (outlet_id, outlet) VALUES (?, ?)",
                [(1, "Outlet 1"), (2, "Outlet 2")],
            )
        conn.execute(
            "INSERT OR IGNORE INTO meta VALUES ('started_on', ?)", (date.today().isoformat(),)
        )


def query(path: Path | str, sql: str, params: tuple | list = ()) -> pd.DataFrame:
    with connect(path) as conn:
        return pd.read_sql_query(sql, conn, params=params)


def get_meta(path: Path | str, key: str, default: str | None = None) -> str | None:
    with connect(path) as conn:
        row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default


def set_meta(path: Path | str, key: str, value: str) -> None:
    with connect(path) as conn:
        conn.execute("INSERT OR REPLACE INTO meta VALUES (?, ?)", (key, value))


def outlets(path: Path | str) -> list[str]:
    """Outlet names in fixed order: the first is Outlet 1, the second Outlet 2."""
    with connect(path) as conn:
        return [r["outlet"] for r in conn.execute("SELECT outlet FROM outlets ORDER BY outlet_id")]


def outlet_ids(conn: sqlite3.Connection) -> dict[str, int]:
    return {r["outlet"]: r["outlet_id"] for r in conn.execute("SELECT * FROM outlets")}


def rename_outlets(path: Path | str, new_names: list[str]) -> None:
    """Rename outlets everywhere. Row keys use outlet ids, so de-duplication is unaffected."""
    names = [" ".join(n.split()) for n in new_names]
    if any(not n for n in names):
        raise ValueError("Outlet names cannot be empty.")
    if len({n.lower() for n in names}) != len(names):
        raise ValueError("Every outlet needs a different name.")
    if any(n.lower() == ALL_OUTLETS.lower() for n in names):
        raise ValueError(f"'{ALL_OUTLETS}' is reserved. Please choose another name.")
    with connect(path) as conn:
        old = [r["outlet"] for r in conn.execute("SELECT outlet FROM outlets ORDER BY outlet_id")]
        if len(old) != len(names):
            raise ValueError("Please give a name for every outlet.")
        tables = ["outlets", "sales", "wastage", "reviews", "review_themes", "events"]
        # Two passes through temporary names, so swapping the two names also works.
        for table in tables:
            for i, name in enumerate(old):
                conn.execute(f"UPDATE {table} SET outlet = ? WHERE outlet = ?", (f"~renaming-{i}~", name))
            for i, name in enumerate(names):
                conn.execute(f"UPDATE {table} SET outlet = ? WHERE outlet = ?", (name, f"~renaming-{i}~"))
        # Saved reports mention the old name in their text.
        if old != names:
            conn.execute("DELETE FROM weekly_reports")


def unused_outlets(path: Path | str) -> list[str]:
    """Outlets without a single stored row."""
    with connect(path) as conn:
        return [name for name in outlets(path) if not any(
            conn.execute(f"SELECT 1 FROM {t} WHERE outlet = ? LIMIT 1", (name,)).fetchone() for t in _OUTLET_TABLES)]


def add_outlet(path: Path | str, name: str) -> None:
    name, current = " ".join(name.split()), outlets(path)
    if not name or name.lower() == ALL_OUTLETS.lower() or name.lower() in {o.lower() for o in current}:
        raise ValueError("Please enter a new outlet name that is not in use yet.")
    if len(current) >= MAX_OUTLETS:
        raise ValueError(f"The app supports up to {MAX_OUTLETS} outlets.")
    with connect(path) as conn:
        conn.execute("INSERT INTO outlets (outlet) VALUES (?)", (name,))


def remove_outlet(path: Path | str, name: str) -> None:
    if name not in unused_outlets(path) or len(outlets(path)) < 2:
        raise ValueError("Only an outlet without any data can be removed, and one outlet must remain.")
    with connect(path) as conn:
        conn.execute("DELETE FROM outlets WHERE outlet = ?", (name,))


def set_up_outlets(path: Path | str, names: dict[str, str | None]) -> None:
    """Take outlet names from a file: {name in file: placeholder it replaces, or None for any free one}.

    Placeholders such as 'Outlet 2' that stay unused are removed, so one outlet works as well as six.
    """
    wanted = [(" ".join(n.split()), target) for n, target in names.items()]
    known = {o.lower() for o in outlets(path)}
    if len(known | {n.lower() for n, _ in wanted}) - len([o for o in unused_outlets(path) if PLACEHOLDER.fullmatch(o)]) > MAX_OUTLETS:
        raise ValueError(f"The file has more outlets than the app supports ({MAX_OUTLETS}). Check the outlet column.")
    for name, target in sorted(wanted, key=lambda w: w[1] is None):
        current = outlets(path)
        if name.lower() in {o.lower() for o in current}:
            continue
        free = [o for o in unused_outlets(path) if PLACEHOLDER.fullmatch(o)]
        replaced = target if target in current else free[0] if free else None
        if replaced:
            rename_outlets(path, [name if o == replaced else o for o in current])
        else:
            add_outlet(path, name)
    kept = {n.lower() for n, _ in wanted}
    for name in unused_outlets(path):
        if PLACEHOLDER.fullmatch(name) and name.lower() not in kept and len(outlets(path)) > 1:
            remove_outlet(path, name)


def weekday_fields(iso_date: str) -> tuple[str, int]:
    """('Saturday', 1) for an ISO date string."""
    number = date.fromisoformat(iso_date).weekday()
    return WEEKDAYS[number], int(number >= 5)


def ensure_item(conn: sqlite3.Connection, item: str, category: str | None = None) -> str:
    """Add the item if it is new and return its stored spelling ('LATTE' -> 'Latte')."""
    clean = " ".join(str(item).split())
    if not clean:
        raise ValueError("Please enter an item name.")
    row = conn.execute("SELECT item, category FROM items WHERE item = ?", (clean,)).fetchone()
    if row is None:
        conn.execute("INSERT INTO items (item, category) VALUES (?, ?)", (clean, category))
        return clean
    if category and not row["category"]:
        conn.execute("UPDATE items SET category = ? WHERE item = ?", (category, clean))
    return row["item"]


def now_text() -> str:
    return datetime.now().isoformat(sep=" ", timespec="seconds")


def backup_bytes(path: Path | str) -> bytes:
    """A consistent copy of the database, safe even if a write is in progress."""
    handle, temp_name = tempfile.mkstemp(suffix=".db")
    os.close(handle)
    try:
        with closing(sqlite3.connect(str(path))) as src, closing(sqlite3.connect(temp_name)) as dst:
            src.backup(dst)
        return Path(temp_name).read_bytes()
    finally:
        os.unlink(temp_name)


def restore_backup(path: Path | str, content: bytes) -> Path:
    """Replace the database with a backup, keeping a safety copy. Returns that copy's path."""
    path = Path(path)
    incoming = path.with_suffix(".incoming")
    incoming.write_bytes(content)
    try:
        try:
            with closing(sqlite3.connect(str(incoming))) as conn:
                tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                healthy = conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        except sqlite3.DatabaseError as exc:
            raise ValueError("This file is not an Outlet Insights backup.") from exc
        if not healthy or not _REQUIRED_TABLES <= tables:
            raise ValueError("This file is not an Outlet Insights backup, or it is damaged.")
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        safety = path.with_name(f"{path.stem}-before-restore-{stamp}.db")
        safety.write_bytes(backup_bytes(path))
        with closing(sqlite3.connect(str(incoming))) as src, closing(sqlite3.connect(str(path))) as dst:
            src.backup(dst)
    finally:
        incoming.unlink(missing_ok=True)
    init_db(path)
    return safety
