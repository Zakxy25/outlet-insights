import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from outlet_insights import db, demo  # noqa: E402


@pytest.fixture(autouse=True)
def isolated_data_folder(tmp_path, monkeypatch):
    """No test may ever touch the owner's real data folder."""
    folder = tmp_path / "data"
    monkeypatch.setenv("OUTLET_INSIGHTS_DATA", str(folder))
    return folder


@pytest.fixture
def empty_db(tmp_path):
    path = tmp_path / "test.db"
    db.init_db(path)
    return path


@pytest.fixture(scope="session")
def demo_db(tmp_path_factory):
    """Shared, read-only by convention: tests that write must copy it first."""
    from datetime import date

    path = tmp_path_factory.mktemp("demo") / "demo.db"
    demo.build_demo(path, end=date(2026, 6, 17))
    return path
