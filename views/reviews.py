from datetime import date, timedelta

import streamlit as st

from outlet_insights import db, reviews, ui
from outlet_insights.config import REVIEW_SOURCES
from outlet_insights.llm import LLMError

settings, path = ui.current()
outlets = db.outlets(path)
st.title("Customer reviews")
problem = ui.model_problem(settings)
pending = reviews.pending_count(path)
# A fixed slot: without it, the tabs below move and show twice while a report is being written.
with st.container():
    if message := st.session_state.pop("review_message", None):
        st.success(message)

    if pending:
        with st.container(border=True):
            st.markdown(f"**{pending} reviews are waiting to be sorted into themes.** Each review is processed only once.")
            if problem:
                ui.show_model_problem(problem, "You can wait until it runs, or sort the reviews by keywords now. Keywords are less accurate, "
                                               "and these reviews will not be processed again later.")
            if st.button("Sort by keywords" if problem else "Analyse with AI", type="secondary" if problem else "primary"):
                bar = st.progress(0.0, "Starting...")
                try:
                    counts = reviews.analyze_pending(path, ui.ready_client(settings) if not problem else None,
                                                     lambda done, total: bar.progress(done / total, f"{done} of {total}"))
                except LLMError as exc:
                    st.error(f"Stopped early: {exc} Reviews finished so far are saved. Start again to continue.")
                else:
                    parts = ", ".join(f"{n} {label}" for label, n in counts.items())
                    st.session_state["review_message"] = f"Done: {parts}."
                    st.rerun()

report_tab, add_tab, list_tab = st.tabs(["Weekly report", "Add a review", "All reviews"])

with report_tab:
    newest = db.query(path, "SELECT MAX(date) d FROM reviews")["d"][0]
    if newest is None:
        st.info("No reviews yet. Paste one under 'Add a review', or import a CSV or Excel file on the Import data page.")
    else:
        columns = st.columns([2, 2, 2], vertical_alignment="bottom")
        outlet = columns[0].selectbox("Outlet", outlets)
        latest_week = reviews.week_start(date.fromisoformat(newest))
        weeks = [latest_week - timedelta(days=7 * i) for i in range(26)]
        start = columns[1].selectbox("Week", weeks, format_func=lambda d: f"{d:%d %b} to {d + timedelta(days=6):%d %b %Y}")
        saved = reviews.saved_report(path, outlet, start)
        if columns[2].button("Write again" if saved else "Create report", type="secondary" if saved else "primary", width="stretch"):
            with st.spinner("Writing the report..."):
                reviews.create_report(path, outlet, start, ui.ready_client(settings))
            st.rerun()
        if saved:
            st.caption(f"Created {saved['created_at']}. Choose 'Write again' after adding more reviews.")
            with st.container(border=True):
                st.markdown(saved["markdown"])
            st.download_button("Download report", saved["markdown"].encode(), f"reviews-{outlet}-{start}.md".replace(" ", "-"), "text/markdown",
                               icon=":material/download:", on_click="ignore")
        else:
            summary = reviews.week_summary(path, outlet, start)
            st.info(f"{summary['count']} reviews in this week. Create the report to see themes, quotes and suggested actions."
                    + ("" if not problem else " Without the AI model, the report uses standard suggestions."))

with add_tab:
    with st.form("review_form", clear_on_submit=True):
        columns = st.columns(4)
        day = columns[0].date_input("Date", date.today(), max_value=date.today(), format="DD/MM/YYYY")
        review_outlet = columns[1].selectbox("Outlet", outlets)
        source = columns[2].selectbox("Source", REVIEW_SOURCES)
        rating = columns[3].number_input("Rating (1 to 5)", 1.0, 5.0, 5.0, 0.5)
        text = st.text_area("Review text", max_chars=4000, help="Leave out customer names and phone numbers.")
        if st.form_submit_button("Save review", type="primary"):
            if reviews.add_review(path, day, review_outlet, source, rating, text):
                st.session_state["review_message"] = "Review saved."
                st.rerun()
            st.warning("This exact review is already saved.")

with list_tab:
    listing = db.query(path, """
        SELECT r.date, r.outlet, r.source, r.rating, r.review_text,
               GROUP_CONCAT(t.theme || ' (' || t.sentiment || ')', ', ') AS themes, r.analysis_method AS sorted_by
        FROM reviews r LEFT JOIN review_themes t ON t.review_id = r.review_id
        GROUP BY r.review_id ORDER BY r.date DESC, r.review_id DESC LIMIT 1000""")
    st.dataframe(listing, hide_index=True, width="stretch", column_config={
        "review_text": st.column_config.TextColumn("review", width="large"), "themes": st.column_config.TextColumn(width="large")})
