import shutil
from datetime import date

import pandas as pd
import pytest
import requests

from outlet_insights import ask, db, forecast
from outlet_insights.config import Settings
from outlet_insights.llm import LLMError, LLMUnavailable, OllamaClient, strip_thinking


class FakeLLM:
    """Returns prepared replies in order, and records what it was sent."""
    model = "fake"

    def __init__(self, *replies):
        self.replies, self.calls = list(replies), []

    def chat_json(self, messages, schema, max_tokens=0):
        self.calls.append([dict(m) for m in messages])
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


@pytest.fixture
def path(demo_db, tmp_path):
    return shutil.copy(demo_db, tmp_path / "copy.db")


GOOD = {"sql": "SELECT outlet, COUNT(*) AS bill_lines FROM sales GROUP BY outlet"}


def log(path):
    return db.query(path, "SELECT * FROM usage_log ORDER BY log_id DESC LIMIT 1").iloc[0]


def test_answer_is_logged_and_feedback_saved(path):
    answer = ask.ask(path, "Lines by outlet?", FakeLLM(GOOD, {"answer": "City Mall has the most bill lines."}))
    assert answer.success and len(answer.table) == 2 and answer.text.startswith("City Mall")
    assert log(path)["success"] == 1 and not answer.retried
    ask.save_feedback(path, answer.log_id, True)
    assert log(path)["feedback"] == 1


def test_sql_error_is_sent_back_once(path):
    client = FakeLLM({"sql": "SELECT colour FROM sales"}, GOOD, {"answer": "Done."})
    answer = ask.ask(path, "q", client)
    assert answer.success and answer.retried
    assert "no such column: colour" in client.calls[1][-1]["content"]


def test_gives_up_after_one_retry(path):
    answer = ask.ask(path, "q", FakeLLM({"sql": "SELECT colour FROM sales"}, {"sql": "SELECT size FROM sales"}))
    assert not answer.success and "one retry" in answer.error and log(path)["success"] == 0


def test_dangerous_sql_never_runs(path):
    before = db.query(path, "SELECT COUNT(*) n FROM sales")["n"][0]
    answer = ask.ask(path, "delete everything", FakeLLM({"sql": "DELETE FROM sales"}, {"sql": "DROP TABLE sales"}))
    assert not answer.success and "safely" in answer.error
    assert db.query(path, "SELECT COUNT(*) n FROM sales")["n"][0] == before


def test_ollama_stopping_midway_is_reported_without_retry(path):
    answer = ask.ask(path, "q", FakeLLM(LLMUnavailable("Ollama is not running.")))
    assert answer.error == "Ollama is not running." and not answer.retried


def test_invented_numbers_are_replaced(path):
    answer = ask.ask(path, "q", FakeLLM(GOOD, {"answer": "City Mall sold 999999 lines."}))
    assert "999999" not in answer.text and answer.text.startswith("Found 2 rows")


def test_answer_survives_a_failed_summary(path):
    assert ask.ask(path, "q", FakeLLM(GOOD, LLMError("slow"))).text.startswith("Found 2 rows")


@pytest.mark.parametrize("text, supported", [
    ("Latte sold 1,234 units", True), ("Latte earned ₹5,678.50", True), ("Latte earned ₹5,679", True),
    ("Latte sold 1,300 units", False), ("Top 5 is led by Latte", True), ("Latte on 2026-06-17 at 10:30", True)])
def test_number_check(text, supported):
    table = pd.DataFrame({"item": ["Latte"], "units": [1234], "revenue": [5678.5]})
    assert ask.numbers_are_supported(text, table, "top 5 items") is supported


def test_prompt_contains_real_values(path):
    prompt, as_of = ask.build_system_prompt(path)
    assert as_of == date(2026, 6, 17)
    for text in ("Outlet 2 = 'Tech Park'", "Paneer Tikka Sandwich", "Cold Beverages", "2026-06-17", "unsold at closing"):
        assert text in prompt


def test_month_comparison_uses_equal_periods():
    assert "same days as this month so far: 2026-05-01 to 2026-05-17" in ask.date_facts(date(2026, 6, 17))
    assert "same days as this month so far: 2026-02-01 to 2026-02-28" in ask.date_facts(date(2026, 3, 31))


def test_prompt_on_an_empty_database(empty_db):
    assert "Outlet 1" in ask.build_system_prompt(empty_db)[0]


@pytest.mark.parametrize("data, expected", [
    ({"date": ["2026-01-01", "2026-01-02"], "revenue": [1, 2]}, ("line", "date", "revenue")),
    ({"item": ["a", "b"], "units": [1, 2]}, ("bar", "item", "units")),
    ({"item": ["a"], "units": [1]}, None), ({"a": [1, 2], "b": [1, 2]}, None)])
def test_chart_choice(data, expected):
    plan = ask.chart_plan(pd.DataFrame(data))
    assert (plan and (plan["type"], plan["x"], plan["y"])) == expected


@pytest.mark.parametrize("text, expected", [
    ("<think>hmm</think>Hi", "Hi"), ("hmm</think>Hi", "Hi"), ("Hi<think>cut off", "Hi"), ("Hi", "Hi")])
def test_think_tags_are_removed(text, expected):
    assert strip_thinking(text) == expected


class Reply:
    def __init__(self, status=200, content="ok", text=""):
        self.status_code, self.text, self.content = status, text, content

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError("bad")

    def json(self):
        return {"message": {"content": self.content}, "models": [{"name": "qwen3:8b"}]}


def test_thinking_is_off_for_qwen3_only(monkeypatch):
    sent = []
    for model in ("qwen3:8b", "qwen2.5:7b"):
        client = OllamaClient(Settings(model=model))
        monkeypatch.setattr(client.http, "post", lambda url, json, timeout: sent.append(dict(json)) or Reply())
        client.chat([])
    assert sent[0]["think"] is False and "think" not in sent[1]


def test_older_ollama_without_think_option(monkeypatch):
    replies = [Reply(400, text="unknown field think"), Reply(content="fine")]
    client = OllamaClient(Settings())
    monkeypatch.setattr(client.http, "post", lambda *a, **k: replies.pop(0))
    assert client.chat([]) == "fine"


def test_clear_messages_for_ollama_problems(monkeypatch):
    client = OllamaClient(Settings(model="missing:1b"))
    monkeypatch.setattr(client.http, "get", lambda *a, **k: Reply())
    assert "ollama pull missing:1b" in client.problem()

    def down(*args, **kwargs):
        raise requests.ConnectionError
    monkeypatch.setattr(client.http, "get", down)
    monkeypatch.setattr(client.http, "post", down)
    assert "not running" in client.problem()
    with pytest.raises(LLMUnavailable):
        client.chat([])


def test_remote_server_is_refused():
    with pytest.raises(LLMError):
        OllamaClient(Settings(ollama_url="http://example.com:11434"))


AS_OF = date(2026, 6, 17)


@pytest.mark.parametrize("question, sql, doubtful", [
    ("Less this month than last month?", "... BETWEEN '2026-05-01' AND '2026-05-31'", True),
    ("Less this month than last month?", "... BETWEEN '2026-05-01' AND '2026-05-17'", False),
    ("Revenue last month?", "... BETWEEN '2026-05-01' AND '2026-05-31'", False),
    ("This week against last week?", "... BETWEEN '2026-06-08' AND '2026-06-14'", True),
    ("Busiest hour?", "SELECT hour FROM sales WHERE date >= '2026-06-01'", True),
    ("Busiest hour in June?", "SELECT hour FROM sales WHERE date >= '2026-06-01'", False),
    ("How many orders came from Swiggy?", "SELECT COUNT(*) FROM sales WHERE channel = 'Swiggy'", True),
    ("How many orders came from Swiggy?", "SELECT COUNT(DISTINCT order_id) FROM sales", False)])
def test_silent_mistakes_are_noticed(question, sql, doubtful):
    assert bool(ask.doubt_about(question, sql, AS_OF)) is doubtful


def test_doubtful_query_gets_one_retry_then_a_visible_note(path):
    bad = {"sql": "SELECT item, SUM(quantity) q FROM sales WHERE date >= '2026-06-01' GROUP BY item LIMIT 1"}
    good = {"sql": "SELECT item, SUM(quantity) q FROM sales GROUP BY item LIMIT 1"}
    fixed = ask.ask(path, "Best item?", FakeLLM(bad, good, LLMError("x")))
    assert fixed.retried and fixed.note is None
    unsure = ask.ask(path, "Best item?", FakeLLM(bad, bad, LLMError("x")))
    assert unsure.success and "does not mention" in unsure.note


def test_rupee_sign_is_not_put_on_units(path):
    answer = ask.ask(path, "q", FakeLLM({"sql": "SELECT 52 AS units"}, {"answer": "You wasted ₹52."}))
    assert answer.text == "The result is units: 52."


def test_daily_results_are_summarised_by_range(path):
    table = pd.DataFrame({"date": ["2026-01-01", "2026-01-02"], "revenue": [125000.0, 99.5]})
    assert ask.plain_answer(table) == "Over 2 dates, revenue ranged from ₹99.50 on 2026-01-02 to ₹1,25,000 on 2026-01-01."


def test_grouped_results_name_the_peak_of_each_group():
    table = pd.DataFrame({"outlet": ["A", "A", "B", "B"], "hour": [10, 17, 10, 17], "orders": [5, 9, 8, 2]})
    assert ask.plain_answer(table) == "Highest orders for each outlet: A: 5 pm (9); B: 10 am (8)."


def test_name_that_is_both_item_and_category():
    question, wrong = "Cold coffee sales in May?", "SELECT SUM(quantity) FROM sales WHERE category = 'Cold Coffee' AND date > '2026-05-01'"
    assert "both an item and a category" in ask.doubt_about(question, wrong, AS_OF, (), ("Cold Coffee",))
    assert ask.doubt_about("Cold coffee category sales in May?", wrong, AS_OF, (), ("Cold Coffee",)) is None
    assert ask.doubt_about(question, wrong.replace("category", "item"), AS_OF, (), ("Cold Coffee",)) is None


def test_incomplete_period_is_mentioned():
    assert "17 Jun 2026" in ask.incomplete_period("Sales?", "... AND '2026-06-30'", AS_OF)
    assert ask.incomplete_period("April against June?", "... AND '2026-06-17'", AS_OF)
    assert ask.incomplete_period("Last 7 days?", "... AND '2026-06-17'", AS_OF) is None
    assert ask.incomplete_period("Sales in June?", "... AND '2026-06-30'", date(2026, 6, 30)) is None


def test_marked_festivals_reach_the_model(path):
    forecast.save_past_event(path, db.outlets(path), date(2026, 6, 1), date(2026, 6, 2), "Food Fest")
    prompt, _ = ask.build_system_prompt(path)
    assert "'Food Fest' = 2026-06-01 to 2026-06-02 (the week before it: 2026-05-25 to 2026-05-31)" in prompt
    assert ask.doubt_about("Revenue at Food Fest?", "... '2026-06-01'", AS_OF, ("Food Fest",)) is None


def test_rupee_totals_called_sales_get_a_rupee_sign(path):
    answer = ask.ask(path, "q", FakeLLM({"sql": "SELECT ROUND(SUM(amount), 0) AS total_sales FROM sales"}, LLMError("x")))
    assert answer.text.startswith("The result is total revenue: ₹")


def test_hours_are_written_as_a_clock_time():
    assert [ask.format_value(h, "hour") for h in (0, 9, 12, 18)] == ["12 am", "9 am", "12 pm", "6 pm"]
