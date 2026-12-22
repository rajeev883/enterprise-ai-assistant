"""The tasks page: every task of the agents, also after the browser was closed."""

import streamlit as st

from app import services
from app.run_view import show_run
from app.services import Problem
from app.text import day, plain, shorten, show_problem

_STATUS = {
    "queued": "Waiting to start",
    "running": "Working",
    "waiting": "Needs you",
    "completed": "Done",
    "rejected": "Rejected",
    "stopped": "Stopped",
    "failed": "Failed",
}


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
        return f"{_STATUS[run['status']]}: {shorten(run['input'])} ({day(run['created_at'])})"

    waiting = [id_ for id_, run in runs.items() if run["status"] == "waiting"]
    current = st.session_state.get("task")
    if current not in runs:
        current = waiting[0] if waiting else next(iter(runs))
    # Without a key, the box is made anew when a label changes. With one, it would go on
    # showing a task's old status.
    chosen = st.selectbox("Task", list(runs), index=list(runs).index(current), format_func=label)
    st.session_state["task"] = chosen
    st.markdown(f"**You asked:** {plain(runs[chosen]['input'])}")
    show_run(chosen)
    with st.expander("Everything that was recorded", icon=":material/receipt_long:"):
        try:
            st.json(services.run(chosen)["steps"], expanded=1)
        except Problem as problem:
            show_problem(problem)
