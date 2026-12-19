"""Open every page without a browser: with demo data, with an empty database, and with Ollama off."""

import pytest
from streamlit.testing.v1 import AppTest

from outlet_insights import config, db, llm, ui
from outlet_insights.llm import LLMUnavailable

from conftest import ROOT

PAGES = ["home", "insights", "ask", "forecast", "wastage", "reviews", "import_data", "usage", "settings"]


@pytest.fixture(autouse=True)
def ollama_is_off(monkeypatch):
    def refuse(self):
        raise LLMUnavailable("Ollama is not running. Open the Ollama app.")
    monkeypatch.setattr(llm.OllamaClient, "models", refuse)
    ui._model_problem.clear()


def open_page(name, demo_mode):
    config.save_settings(config.Settings(demo_mode=demo_mode))
    app = AppTest.from_file(str(ROOT / "app.py"), default_timeout=60).run()
    if name != "home":
        app.switch_page(f"views/{name}.py").run()
    assert not app.exception, app.exception
    return app


@pytest.mark.parametrize("name", PAGES)
@pytest.mark.parametrize("demo_mode", [True, False])
def test_page_opens_without_ollama(name, demo_mode):
    app = open_page(name, demo_mode)
    assert app.title


def test_ask_page_says_how_to_start_ollama():
    app = open_page("ask", True)
    assert any("Ollama is not running" in w.value for w in app.warning)


def test_logging_waste_through_the_form():
    app = open_page("wastage", False)
    path = config.load_settings().db_path
    with db.connect(path) as conn:
        db.ensure_item(conn, "Veg Puff")
    app.run()
    next(s for s in app.selectbox if s.label == "Item").select("Veg Puff")
    next(b for b in app.button if b.label == "Save entry").click().run()
    assert not app.exception
    assert db.query(path, "SELECT item, quantity FROM wastage").values.tolist() == [["Veg Puff", 1.0]]


def test_switching_demo_mode_changes_the_database():
    app = open_page("settings", True)
    app.toggle[0].set_value(False).run()
    assert not app.exception and config.load_settings().demo_mode is False


def test_report_and_keyword_sorting_work_without_ollama():
    app = open_page("reviews", True)
    next(b for b in app.button if b.label == "Sort by keywords").click().run()
    next(b for b in app.button if b.label == "Create report").click().run()
    assert not app.exception and any("Suggested actions" in m.value for m in app.markdown)


@pytest.mark.parametrize("value, text", [(1234567, "₹12,34,567"), (999, "₹999"), (100000, "₹1,00,000"), (-1500, "-₹1,500"), (None, "–"), (0, "₹0")])
def test_indian_number_format(value, text):
    assert ui.rupees(value) == text


def test_customer_text_cannot_load_images():
    assert ui.safe_markdown("![x](http://a.b/c.png)").startswith("!\\[x\\]")


def test_uploading_files_sets_up_the_outlets_and_leads_to_insights():
    """A fresh install: upload one file per outlet and press Import, nothing else."""
    from conftest import ROOT as root
    config.save_settings(config.Settings(demo_mode=False))
    path = config.load_settings().db_path
    for name in ("01_POS_sales_Outlet1.xlsx", "02_POS_sales_Outlet2.csv"):
        app = open_page("import_data", False)
        content = (root / "tests" / "fixtures" / name).read_bytes()
        app.file_uploader[0].upload(name, content, "application/octet-stream").run()
        assert not app.exception, app.exception
        for _ in range(2):  # the second outlet needs one click
            button = next((b for b in app.button if b.label.startswith("Set up the outlets")), None)
            if button:
                button.click().run()
        next(b for b in app.button if b.label.startswith("Import ")).click().run()
        assert not app.exception, app.exception
        assert any("rows added" in s.value for s in app.success)
    assert db.outlets(path) == ["Outlet 1 - Lake View", "Outlet 2 - Old Town"]
    assert len(db.query(path, "SELECT DISTINCT outlet FROM sales")) == 2
