"""The model only proposes a layout. These tests feed it wrong answers on purpose."""

import pytest

from outlet_insights import importer, layout_ai
from outlet_insights.llm import LLMError

SALES = """When,What was sold,How many,Each,Line worth
15/11/2026,Cappuccino,2,190,380
15/11/2026,Brownie,3,120,360
16/11/2026,Veg Puff,4,60,240"""
COSTS = """Dish,MRP,We spend
Cold Coffee,210,60
Muffin,130,38
Pasta,280,95"""
RIGHT = [(1, "date"), (2, "item"), (3, "quantity"), (4, "unit_price"), (5, "amount")]


def grid_of(text):
    return next(iter(importer.read_file("x.csv", text.encode()).values()))


def reply(columns, kind="sales", header_row=1):
    return {"kind": kind, "header_row": header_row, "columns": [{"column": c, "field": f} for c, f in columns]}


class Model:
    def __init__(self, *replies):
        self.replies, self.asked = list(replies), []

    def chat_json(self, messages, schema, max_tokens=0):
        self.asked.append(messages)
        answer = self.replies.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


def test_good_answer_is_used():
    model = Model(reply(RIGHT))
    layout = layout_ai.read_layout(grid_of(SALES), model)
    assert (layout.kind, layout.header_row) == ("sales", 0) and len(model.asked) == 1
    assert layout.mapping == {"date": "When", "item": "What was sold", "quantity": "How many", "unit_price": "Each", "amount": "Line worth"}


def test_column_that_the_cells_contradict_is_refused_and_corrected():
    model = Model(reply([(2, "date"), (1, "item"), (3, "quantity"), (5, "amount")]), reply(RIGHT))
    layout = layout_ai.read_layout(grid_of(SALES), model)
    assert layout.mapping["date"] == "When" and len(model.asked) == 2
    assert "do not fit What was sold as date" in model.asked[1][-1]["content"]


def test_still_wrong_after_the_second_try_leaves_the_field_empty():
    wrong = reply([(2, "date"), (3, "quantity"), (5, "amount")])
    layout = layout_ai.read_layout(grid_of(SALES), Model(wrong, wrong))
    assert layout.mapping.get("item") is None and layout_ai.needs_help(layout.kind, layout.mapping)


def test_date_and_time_in_one_column_is_the_date():
    grid = grid_of(SALES.replace("2026,", "2026 09:10,"))
    layout = layout_ai.read_layout(grid, Model(reply([(1, "time"), (2, "item"), (3, "quantity"), (5, "amount")])))
    assert layout.mapping["date"] == "When" and "time" not in layout.mapping


def test_swapped_price_and_amount_are_put_right():
    swapped = reply([(1, "date"), (2, "item"), (3, "quantity"), (5, "unit_price"), (4, "amount")])
    assert layout_ai.read_layout(grid_of(SALES), Model(swapped)).mapping["amount"] == "Line worth"


def test_selling_price_is_never_taken_as_cost():
    wrong = reply([(1, "item"), (2, "unit_cost")], "items")
    layout = layout_ai.read_layout(grid_of(COSTS), Model(wrong, reply([(1, "item"), (3, "unit_cost")], "items")))
    assert layout.mapping["unit_cost"] == "We spend"


def test_kind_is_limited_by_the_presence_of_dates():
    assert layout_ai.possible_kinds(grid_of(COSTS)) == ["items"]
    assert "items" not in layout_ai.possible_kinds(grid_of("REGISTER\nNov 2026\n" + SALES))


@pytest.mark.parametrize("bad", [LLMError("off"), {}, {"kind": "sales", "header_row": 99, "columns": []}, {"kind": "sales", "header_row": 1, "columns": "x"}])
def test_useless_answers_do_not_crash(bad):
    layout = layout_ai.read_layout(grid_of(SALES), Model(bad, bad))
    assert layout is None or layout_ai.needs_help(layout.kind, layout.mapping)


def test_known_layouts_do_not_need_the_model():
    grid = grid_of("Date,Item,Qty,Amount\n15/11/2026,Latte,1,200\n16/11/2026,Latte,1,200")
    assert not layout_ai.needs_help("sales", importer.suggest_mapping(grid, 0, "sales"))
