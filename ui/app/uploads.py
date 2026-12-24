"""The page for a person's own PDF: upload it, ask about it, delete it."""

from typing import Any

import streamlit as st

from app import guests, login, services
from app.chat import bubble, show_checked, stream
from app.services import Problem
from app.text import plain, show_problem

# For each PDF, a list of {"question": ...} with "answer" or "problem" once there is one.
Chat = list[dict[str, Any]]


def page() -> None:
    st.title("Your PDF")
    try:
        own = services.uploads()
    except Problem as problem:
        show_problem(problem)
        return
    files = own["files"]
    st.markdown("Upload a PDF, then ask questions about it. Each answer shows the page it is from.")
    _privacy(own)
    if len(files) < own["max_files"]:
        _uploader(own)
    if refused := st.session_state.get("pdf_problem"):
        show_problem(refused)
    if not files:
        return

    chosen = _choose(files)
    chats: dict[str, Chat] = st.session_state.setdefault("pdf_chats", {})
    chat = chats.setdefault(chosen["id"], [])
    for turn in chat:
        _show(turn)
    if chat and "problem" in chat[-1] and st.button("Try again", icon=":material/refresh:"):
        del chat[-1]["problem"]
        st.rerun()
    if chat and not chat[-1].keys() & {"answer", "problem"}:
        _answer(chosen["id"], chat[-1])
        st.rerun()

    left = _questions_left(own)
    with st.bottom:
        typed = st.chat_input(
            f"Ask about {chosen['name']}" if left else "No questions left for today",
            max_chars=2000,
            disabled=not left,
        )
        st.caption(f"Questions left today: {left}")
    if typed and typed.strip():
        chat.append({"question": typed.strip()})
        st.rerun()


def _questions_left(own: dict[str, Any]) -> int:
    left = int(own["questions_left"])
    if login.is_guest() and (of_guest := guests.left()) is not None:
        return min(left, of_guest)  # a guest's questions here and in the chat count together
    return left


def _privacy(own: dict[str, Any]) -> None:
    st.caption(
        f":material/lock: Other visitors can't see your PDF. Its text is deleted after "
        f"{own['hours']} hours, or when you press Delete, and the file itself is never saved. To "
        "answer a question, the matching passages go to an AI provider that doesn't train on "
        "them. Please don't upload anything secret."
    )
    if login.is_guest():
        st.caption(":material/info: As a guest, you lose your PDF when you reload the page.")


def _uploader(own: dict[str, Any]) -> None:
    left = own["uploads_left"]
    # A new key empties the box. Otherwise each click on the page would send the file again.
    number = st.session_state.setdefault("pdf_number", 0)
    file = st.file_uploader(
        f"A PDF of up to {own['max_pages']} pages and {own['max_megabytes']} MB"
        if left
        else "No uploads left for today",
        type="pdf",
        key=f"pdf-{number}",
        max_upload_size=own["max_megabytes"],
        disabled=not left,
    )
    if file is None:
        return
    st.session_state.pop("pdf_problem", None)
    with st.spinner("Reading your PDF. A long one takes up to a minute."):
        try:
            guests.upload()
            added = services.add_upload(file.name, file.getvalue())
            st.session_state["pdf_chosen"] = added["id"]
        except Problem as problem:
            st.session_state["pdf_problem"] = problem
    st.session_state["pdf_number"] = number + 1
    st.rerun()


def _choose(files: list[dict[str, Any]]) -> dict[str, Any]:
    by_id = {file["id"]: file for file in files}
    if st.session_state.get("pdf_chosen") not in by_id:
        st.session_state["pdf_chosen"] = files[0]["id"]
    with st.container(border=True, horizontal=True, vertical_alignment="center"):
        if len(files) > 1:
            st.selectbox(
                "PDF",
                list(by_id),
                format_func=lambda id_: by_id[id_]["name"],
                key="pdf_chosen",
                label_visibility="collapsed",
            )
        chosen = by_id[st.session_state["pdf_chosen"]]
        pages = "1 page" if chosen["pages"] == 1 else f"{chosen['pages']} pages"
        name = "" if len(files) > 1 else f"**{plain(chosen['name'])}**, "
        st.markdown(f":material/description: {name}{pages}")
        if st.button("Delete", icon=":material/delete:", type="tertiary"):
            _delete(chosen["id"])
    return chosen


def _delete(id_: str) -> None:
    try:
        services.delete_upload(id_)
    except Problem as problem:
        st.session_state["pdf_problem"] = problem
    else:
        st.session_state.pop("pdf_problem", None)
        st.session_state.get("pdf_chats", {}).pop(id_, None)
    st.rerun()


def _show(turn: dict[str, Any]) -> None:
    with bubble("user"):
        st.markdown(plain(turn["question"]))
    if "answer" in turn or "problem" in turn:
        with bubble("assistant"):
            if "answer" in turn:
                show_checked(turn["answer"], turn["question"])
            else:
                show_problem(turn["problem"])


def _answer(id_: str, turn: dict[str, Any]) -> None:
    with bubble("assistant"):
        try:
            with guests.question():
                parts = services.ask_upload(id_, turn["question"])
                turn["answer"] = stream(parts, "Reading your PDF")
        except Problem as problem:
            turn["problem"] = problem
