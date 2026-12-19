from datetime import date, timedelta

import streamlit as st

from outlet_insights import db, ui, wastage
from outlet_insights.config import WASTE_REASONS

_, path = ui.current()
outlets = db.outlets(path)
st.title("Wastage")
log_tab, dashboard_tab, items_tab = st.tabs(["Log waste", "Dashboard", "Items and costs"])

with log_tab:
    if message := st.session_state.pop("waste_message", None):
        st.success(message)
    known = db.query(path, "SELECT item FROM items ORDER BY is_perishable DESC, item")["item"].tolist()
    with st.form("waste_form"):
        columns = st.columns(3)
        day = columns[0].date_input("Date", date.today(), max_value=date.today(), format="DD/MM/YYYY")
        outlet = columns[1].selectbox("Outlet", outlets)
        item = columns[2].selectbox("Item", known, index=None, accept_new_options=True, placeholder="Choose, or type a new item")
        columns = st.columns(3)
        quantity = columns[0].number_input("Quantity", min_value=0.0, value=1.0, step=1.0, format="%g")
        reason = columns[1].selectbox("Reason", WASTE_REASONS, index=WASTE_REASONS.index("unsold at closing"))
        logged_by = columns[2].text_input("Logged by", st.session_state.get("logged_by", ""))
        if st.form_submit_button("Save entry", type="primary"):
            try:
                wastage.log_waste(path, day, outlet, item or "", quantity, reason, logged_by)
            except ValueError as exc:
                st.error(str(exc))
            else:
                st.session_state["logged_by"] = logged_by
                st.session_state["waste_message"] = f"Saved: {quantity:g} x {ui.safe_markdown(item)} at {ui.safe_markdown(outlet)}."
                st.rerun()
    recent = db.query(path, "SELECT wastage_id, date, outlet, item, quantity, reason, waste_value, logged_by FROM wastage ORDER BY wastage_id DESC LIMIT 10")
    if not recent.empty:
        st.markdown("**Latest entries**")
        chosen = st.dataframe(recent, hide_index=True, width="stretch", on_select="rerun", selection_mode="single-row", key="recent_waste",
                              column_order=["date", "outlet", "item", "quantity", "reason", "waste_value", "logged_by"],
                              column_config={"waste_value": st.column_config.NumberColumn("value", format="₹%.0f")})
        rows = [r for r in chosen.selection.rows if r < len(recent)]
        if rows and st.button("Delete selected entry", icon=":material/delete:"):
            wastage.delete_waste(path, int(recent.iloc[rows[0]]["wastage_id"]))
            st.session_state["waste_message"] = "Entry deleted."
            st.rerun()
        st.caption("To correct a mistake, select the row, delete it and enter it again. To import a past register, use Import data.")

with dashboard_tab:
    newest = db.query(path, "SELECT MAX(date) d FROM wastage")["d"][0]
    if newest is None:
        st.info("No wastage has been recorded yet. Log the first entry, or import a past register.")
    else:
        end_default = date.fromisoformat(newest)
        columns = st.columns(2)
        period = columns[0].date_input("Period", (end_default - timedelta(days=55), end_default), format="DD/MM/YYYY")
        scope = columns[1].selectbox("Outlet", [db.ALL_OUTLETS, *outlets], key="waste_scope")
        if len(period) != 2:
            st.info("Please choose an end date.")
        else:
            waste = wastage.load_waste(path, *period, scope)
            if waste.empty:
                st.info("No wastage in this period.")
            else:
                days = (period[1] - period[0]).days + 1
                columns = st.columns(3)
                columns[0].metric("Waste value", ui.rupees(waste["waste_value"].sum()))
                columns[1].metric("Units wasted", f"{waste['quantity'].sum():,.0f}")
                columns[2].metric("Average per day", ui.rupees(waste["waste_value"].sum() / days))
                unpriced = int(waste["waste_value"].isna().sum())
                if unpriced:
                    st.warning(f"{unpriced} entries have no cost, so the rupee figures are too low. Add costs under 'Items and costs'.")
                in_rupees = st.segmented_control("Show", ["Rupees", "Units"], default="Rupees") != "Units"
                measure = "waste_value" if in_rupees else "units"
                colors = ui.outlet_colors(outlets)
                st.markdown("**Weekly trend**")
                ui.show_chart(ui.line_chart(wastage.weekly_waste(waste, "outlet"), "week", measure, "outlet", colors, in_rupees), "waste_week")
                st.caption("Weeks run Monday to Sunday. The first and last week may be incomplete.")
                by_item = wastage.summarise(waste, "item").sort_values(measure, ascending=False)
                left, right = st.columns(2)
                with left:
                    st.markdown("**By item** (top 12)")
                    ui.show_chart(ui.bar_chart(by_item.head(12), "item", measure, money=in_rupees), "waste_item")
                with right:
                    st.markdown("**By reason**")
                    ui.show_chart(ui.bar_chart(wastage.summarise(waste, "reason").sort_values(measure, ascending=False), "reason", measure, money=in_rupees), "waste_reason")
                    st.markdown("**By outlet**")
                    ui.show_chart(ui.bar_chart(wastage.summarise(waste, "outlet"), "outlet", measure, "outlet", colors, in_rupees), "waste_outlet")
                with st.expander("Table"):
                    st.dataframe(by_item, hide_index=True, width="stretch", column_config={
                        "item": "Item", "waste_value": st.column_config.NumberColumn("Value", format="₹%.0f"), "units": "Units"})

with items_tab:
    if message := st.session_state.pop("items_message", None):
        st.success(message)
    st.caption("Cost is what one unit costs you, not its selling price. Tick the items that cannot be kept for the next day.")
    items = db.query(path, "SELECT item, category, unit_cost, is_perishable FROM items ORDER BY item")
    items["is_perishable"] = items["is_perishable"].astype(bool)
    items["unit_cost"] = items["unit_cost"].astype(float)
    items["category"] = items["category"].astype("object")
    edited = st.data_editor(items, hide_index=True, width="stretch", disabled=["item"], key="items_editor", column_config={
        "item": "Item", "category": st.column_config.TextColumn("Category"),
        "unit_cost": st.column_config.NumberColumn("Cost per unit", min_value=0.0, format="₹%.2f"),
        "is_perishable": st.column_config.CheckboxColumn("Perishable")})
    reprice = st.checkbox("Also recalculate past waste with the new costs", help="Normally past entries keep the cost they were saved with.")
    if st.button("Save changes", type="primary", disabled=items.empty):
        changed = edited if reprice else edited[~(edited.fillna("").astype(str) == items.fillna("").astype(str)).all(axis=1)]
        wastage.save_items(path, changed, reprice)
        st.session_state["items_message"] = "Items saved."
        del st.session_state["items_editor"]
        st.rerun()
    with st.form("new_item", clear_on_submit=True):
        columns = st.columns([3, 2, 1], vertical_alignment="bottom")
        name = columns[0].text_input("Add an item")
        cost = columns[1].number_input("Cost per unit (₹)", min_value=0.0, value=None)
        if columns[2].form_submit_button("Add", width="stretch"):
            try:
                with db.connect(path) as conn:
                    stored = db.ensure_item(conn, name)
                    if cost is not None:
                        conn.execute("UPDATE items SET unit_cost = ? WHERE item = ?", (cost, stored))
            except ValueError as exc:
                st.error(str(exc))
            else:
                st.session_state["items_message"] = f"Added {ui.safe_markdown(stored)}."
                st.rerun()
