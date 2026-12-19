import streamlit as st

from outlet_insights import ask, db, metrics, ui

settings, path = ui.current()
st.title("Ask your data")
st.caption("Ask about sales, wastage or reviews in plain English. Questions are answered on this laptop.")

if metrics.latest_day(path) is None:
    ui.no_sales_message()
    st.stop()

problem = ui.model_problem(settings)
if problem:
    ui.show_model_problem(problem, "Questions need the model. All other pages work without it.")

outlets = db.outlets(path)
clicked = None
with st.expander("Example questions", expanded="answer" not in st.session_state):
    columns = st.columns(2)
    for number, example in enumerate(ask.example_questions(outlets)):
        if columns[number % 2].button(example, key=f"example{number}", width="stretch", disabled=bool(problem)):
            clicked = example

with st.form("question_form", border=False):
    typed = st.text_input("Your question", max_chars=500, placeholder="Which items sold less on weekdays this month than last month?")
    submitted = st.form_submit_button("Ask", type="primary", disabled=bool(problem))

question = st.session_state.pop("ask_next", None) or clicked or (typed.strip() if submitted else "")
if submitted and not question:
    st.info("Please type a question first.")
if question and not problem:
    with st.spinner("Thinking. The first question after starting Ollama takes longer..."):
        st.session_state["answer"] = (str(path), ask.ask(path, question, ui.ready_client(settings)))

stored = st.session_state.get("answer")
if not stored or stored[0] != str(path):  # never show a real-data answer in demo mode
    st.stop()
answer = stored[1]


def record_feedback() -> None:
    value = st.session_state.get(f"feedback{answer.log_id}")
    ask.save_feedback(path, answer.log_id, None if value is None else bool(value))


with st.container(border=True):
    st.markdown(f"**{ui.safe_markdown(answer.question)}**")
    if answer.error:
        st.error(answer.error)
    else:
        st.markdown(f"#### {ui.safe_markdown(answer.text)}")
        if answer.note:
            st.warning(f"This answer may not match your question. {answer.note}")
        if answer.caveat:
            st.info(answer.caveat)
        plan = ask.chart_plan(answer.table)
        if plan:
            measure = plan["y"] if isinstance(plan["y"], str) else plan["y"][0]
            money = ask.is_money(measure)
            colors = ui.outlet_colors(outlets) if plan["color"] == "outlet" else None
            if plan["type"] == "line":
                figure = ui.line_chart(answer.table, plan["x"], plan["y"], plan["color"], colors, money)
            else:
                across = plan["x"] == "hour"
                shown = answer.table if across else answer.table.head(20)
                figure = ui.bar_chart(shown, plan["x"], plan["y"], plan["color"], colors, money, horizontal=not across)
                if len(answer.table) > len(shown):
                    st.caption("The chart shows the first 20 rows.")
            ui.show_chart(figure, "answer_chart")
        if not answer.table.empty:
            st.dataframe(answer.table, hide_index=True, width="stretch")
        if answer.truncated:
            st.caption("Only the first 1,000 rows are shown.")
    if answer.sql:
        with st.expander("How this was calculated (SQL)"):
            st.code(answer.sql, language="sql", wrap_lines=True)
            if answer.retried:
                st.caption("The first query failed or looked wrong, so the model was asked to correct it once.")
    left, right = st.columns([1, 4])
    with left:
        st.feedback("thumbs", key=f"feedback{answer.log_id}", on_change=record_feedback)
    right.caption(f"Answered in {answer.response_ms / 1000:.1f} s. Was this answer right? Your rating feeds the Usage metrics page. "
                  "The model can misread a question, so check the SQL before an important decision.")
