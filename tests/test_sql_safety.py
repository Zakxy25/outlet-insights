import sqlite3

import pytest

from outlet_insights import db, sql_safety
from outlet_insights.sql_safety import QueryFailed, UnsafeSQL, open_restricted, run_select

BLOCKED = [
    "DELETE FROM sales", "UPDATE sales SET amount = 0", "INSERT INTO items (item) VALUES ('x')", "DROP TABLE sales",
    "CREATE TABLE x (a)", "CREATE TEMP TABLE x (a)", "ALTER TABLE sales ADD COLUMN x", "REPLACE INTO items (item) VALUES ('x')",
    "ATTACH DATABASE 'other.db' AS other", "DETACH DATABASE main", "PRAGMA table_info(sales)", "PRAGMA writable_schema = 1",
    "VACUUM", "VACUUM INTO 'copy.db'", "BEGIN", "REINDEX", "ANALYZE", "EXPLAIN SELECT 1",
    "SELECT 1; SELECT 2", "SELECT 1; DROP TABLE sales", "SELECT 1 /* ; */ ; DELETE FROM sales",
    "WITH x AS (SELECT 1) DELETE FROM sales", "WITH x AS (SELECT 1) INSERT INTO items (item) SELECT 'a'",
    "SELECT * FROM usage_log", "SELECT * FROM meta", "SELECT * FROM sqlite_master", "SELECT * FROM main.sqlite_schema",
    "SELECT * FROM pragma_table_info('sales')", "SELECT (SELECT question FROM usage_log LIMIT 1) FROM sales",
    "SELECT load_extension('evil')", "SELECT length(randomblob(1000000000))", "SELECT zeroblob(1000000000)",
    "SELECT COUNT(*) FROM imports", "", "-- nothing", "hello",
]


@pytest.mark.parametrize("sql", BLOCKED)
def test_blocked(empty_db, sql):
    before = empty_db.read_bytes()
    with pytest.raises(UnsafeSQL):
        run_select(empty_db, sql)
    assert empty_db.read_bytes() == before


@pytest.mark.parametrize("sql", [
    "DELETE FROM sales", "ATTACH DATABASE ':memory:' AS x", "PRAGMA table_info(sales)", "CREATE TEMP TABLE x (a)"])
def test_connection_blocks_by_itself_when_the_text_check_is_bypassed(empty_db, sql):
    conn = open_restricted(empty_db)
    with pytest.raises(sqlite3.DatabaseError):
        conn.execute(sql)
    conn.close()


def test_file_is_read_only_even_without_the_authorizer(empty_db):
    conn = open_restricted(empty_db)
    conn.set_authorizer(lambda *_: sqlite3.SQLITE_OK)  # None is only accepted from Python 3.11
    with pytest.raises(sqlite3.OperationalError, match="readonly"):
        conn.execute("DELETE FROM sales")
    conn.close()


@pytest.mark.parametrize("sql", [
    "SELECT outlet, SUM(amount) AS revenue FROM sales GROUP BY outlet;",
    "WITH t AS (SELECT item, SUM(quantity) q FROM sales GROUP BY item) SELECT * FROM t ORDER BY q DESC LIMIT 5",
    "SELECT COUNT(*) FROM sales", "SELECT ';' AS semicolon, 'DROP TABLE sales' AS words FROM items",
    "/* note */ SELECT item FROM items -- trailing; comment",
    "SELECT item, ROW_NUMBER() OVER (PARTITION BY outlet ORDER BY SUM(quantity) DESC) r FROM sales GROUP BY outlet, item",
    "SELECT strftime('%Y-%m', date) m, ROUND(AVG(rating), 2) FROM reviews GROUP BY 1",
    "WITH RECURSIVE d(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM d WHERE x < 5) SELECT * FROM d",
    "SELECT s.item FROM sales s JOIN items i ON i.item = s.item WHERE i.is_perishable = 1",
    "SELECT CAST(quantity AS INTEGER) FROM sales WHERE item LIKE '%latte%' AND hour BETWEEN 16 AND 18",
])
def test_allowed(demo_db, sql):
    run_select(demo_db, sql)


def test_row_cap(demo_db):
    table, truncated = run_select(demo_db, "SELECT * FROM sales")
    assert len(table) == 1000 and truncated


def test_wrong_column_is_a_retryable_error(empty_db):
    with pytest.raises(QueryFailed, match="no such column"):
        run_select(empty_db, "SELECT colour FROM sales")


def test_endless_query_is_stopped(empty_db):
    endless = "WITH RECURSIVE d(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM d) SELECT MAX(x) FROM d"
    with pytest.raises(QueryFailed, match="too long"):
        run_select(empty_db, endless, timeout=0.2)


def test_duplicate_column_names(demo_db):
    table, _ = run_select(demo_db, "SELECT item, item FROM items")
    assert list(table.columns) == ["item", "item (2)"]
    assert sql_safety.MAX_ROWS == 1000 and db.outlets(demo_db)
