"""Outlet Insights. Start with run_windows.bat or run_mac_linux.sh, or: streamlit run app.py"""

import streamlit as st

from outlet_insights import ui

st.set_page_config(page_title="Outlet Insights", page_icon=":material/local_cafe:", layout="wide")

page = st.navigation({
    "Outlets": [
        st.Page("views/home.py", title="Home", icon=":material/home:", default=True),
        st.Page("views/insights.py", title="Insights", icon=":material/lightbulb:"),
        st.Page("views/ask.py", title="Ask your data", icon=":material/chat:"),
        st.Page("views/forecast.py", title="Demand forecast", icon=":material/trending_up:"),
        st.Page("views/wastage.py", title="Wastage", icon=":material/delete:"),
        st.Page("views/reviews.py", title="Customer reviews", icon=":material/reviews:"),
    ],
    "Manage": [
        st.Page("views/import_data.py", title="Import data", icon=":material/upload_file:"),
        st.Page("views/usage.py", title="Usage metrics", icon=":material/monitoring:"),
        st.Page("views/settings.py", title="Settings", icon=":material/settings:"),
    ],
})
settings, _ = ui.current()
ui.sidebar_status(settings)
page.run()
