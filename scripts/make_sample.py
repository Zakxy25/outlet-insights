"""Rebuild samples/unfamiliar_sales.csv: 90 invented days with headings that the name rules do not know.

    python scripts/make_sample.py
"""

import sys
import tempfile
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from outlet_insights import db, demo  # noqa: E402

if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "sample.db"
        demo.build_demo(path, end=date(2026, 12, 15), days=90, seed=11)
        sales = db.query(path, """SELECT strftime('%d/%m/%Y', date) || ' ' || time AS "When", outlet AS "Cafe site", bill_no AS "Bill slip",
                                  item AS "What was sold", CAST(quantity AS INTEGER) AS "How many", amount AS "Line worth", channel AS "Via"
                                  FROM sales ORDER BY date, time, sale_id""")
    target = ROOT / "samples" / "unfamiliar_sales.csv"
    sales.to_csv(target, index=False, lineterminator="\n")
    print(f"{len(sales):,} rows written to {target.relative_to(ROOT)}")
