import streamlit as st

from outlet_insights import db, insights, ui

settings, path = ui.current()
st.title("Insights")


@st.cache_data(show_spinner="Going through your data...", max_entries=4)
def analysed(path_text: str, data_fingerprint: str):
    return insights.analyse(path_text)


fingerprint = insights.fingerprint(path)
analysis = analysed(str(path), fingerprint)
if analysis is None:
    ui.no_sales_message()
    st.stop()
st.caption(f"Sales from {analysis.start:%d %b %Y} to {analysis.end:%d %b %Y}. The app calculates every figure. "
           "The AI chooses what to do first and suggests the actions.")
colors = ui.outlet_colors(db.outlets(path))
by_key = {f.key: f for f in analysis.findings}


def ask_button(finding, place: str) -> None:
    if finding.question and st.button("Ask about this", key=f"{place}-{finding.key}", icon=":material/chat:", type="tertiary"):
        st.session_state["ask_next"] = finding.question
        st.switch_page("views/ask.py")


def show_chart(finding, place: str) -> None:
    c = finding.chart
    if not c:
        return
    if c["type"] == "line":
        figure = ui.line_chart(c["data"], c["x"], c["y"], c["color"], colors, c["money"], height=260)
    else:
        chosen = {"Before": "#b9b1aa", "Now": ui.SERIES[0]} if c["color"] == "period" else colors
        figure = ui.bar_chart(c["data"], c["x"], c["y"], c["color"], chosen, c["money"], horizontal=c["type"] == "hbar", height=260)
    ui.show_chart(figure, f"{place}-chart-{finding.key}")


top = st.container()  # filled last, so the findings below are visible while the model writes
for area, heading in insights.AREAS.items():
    rows = [f for f in analysis.findings if f.area == area]
    if not rows:
        continue
    st.subheader(heading)
    for finding in rows:
        with st.expander(f"**{ui.safe_markdown(finding.title)}**"):
            st.write(ui.safe_markdown(finding.detail))
            show_chart(finding, "all")
            st.caption(f"Usual next step: {finding.action}")
            ask_button(finding, "all")
if analysis.gaps:
    st.subheader("What the data cannot show yet")
    st.markdown("\n".join(f"- {gap}" for gap in analysis.gaps))

with top:
    problem = ui.model_problem(settings)
    briefing = insights.load_briefing(path)
    failed_before = st.session_state.get("briefing_failed") == fingerprint
    again = briefing is not None and not problem and st.session_state.pop("rewrite_briefing", False)
    if analysis.findings and not problem and (again or (briefing is None and not failed_before)):
        with st.spinner("The AI is choosing what matters most..."):
            written = insights.write_briefing(analysis, ui.ready_client(settings))
        if written.method == "ai":
            insights.save_briefing(path, written)
            briefing = written
        else:
            st.session_state["briefing_failed"] = fingerprint
    if briefing is None:
        briefing = insights.standard_briefing(analysis)
    if problem and analysis.findings:
        ui.show_model_problem(problem, "The findings below are complete. Only the AI's choice of priorities is missing, so fixed rules chose them.")
    elif briefing.method != "ai" and analysis.findings:
        st.info("The AI gave no usable answer, so fixed rules chose the priorities.")

    with st.container(border=True):
        st.markdown("#### Start here" if briefing.actions else "#### No clear changes or patterns yet")
        for number, (key, action) in enumerate(briefing.actions.items(), start=1):
            if key not in by_key:
                continue
            finding = by_key[key]
            st.markdown(f"**{number}. {ui.safe_markdown(finding.title)}**")
            st.write(ui.safe_markdown(finding.detail))
            st.markdown(f":material/arrow_forward: **{'Usual next step' if action == finding.action else 'AI suggestion'}:** {ui.safe_markdown(action)}")
            ask_button(finding, "top")
        columns = st.columns([1, 1, 2])
        columns[0].download_button("Download", insights.as_markdown(analysis, briefing), f"insights-{analysis.end}.md", "text/markdown",
                                   icon=":material/download:", on_click="ignore", width="stretch")
        if briefing.method == "ai" and not problem and columns[1].button("Write again", icon=":material/refresh:", width="stretch"):
            st.session_state["rewrite_briefing"] = True
            st.rerun()
