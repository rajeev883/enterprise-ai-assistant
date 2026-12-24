"""The memory page: what the assistant remembers about the user."""

from collections.abc import Callable
from functools import partial

import streamlit as st

from app import services
from app.services import Problem
from app.text import plain, show_problem


def page() -> None:
    st.title("Memory")
    st.markdown("What the assistant remembers about you and uses in later tasks.")
    try:
        memory = services.memory()
    except Problem as problem:
        show_problem(problem)
        return

    st.subheader("Preferences")
    if not memory["preferences"]:
        st.caption("None yet. In a task, say something like “I like short emails”.")
    for key, value in memory["preferences"].items():
        name = plain(key.replace("_", " ").capitalize())
        _item(f"**{name}:** {plain(value)}", key, partial(services.forget_preference, key))

    st.subheader("Earlier tasks")
    if not memory["notes"]:
        st.caption("None yet. Each finished task leaves a short note here.")
    for note in reversed(memory["notes"]):
        _item(plain(note["text"]), note["id"], partial(services.forget_note, note["id"]))


def _item(text: str, key: str, forget: Callable[[], None]) -> None:
    with st.container(border=True, horizontal=True, vertical_alignment="center", wrap=False):
        st.markdown(text, width="stretch")
        if st.button("Delete", icon=":material/delete:", type="tertiary", key=f"forget-{key}"):
            try:
                forget()
            except Problem as problem:
                if problem.status != 404:  # gone already is what was asked for
                    show_problem(problem)
                    return
            st.rerun()
