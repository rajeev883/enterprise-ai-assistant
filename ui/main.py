"""The UI's entry point. `python -m app.start` runs it with the login settings."""

import streamlit as st

from app import admin, chat, front, login, memory, status, tasks, uploads

st.set_page_config(page_title="Company assistant", page_icon="assets/icon.svg")
front.style()

if login.enter():
    pages = [
        st.Page(chat.page, title="Chat", icon=":material/forum:", url_path="chat", default=True),
        st.Page(uploads.page, title="Your PDF", icon=":material/upload_file:", url_path="your-pdf"),
    ]
    if not login.is_guest():
        pages += [
            st.Page(tasks.page, title="Tasks", icon=":material/checklist:", url_path="tasks"),
            st.Page(memory.page, title="Memory", icon=":material/psychology:", url_path="memory"),
        ]
    if login.is_admin():
        icon = ":material/monitoring:"
        pages.append(st.Page(status.page, title="Status", icon=icon, url_path="status"))
        icon = ":material/admin_panel_settings:"
        pages.append(st.Page(admin.page, title="Admin", icon=icon, url_path="admin"))
    st.navigation(pages).run()
