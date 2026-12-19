from dataclasses import replace
from datetime import date

import streamlit as st

from outlet_insights import db, demo, ui
from outlet_insights.config import save_settings
from outlet_insights.llm import LLMError, OllamaClient

settings, path = ui.current()
st.title("Settings")
if message := st.session_state.pop("settings_message", None):
    st.success(message)


def finish(message: str) -> None:
    st.session_state["settings_message"] = message
    st.rerun()


st.subheader("Data")
wants_demo = st.toggle("Demo mode", settings.demo_mode, help="Shows invented figures. Your own data stays in a separate file and is not touched.")
if wants_demo != settings.demo_mode:
    save_settings(replace(settings, demo_mode=wants_demo))
    finish("Demo mode is on." if wants_demo else "Now showing your own data.")
if settings.demo_mode and st.button("Build fresh demo data", help="Replaces only the demo data."):
    demo.build_demo(path)
    finish("Fresh demo data is ready.")

with st.form("outlet_names"):
    st.markdown("**Outlet names**" + (" (demo data)" if settings.demo_mode else ""))
    columns = st.columns(2)
    names = [columns[i % 2].text_input(f"Outlet {i + 1}", name) for i, name in enumerate(db.outlets(path))]
    if st.form_submit_button("Save names"):
        try:
            db.rename_outlets(path, names)
        except ValueError as exc:
            st.error(str(exc))
        else:
            finish("Outlet names saved.")

unused = db.unused_outlets(path)
columns = st.columns(2, vertical_alignment="bottom")
with columns[0].form("add_outlet", clear_on_submit=True):
    new_name = st.text_input("Add another outlet")
    if st.form_submit_button("Add"):
        try:
            db.add_outlet(path, new_name)
        except ValueError as exc:
            st.error(str(exc))
        else:
            finish("Outlet added.")
if unused and len(db.outlets(path)) > 1:
    with columns[1].form("remove_outlet"):
        old_name = st.selectbox("Remove an outlet without data", unused)
        if st.form_submit_button("Remove"):
            db.remove_outlet(path, old_name)
            finish("Outlet removed.")

st.subheader("AI model")
client = OllamaClient(settings)
try:
    installed = client.models()
except LLMError as exc:
    installed = []
    st.warning(f"{exc} The rest of the app works without it.", icon=":material/power_off:")
with st.form("model"):
    options = list(dict.fromkeys([settings.model, *installed, "qwen3:8b", "qwen2.5:7b"]))
    model = st.selectbox("Model", options, accept_new_options=True, help="Type any model name from ollama.com. It must be installed on this laptop.")
    columns = st.columns(2)
    url = columns[0].text_input("Ollama address", settings.ollama_url, help="Only addresses on this laptop are accepted, so your data stays here.")
    timeout = columns[1].number_input("Time limit per answer (seconds)", 20, 900, settings.timeout_seconds, step=10)
    if st.form_submit_button("Save"):
        try:
            save_settings(replace(settings, model=(model or settings.model).strip(), ollama_url=url.strip(), timeout_seconds=int(timeout)))
        except ValueError as exc:
            st.error(str(exc))
        else:
            finish("Model settings saved.")
if installed and settings.model not in installed and f"{settings.model}:latest" not in installed:
    st.warning(f"'{settings.model}' is not installed yet. Run this in a terminal:")
    st.code(f"ollama pull {settings.model}", language="bash")
if st.button("Test the model"):
    with st.spinner("Waiting for the model..."):
        try:
            reply = client.chat([{"role": "user", "content": "Reply with the single word: ready"}], max_tokens=20)
            st.success(f"The model works. It replied: {ui.safe_markdown(reply[:80])}")
        except LLMError as exc:
            st.error(str(exc))

st.subheader("Backup")
st.write("Download a copy regularly and keep it somewhere safe, such as a USB drive." + (" You are in demo mode, so this is the demo data." if settings.demo_mode else ""))
kind = "demo" if settings.demo_mode else "data"
st.download_button("Download backup", lambda: db.backup_bytes(path), f"outlet-insights-{kind}-{date.today()}.db", "application/octet-stream",
                   icon=":material/download:", on_click="ignore")
with st.expander("Restore from a backup"):
    upload = st.file_uploader("Backup file (.db)", type=["db"])
    st.caption("This replaces the data shown now. A safety copy of it is kept in the app's data folder.")
    if upload and st.button("Replace current data with this backup", type="primary"):
        try:
            safety = db.restore_backup(path, upload.getvalue())
        except ValueError as exc:
            st.error(str(exc))
        else:
            finish(f"Backup restored. The previous data was kept as {safety.name}.")
