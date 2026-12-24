"""The tasks page: every task of the agents, also after the browser was closed."""

from typing import Literal

import streamlit as st

from app import services
from app.run_view import show_run
from app.services import Problem
from app.text import day, plain, shorten, show_problem

_STATUS = {
    "queued": ("Waiting to start", "gray"),
    "running": ("Working", "blue"),
    "waiting": ("Needs you", "orange"),
    "completed": ("Done", "green"),
    "rejected": ("Rejected", "gray"),
    "stopped": ("Stopped", "red"),
    "failed": ("Failed", "red"),
}
_ROWS = 5  # more than these scroll


def page() -> None:
    st.title("Tasks")
    try:
        runs = {run["id"]: run for run in services.recent_runs()}
    except Problem as problem:
        show_problem(problem)
        return
    if not runs:
        st.markdown("There are no tasks yet. Give the agents one on the Chat page.")
        return

    def label(run_id: str) -> str:
        run = runs[run_id]
        status, color = _STATUS[run["status"]]
        text = plain(shorten(run["input"]))
        return f":{color}-badge[{status}] {text} :gray[{day(run['created_at'])}]"

    waiting = [id_ for id_, run in runs.items() if run["status"] == "waiting"]
    current = st.session_state.get("task")
    if current not in runs:
        current = waiting[0] if waiting else next(iter(runs))
    with st.container(
        key="task-list", gap="xxsmall", height=250 if len(runs) > _ROWS else "content"
    ):
        for id_ in runs:
            kind: Literal["secondary", "tertiary"] = "secondary" if id_ == current else "tertiary"
            if st.button(label(id_), key=f"open-{id_}", type=kind, width="stretch"):
                st.session_state["task"] = id_
                st.rerun()
    st.session_state["task"] = current
    chosen = str(current)
    st.divider()
    st.markdown(f"**You asked:** {plain(runs[chosen]['input'])}")
    show_run(chosen)
    with st.expander(
        "Everything that was recorded", icon=":material/receipt_long:", type="compact"
    ):
        try:
            st.json(services.run(chosen)["steps"], expanded=1)
        except Problem as problem:
            show_problem(problem)
