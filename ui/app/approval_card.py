"""The card where a person approves, edits or rejects what the agents want to do."""

from collections.abc import Callable
from typing import Any

import streamlit as st

from app import services
from app.services import Problem
from app.text import plain, show_problem

Args = dict[str, Any]

# What to ask, and what the button that agrees says.
_WORDS = {
    "send_email": ("Send this email?", "Approve and send"),
    "create_ticket": ("Open this ticket?", "Approve and open"),
    "update_record": ("Change this ticket?", "Approve and change"),
    "use_draft": ("Use this draft?", "Use this draft"),
}
_CHOICES = {
    ("create_ticket", "priority"): ("low", "normal", "high"),
    ("update_record", "field"): ("status", "priority"),
    ("update_record", "value"): ("open", "pending", "closed", "low", "normal", "high"),
}
# Postgres doesn't keep the order of the fields.
_ORDER = ("to", "subject", "title", "record_id", "field", "value", "body", "description")
_LONG = frozenset({"body", "description"})


def show_approval(approval: dict[str, Any]) -> None:
    id_, action = approval["id"], approval["action"]
    args = dict(sorted(approval["args"].items(), key=lambda item: _position(item[0])))
    with st.container(border=True, key=f"approval-{id_}"):
        if action == "ask_human":
            _question(id_, args)
            return
        title, agree = _WORDS.get(action, (f"Allow {plain(action)}?", "Approve"))
        st.markdown(f"#### {title}")
        if approval["reason"]:
            st.warning(plain(approval["reason"]), icon=":material/warning:")
        if st.session_state.get(f"editing-{id_}"):
            _edit(id_, action, args)
        else:
            _review(id_, args, agree)


def _review(id_: str, args: Args, agree: str) -> None:
    for name, value in args.items():
        with st.container(gap=None):
            st.caption(_label(name))
            # Exactly what will be sent, with no formatting that could hide a part of it.
            st.text(str(value))
    with st.container(horizontal=True):
        if st.button(agree, type="primary", icon=":material/check:", key=f"approve-{id_}"):
            _send(lambda: services.decide(id_, "approve"))
        if st.button("Edit", icon=":material/edit:", key=f"edit-{id_}"):
            st.session_state[f"editing-{id_}"] = True
            st.rerun()
        with st.popover("Reject", icon=":material/close:"):
            note = st.text_input("Why? (optional)", max_chars=1000, key=f"note-{id_}")
            if st.button("Reject", type="primary", key=f"reject-{id_}"):
                _send(lambda: services.decide(id_, "reject", note=note))


def _edit(id_: str, action: str, args: Args) -> None:
    with st.form(f"form-{id_}", border=False):
        edited = {name: _field(id_, action, name, value) for name, value in args.items()}
        with st.container(horizontal=True):
            save = st.form_submit_button("Approve with my changes", type="primary")
            cancel = st.form_submit_button("Cancel")
    if cancel:
        st.session_state.pop(f"editing-{id_}")
        st.rerun()
    if save:
        changed = {name: value for name, value in edited.items() if value != args[name]}
        _send(lambda: services.decide(id_, "edit" if changed else "approve", changed or None))


def _field(id_: str, action: str, name: str, value: Any) -> Any:
    label, key = _label(name), f"field-{id_}-{name}"
    if choices := _CHOICES.get((action, name)):
        return st.selectbox(label, choices, index=choices.index(value), key=key)
    if isinstance(value, int):
        return int(st.number_input(label, value=value, min_value=1, key=key))
    if name in _LONG:
        return st.text_area(label, value, height=240, max_chars=10_000, key=key)
    return st.text_input(label, value, max_chars=200, key=key)


def _question(id_: str, args: Args) -> None:
    st.markdown("#### The assistant has a question")
    st.markdown(plain(args["question"]))
    with st.form(f"form-{id_}", border=False):
        answer = st.text_area("Your answer", max_chars=2000, key=f"answer-{id_}")
        with st.container(horizontal=True):
            send = st.form_submit_button("Send answer", type="primary")
            stop = st.form_submit_button("Stop this task")
    if stop:
        _send(lambda: services.decide(id_, "reject"))
    if send:
        if answer.strip():
            _send(lambda: services.decide(id_, "edit", {"answer": answer.strip()}))
        else:
            st.error("Please write an answer first.")


def _send(decide: Callable[[], None]) -> None:
    try:
        decide()
    except Problem as problem:
        if problem.status != 409:
            show_problem(problem)
            return
        st.toast("This was already decided.")
    st.rerun()


def _position(name: str) -> int:
    return _ORDER.index(name) if name in _ORDER else len(_ORDER)


def _label(name: str) -> str:
    return "Ticket number" if name == "record_id" else name.replace("_", " ").capitalize()
