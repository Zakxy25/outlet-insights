"""What each importable field is called in real-world files.

This is the one place to edit when a POS uses an unfamiliar column name. Names are
compared in lower case with punctuation removed. Earlier names are preferred.
"""

from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class Field:
    label: str
    aliases: tuple[str, ...]
    required: bool = False
    avoid: tuple[str, ...] = ()  # words that rule a column out for this field


_DATE = Field("Date", ("bill date", "invoice date", "order date", "business date", "sale date", "date",
                       "date time", "datetime", "bill datetime", "created at", "timestamp", "dt"),
              required=True, avoid=("expiry", "due", "mfg"))
_ITEM = Field("Item", ("item name", "product name", "menu item", "item description", "item", "product",
                       "dish", "particulars", "description", "article"), required=True,
              avoid=("code", "id", "category", "group", "count", "type", "no", "qty", "price", "rate"))
_QTY = Field("Quantity", ("quantity", "qty", "qty sold", "quantity sold", "units sold", "units", "nos", "pcs"),
             required=True)
_OUTLET = Field("Outlet", ("outlet name", "outlet", "store name", "store", "branch name", "branch",
                           "location", "restaurant name", "restaurant", "shop", "cafe"), avoid=("code",))

FIELDS: dict[str, dict[str, Field]] = {
    "sales": {
        "date": _DATE,
        "item": _ITEM,
        "quantity": _QTY,
        "amount": Field("Amount (line total)", (
            "net amount", "net sales", "net total", "line total", "item total", "total amount", "amount",
            "amt", "final amount", "total price", "total", "net", "gross amount", "gross sales",
            "gross total", "sales", "sale value", "value"),
            avoid=("tax", "gst", "cgst", "sgst", "discount", "qty", "round", "bill", "paid", "tip")),
        "unit_price": Field("Price per unit", ("unit price", "rate", "selling price", "price", "mrp", "unit rate"),
                            avoid=("total", "tax")),
        "bill_no": Field("Bill number", (
            "bill no", "bill number", "invoice no", "invoice number", "order no", "order number",
            "order id", "receipt no", "receipt number", "bill id", "invoice", "bill", "check no",
            "transaction id", "kot no"), avoid=("date", "amount", "time", "type", "status", "total")),
        "time": Field("Time", ("bill time", "order time", "invoice time", "time", "created time", "hour"),
                      avoid=("date",)),
        "category": Field("Category", ("item category", "category name", "category", "item group", "group name",
                                       "group", "department", "menu category"), avoid=("payment", "order")),
        "outlet": _OUTLET,
        "payment_mode": Field("Payment mode", ("payment mode", "payment type", "payment method", "pay mode",
                                               "paid by", "payment", "tender", "settlement"), avoid=("amount", "status")),
        "channel": Field("Channel", ("channel", "order type", "order source", "sales channel", "bill type",
                                     "service type", "order from", "source", "platform", "type"),
                         avoid=("payment", "item")),
        "status": Field("Bill status", ("bill status", "order status", "invoice status", "status"),
                        avoid=("payment",)),
    },
    "wastage": {
        "date": _DATE,
        "item": _ITEM,
        "quantity": Field("Quantity wasted", ("wastage qty", "waste qty", "wasted qty", "quantity wasted",
                                              "qty wasted", "wastage quantity", "wastage", "waste")
                          + _QTY.aliases, required=True, avoid=("reason", "value", "cost", "amount")),
        "reason": Field("Reason", ("reason", "wastage reason", "waste reason", "remarks", "remark", "cause",
                                   "comments", "notes")),
        "outlet": _OUTLET,
        "unit_cost": Field("Cost per unit", ("unit cost", "cost per unit", "cost price", "rate", "cost", "price"),
                           avoid=("total",)),
        "waste_value": Field("Total waste value", ("waste value", "wastage value", "wastage amount", "total cost",
                                                   "loss", "amount", "value", "total")),
        "logged_by": Field("Logged by", ("logged by", "entered by", "staff name", "staff", "employee", "name",
                                         "by", "signature"), avoid=("item", "outlet", "product", "store")),
    },
    "reviews": {
        "date": Field("Date", ("review date", "date", "posted on", "created at", "timestamp", "time"), required=True),
        "outlet": _OUTLET,
        "source": Field("Source", ("source", "platform", "channel", "site", "app")),
        "rating": Field("Rating", ("rating", "star rating", "stars", "score", "overall rating"), required=True,
                        avoid=("food", "delivery", "count")),
        "review_text": Field("Review text", ("review text", "review", "comment", "comments", "feedback", "text",
                                             "customer review", "message", "description"),
                             avoid=("date", "id", "by", "count")),
    },
    "items": {
        "item": _ITEM,
        "category": Field("Category", ("item category", "category name", "category", "item group", "group")),
        "unit_cost": Field("Cost per unit", ("unit cost", "cost per unit", "cost price", "making cost", "cost"),
                           required=True, avoid=("total", "selling", "sale")),
        "is_perishable": Field("Perishable", ("is perishable", "perishable")),
    },
}


def normalise(value: object) -> str:
    return " ".join(re.sub(r"[^a-z0-9]+", " ", str(value or "").lower()).split())


def match_score(header: object, field: Field) -> int:
    """0 when the header does not look like the field; higher is a better match."""
    text = normalise(header)
    if not text:
        return 0
    if text in field.aliases:
        return 200 - field.aliases.index(text)
    words = set(text.split())
    if words & set(field.avoid):
        return 0
    for position, alias in enumerate(field.aliases):
        if set(alias.split()) <= words:
            return 100 + 10 * len(alias.split()) - position - 2 * len(words)
    return 0
