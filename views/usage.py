from datetime import date

import pandas as pd
import streamlit as st

from outlet_insights import db, metrics, ui, wastage

settings, path = ui.current()
st.title("Usage metrics")
if settings.demo_mode:
    st.warning("These are invented demo figures. Switch demo mode off before quoting any number.", icon=":material/science:")

started = date.fromisoformat(db.get_meta(path, "started_on") or date.today().isoformat())
usage = metrics.usage_summary(path)
columns = st.columns([1.3, 1, 1, 1, 1])
columns[0].metric("Using the tool since", f"{started:%d %b %Y}")
columns[1].metric("Questions asked", f"{usage['questions']:,}")
columns[2].metric("Answer success rate", ui.percent(usage["success_rate"]), help="Share of questions where a query ran and returned an answer. It does not prove the answer was right.")
columns[3].metric("Thumbs-up rate", ui.percent(usage["thumbs_up_rate"]), help=f"Out of {usage['rated']} rated answers")
columns[4].metric("Average response time", f"{usage['average_ms'] / 1000:.1f} s" if usage["average_ms"] else "–")

st.subheader("Questions asked per week")
weekly = metrics.questions_per_week(path)
if weekly.empty:
    st.info("No questions have been asked yet.")
else:
    weekly["week"] = weekly["week"].dt.strftime("%d %b")
    ui.show_chart(ui.bar_chart(weekly, "week", "questions", horizontal=False, height=260), "questions")

st.subheader("Waste per week")
waste = wastage.weekly_waste(db.query(path, "SELECT date, quantity, waste_value FROM wastage"))
if waste.empty:
    st.info("No wastage has been recorded yet. Import past registers to get a 'before' period.")
else:
    figure = ui.line_chart(waste, "week", "waste_value", money=True)
    if waste["week"].min() <= pd.Timestamp(started) <= waste["week"].max() + pd.Timedelta(days=6):
        when = pd.Timestamp(started).isoformat()
        figure.add_shape(type="line", x0=when, x1=when, y0=0, y1=1, yref="paper", line=dict(color=ui.MUTED, dash="dot", width=1.5))
        figure.add_annotation(x=when, y=1, yref="paper", yanchor="bottom", text="Started using the tool", showarrow=False, font_color=ui.MUTED)
        figure.update_layout(margin_t=28)
    ui.show_chart(figure, "waste")
    st.caption("Weeks run Monday to Sunday. The first and last week may be incomplete.")
    compare = metrics.waste_before_after(path, started)
    if compare:
        columns = st.columns(2)
        columns[0].metric("Waste per logged day, before", ui.rupees(compare["before"]), help=f"{compare['days_before']} days")
        columns[1].metric("Waste per logged day, after", ui.rupees(compare["after"]), metrics.change_text(compare["after"], compare["before"]),
                          delta_color="inverse", help=f"{compare['days_after']} days")
        st.caption("This compares two periods and does not prove the tool caused the change. Seasons, sales volume and how carefully waste was logged also matter.")
    else:
        st.info("A before/after comparison needs wastage from both before and after the start date. Import your old registers to add the 'before' period.")

with st.expander("Change the start date"):
    new_date = st.date_input("Date you started using the tool", started, max_value=date.today(), format="DD/MM/YYYY")
    if st.button("Save date") and new_date:
        db.set_meta(path, "started_on", new_date.isoformat())
        st.rerun()

with st.expander("Question log"):
    log = db.query(path, "SELECT asked_at, question, success, feedback, response_ms, model, retried, answer, error, sql FROM usage_log ORDER BY log_id DESC LIMIT 1000")
    log["success"] = log["success"].map({1: "yes", 0: "no"})
    log["retried"] = log["retried"].map({1: "yes", 0: "no"})
    log["feedback"] = log["feedback"].map({1: "up", 0: "down"})
    st.dataframe(log, hide_index=True, width="stretch")
    st.download_button("Download log", log.to_csv(index=False).encode("utf-8-sig"), "question-log.csv", "text/csv", on_click="ignore")
