"""The UI's entry point: `streamlit run main.py`."""

import streamlit as st

from app import admin, chat, memory, tasks

st.set_page_config(page_title="Company assistant", page_icon=":material/forum:")

PAGES = [
    st.Page(chat.page, title="Chat", icon=":material/forum:", url_path="chat", default=True),
    st.Page(tasks.page, title="Tasks", icon=":material/checklist:", url_path="tasks"),
    st.Page(memory.page, title="Memory", icon=":material/psychology:", url_path="memory"),
    st.Page(admin.page, title="Admin", icon=":material/admin_panel_settings:", url_path="admin"),
]
st.navigation(PAGES).run()
