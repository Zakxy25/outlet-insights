from datetime import timedelta

import streamlit as st

from outlet_insights import db, metrics, ui

_, path = ui.current()
st.title("Home")
end = metrics.latest_day(path)
if end is None:
    ui.no_sales_message()
    st.stop()

start = end - timedelta(days=6)
st.caption(f"Last 7 days of sales: {start:%a %d %b} to {end:%a %d %b %Y}, compared with the 7 days before.")
unused = {o for o in db.unused_outlets(path) if db.PLACEHOLDER.fullmatch(o)}
outlets = [o for o in db.outlets(path) if o not in unused]
latest = metrics.outlet_latest_days(path)
behind = [o for o in outlets if latest.get(o, "") < end.isoformat()]
if behind:
    st.warning("Sales are not up to date for " + ", ".join(
        f"{ui.safe_markdown(o)} (latest: {latest.get(o, 'none')})" for o in behind) + ". Its figures and comparison are too low until you import the rest.")

st.page_link("views/insights.py", label="See what stands out in your data", icon=":material/lightbulb:")
for scope in ([db.ALL_OUTLETS] if len(outlets) > 1 else []) + outlets:
    now, before = metrics.home_summary(path, scope, end)
    with st.container(border=True):
        st.subheader(ui.safe_markdown(scope))
        columns = st.columns(4)
        columns[0].metric("Revenue", ui.rupees(now["revenue"]), metrics.change_text(now["revenue"], before["revenue"]))
        columns[1].metric("Orders", f"{now['orders']:,}" if now["orders"] else "–", metrics.change_text(now["orders"], before["orders"]))
        columns[2].metric("Waste", ui.rupees(now["waste"]), metrics.change_text(now["waste"], before["waste"]), delta_color="inverse")
        columns[3].metric("Average rating", f"{now['rating']:.2f}" if now["rating"] else "–",
                          metrics.change_text(now["rating"], before["rating"], absolute=True), help=f"{now['reviews']} reviews in these 7 days")
        if now["unpriced_waste"]:
            st.caption(f"{now['unpriced_waste']} waste entries have no cost yet. Add item costs on the Wastage page.")

st.subheader("Daily revenue, last 4 weeks")
daily = metrics.daily_revenue(path, end - timedelta(days=27), end)
if daily["revenue"].notna().any():
    ui.show_chart(ui.line_chart(daily, "date", "revenue", "outlet", ui.outlet_colors(db.outlets(path)), money=True), "daily")
else:
    st.info("The imported files have no sales amounts, so revenue cannot be shown.")

st.subheader("Top items, last 7 days")
for column, outlet in zip(st.columns(len(outlets)), outlets):
    with column:
        st.markdown(f"**{ui.safe_markdown(outlet)}**")
        top = metrics.top_items(path, outlet, start, end)
        if top.empty:
            st.caption("No sales in this period.")
        else:
            st.dataframe(top, hide_index=True, width="stretch", column_config={
                "item": "Item", "units": st.column_config.NumberColumn("Units sold", format="localized"),
                "revenue": st.column_config.NumberColumn("Revenue", format="₹%.0f")})
