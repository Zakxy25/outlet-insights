import shutil
from datetime import date

import pytest

from outlet_insights import db, reviews
from outlet_insights.config import SENTIMENTS, THEMES
from outlet_insights.llm import LLMError, LLMUnavailable

from test_ask import FakeLLM

GOOD = {"themes": [{"theme": "Service Speed", "sentiment": "negative"}, {"theme": "food quality", "sentiment": "positive"}]}
DAY = date(2026, 6, 15)


def test_valid_reply_is_accepted():
    themes, method = reviews.classify("Slow but tasty", 3, FakeLLM(GOOD))
    assert themes == [("service speed", "negative"), ("food quality", "positive")] and method == "ai"


@pytest.mark.parametrize("bad", [
    {"themes": [{"theme": "parking", "sentiment": "negative"}]}, {"themes": [{"theme": "food quality", "sentiment": "angry"}]},
    {"themes": []}, {"themes": "food"}, {"themes": ["food quality"]}, {}, LLMError("not JSON")])
def test_invalid_reply_is_retried_then_falls_back_to_keywords(bad):
    assert reviews.classify("Very slow service", 2, FakeLLM(bad, GOOD))[1] == "ai"
    themes, method = reviews.classify("Very slow service", 2, FakeLLM(bad, bad))
    assert method == "keyword" and ("service speed", "negative") in themes


@pytest.mark.parametrize("text, rating, expected", [
    ("Rude staff at the counter.", 1, ("staff behaviour", "negative")),
    ("Best cappuccino in town", 5, ("coffee/beverage quality", "positive")),
    ("Tables were sticky and dirty", 2, ("cleanliness", "negative")),
    ("Great coffee but overpriced", 3, ("pricing/value", "negative")),
    ("Great coffee but overpriced", 3, ("coffee/beverage quality", "positive")),
    ("Delivery was on time, no spills", 4, ("delivery/packaging", "positive")),
    ("One item missing", 1, ("order accuracy", "negative")),
    ("Too much rush in the evening and orders take forever.", 3, ("service speed", "negative")),
    ("Waited almost 25 minutes", 3, ("service speed", "negative")),
    ("Prices went up again, not worth it.", 3, ("pricing/value", "negative")),
    ("Garlic bread was crispy, loved it.", 5, ("food quality", "positive")),
    ("Hmm", 5, ("other", "positive"))])
def test_keyword_classifier(text, rating, expected):
    themes = reviews.keyword_themes(text, rating)
    assert expected in themes
    assert all(t in THEMES and s in SENTIMENTS for t, s in themes)


def test_reviews_are_processed_once_and_duplicates_refused(empty_db):
    assert reviews.add_review(empty_db, DAY, "Outlet 1", "Google", 2, "Very slow service")
    assert not reviews.add_review(empty_db, DAY, "Outlet 1", "Google", 2, "Very  slow service ")
    assert reviews.add_review(empty_db, DAY, "Outlet 1", "Google", 5, "")
    client = FakeLLM(GOOD)
    assert reviews.analyze_pending(empty_db, client) == {"ai": 1, "rating only": 1}
    assert reviews.analyze_pending(empty_db, client) == {} and len(client.calls) == 1


def test_ollama_stopping_midway_keeps_the_rest_pending(empty_db):
    for text in ("one", "two", "three"):
        reviews.add_review(empty_db, DAY, "Outlet 1", "Google", 4, text)
    with pytest.raises(LLMUnavailable):
        reviews.analyze_pending(empty_db, FakeLLM(GOOD, LLMUnavailable("stopped")))
    assert reviews.pending_count(empty_db) == 2


def test_weekly_report_trends_quotes_and_actions(empty_db):
    for day, text in [(date(2026, 6, 9), "Slow service"), (DAY, "Very slow service"), (date(2026, 6, 21), "Waited 40 minutes"),
                      (date(2026, 6, 22), "Slow, but next week")]:
        reviews.add_review(empty_db, day, "Outlet 1", "Google", 2, text)
    reviews.add_review(empty_db, DAY, "Outlet 2", "Google", 5, "Slow at the other outlet")
    reviews.analyze_pending(empty_db, None)
    summary = reviews.week_summary(empty_db, "Outlet 1", DAY)
    row = summary["themes"].set_index("theme").loc["service speed"]
    assert (row.this_week, row.last_week, row.trend) == (2, 1, "▲ up")
    assert len(summary["quotes"]["service speed"]) == 2 and summary["rating"] == 2
    text = reviews.create_report(empty_db, "Outlet 1", DAY, FakeLLM({"actions": ["Do A", "Do B", "Do C"]}))
    assert "1. Do A" in text and "15 Jun 2026 to 21 Jun 2026" in text and "local AI" in text
    assert reviews.saved_report(empty_db, "Outlet 1", DAY)["markdown"] == text


@pytest.mark.parametrize("client", [None, FakeLLM({"actions": ["only one"]}), FakeLLM(LLMError("x")), FakeLLM({"actions": None})])
def test_report_always_has_three_actions(demo_db, tmp_path, client):
    path = shutil.copy(demo_db, tmp_path / "c.db")
    text = reviews.create_report(path, "City Mall", date(2026, 6, 8), client)
    assert "\n3. " in text and "Standard suggestions" in text


def test_report_for_a_week_without_reviews(empty_db):
    assert "no ratings" in reviews.create_report(empty_db, "Outlet 1", DAY, None)


def test_demo_reviews_have_some_pending(demo_db):
    assert 0 < reviews.pending_count(demo_db) < len(db.query(demo_db, "SELECT 1 FROM reviews"))


def test_smiling_quickly_is_not_service_speed():
    assert reviews.keyword_themes("Friendly team, quick to smile.", 5) == [("staff behaviour", "positive")]
