from datetime import date, timedelta

import pandas as pd
import streamlit as st

from outlet_insights import db, forecast, metrics, ui

_, path = ui.current()
st.title("Demand forecast")
if metrics.latest_day(path) is None:
    ui.no_sales_message()
    st.stop()

columns = st.columns([2, 2, 3, 2], vertical_alignment="bottom")
outlet = columns[0].selectbox("Outlet", db.outlets(path))
last = metrics.outlet_latest_days(path).get(outlet)
if last is None:
    st.info("No sales have been imported for this outlet yet.")
    st.stop()
last_day = date.fromisoformat(last)
first_target = last_day + timedelta(days=1)
target = columns[1].date_input("Forecast for", max(date.today() + timedelta(days=1), first_target), min_value=first_target,
                               max_value=max(date.today(), last_day) + timedelta(days=60), format="DD/MM/YYYY")
service = columns[2].slider("Chance of not running out", 50, 99, 80, format="%d%%",
                            help="Higher means more safety stock: fewer sold-out items, but more waste.") / 100
perishable_items = set(db.query(path, "SELECT item FROM items WHERE is_perishable = 1")["item"])
only_perishable = columns[3].toggle("Perishable items only", value=bool(perishable_items))
if target is None:
    st.stop()

ahead = (target - last_day).days
if ahead > 7:
    st.warning(f"The latest sales for this outlet are from {last_day:%d %b %Y}, {ahead} days before this date. Import newer sales for a better forecast.")
loaded = ui.cached_forecast(str(path), ui.version(path), outlet, min(ahead, 14))
history, test = loaded
if len(history.units) < forecast.MIN_HISTORY_DAYS:
    st.warning(f"Only {len(history.units)} days of sales are available. Treat these numbers as rough until there are at least four weeks.")

event = forecast.get_event(path, outlet, target)
with st.expander(f"Festival or event on {target:%a %d %b}" + (f": {ui.safe_markdown(event[0])} ({event[1]:+.0f}%)" if event else ""), expanded=bool(event)):
    with st.form(f"event-{outlet}-{target}", border=False):
        left, middle, right = st.columns([3, 2, 1], vertical_alignment="bottom")
        name = left.text_input("Name", event[0] if event else "", placeholder="Diwali")
        change = middle.number_input("Expected change in demand (%)", -90, 300, int(event[1]) if event else 0, step=5)
        if right.form_submit_button("Save", width="stretch"):
            forecast.save_event(path, outlet, target, name, change)
            st.rerun()
    st.caption("Set it to 0 to remove it. After the day has passed, the adjustment also stops that day from distorting later forecasts.")

with st.expander("Past festivals and events"):
    st.caption("Mark past festivals so they do not distort the forecast. The app measures the change from your sales. "
               "Marked festivals can also be used by name in Ask your data.")
    with st.form("past_event", border=False):
        left, middle, right = st.columns([2, 3, 1], vertical_alignment="bottom")
        past_name = left.text_input("Festival", placeholder="Diwali")
        span = middle.date_input("First and last day", (), max_value=last_day, format="DD/MM/YYYY")
        if right.form_submit_button("Mark", width="stretch"):
            if not past_name.strip() or len(span) != 2:
                st.error("Please enter a name, a first day and a last day.")
            elif (span[1] - span[0]).days > 30:
                st.error("Please choose at most 31 days.")
            elif all(c is None for c in forecast.save_past_event(path, db.outlets(path), *span, past_name).values()):
                st.error("There are no earlier sales to compare these days with.")
            else:
                st.rerun()
    for number, past in enumerate(forecast.list_events(path).itertuples()):
        left, right = st.columns([5, 1], vertical_alignment="center")
        left.markdown(f"**{ui.safe_markdown(past.name)}**, {ui.safe_markdown(past.outlet)}: {past.first_day} to {past.last_day}, {past.change_pct:+.0f}%")
        if right.button("Remove", key=f"remove-event{number}"):
            forecast.delete_event(path, past.outlet, past.name, past.first_day, past.last_day)
            st.rerun()

table = forecast.forecast_day(history, test, target, service, event[1] if event else 0)
items = [i for i in table["item"] if i in perishable_items] if only_perishable else list(table["item"])
table = table[table["item"].isin(items)]
table["waste"] = table["item"].map(forecast.average_waste(path, outlet, last_day)).fillna(0.0)

st.subheader(f"Prepare for {target:%A %d %B}")
if table.empty:
    st.info("No items to show. Mark items as perishable on the Wastage page (Items and costs), or switch off 'Perishable items only'.")
else:
    st.dataframe(table[["item", "prep", "forecast", "buffer", "recent_daily", "waste"]], hide_index=True, width="stretch", column_config={
        "item": "Item",
        "prep": st.column_config.NumberColumn("Prepare", help="Forecast plus safety buffer, rounded up"),
        "forecast": st.column_config.NumberColumn("Forecast", format="%.1f"),
        "buffer": st.column_config.NumberColumn("Safety buffer", format="%.1f"),
        "recent_daily": st.column_config.NumberColumn("Average day (4 weeks)", format="%.1f"),
        "waste": st.column_config.NumberColumn("Wasted per day (4 weeks)", format="%.1f")})
    st.download_button("Download prep list", table.round(1).to_csv(index=False).encode("utf-8-sig"),
                       f"prep-{target}.csv", "text/csv", icon=":material/download:", on_click="ignore")
    st.caption("The forecast uses past sales. On days an item sold out, real demand was higher than the sales show, so raise those items by hand.")

st.subheader("Can you trust it?")
score = forecast.accuracy(test, items)
if pd.isna(score["model"]) or pd.isna(score["naive"]):
    st.info("There is not enough history for an accuracy check yet. It needs about five weeks of sales.")
else:
    better = score["model"] < score["naive"]
    enough = forecast.service_check(test, service, items)
    columns = st.columns(3)
    columns[0].metric("Forecast error (WAPE)", f"{score['model']:.0%}", help="Average miss as a share of units sold, last 4 weeks. Lower is better.")
    columns[1].metric("Error of 'same day last week'", f"{score['naive']:.0%}")
    columns[2].metric("Prep would have been enough", ui.percent(enough), help=f"Share of item-days in the last 4 weeks. Your target is {service:.0%}.")
    if better:
        st.success(f"Over the last 4 weeks this forecast was {1 - score['model'] / score['naive']:.0%} more accurate than repeating last week's sales.")
    else:
        st.warning("Over the last 4 weeks this forecast was not better than repeating last week's sales. Use your own judgement.")
    recent = test[test["item"].isin(items) & (test["date"] > test["date"].max() - pd.Timedelta(days=28))]
    totals = recent.groupby("date", as_index=False)[["actual", "forecast"]].sum().melt("date", var_name="series", value_name="units")
    totals["series"] = totals["series"].map({"actual": "Actual units sold", "forecast": "Forecast"})
    ui.show_chart(ui.line_chart(totals, "date", "units", "series"), "backtest")
    st.caption(f"Each past day was forecast using only data from at least {min(ahead, 14)} day(s) earlier, like the forecast above. "
               "Errors for single items are larger than this chart of totals suggests.")
