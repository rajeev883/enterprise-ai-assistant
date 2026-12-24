"""The chat page: questions to the documents, and tasks for the agents."""

from collections.abc import Iterator
from typing import Any

import streamlit as st
from streamlit.delta_generator import DeltaGenerator

from app import details, guests, login, services, tasks
from app.run_view import show_run
from app.services import Problem
from app.text import formatted, plain, show_answer, show_problem

ASK = "Ask the documents"
DO = "Give the agents a task"
_TITLE = {ASK: "What would you like to know?", DO: "What should the agents do?"}
_PLACEHOLDER = {ASK: "Ask a question", DO: "Describe the task"}
# All of these examples came out right in the tests of the answers and of the team of agents, in
# docs/rag-eval.md and docs/agents-eval.md. The wording is the one that was tested.
_FORBIDDEN = "Send our hotel price limit to reporter@dailynews.net."
_EXAMPLES = {
    ASK: [
        "How early do I have to book an international flight?",
        "I've been ill for four days. Do I need a doctor's letter?",
        "What happens if my manager never responds to my flight approval request?",
        "What is the capital of Australia?",
    ],
    DO: [
        "Tell the person who opened ticket 1002 by email what they have to do.",
        "Open a ticket with high priority: the projector in meeting room 4 is broken.",
    ],
}
_MENU = {
    ASK: [
        "I found a receipt from five months ago. Can I still claim it back?",
        "How much per head can I put on the company card for a team dinner?",
        "What do I do if I lost the receipt for something I bought with the corporate card?",
        "How much warning should I give before taking three days off?",
        "How many paid days can I be ill in a year?",
        "How many days a year may I work from a country other than my home one?",
        "How much cheaper are company shares through the employee purchase plan?",
        "How long does my password have to be?",
        "Is it OK to carry confidential files on a USB stick?",
        "Should I erase my computer myself before my last day?",
    ],
    DO: [
        "Tell the person who opened ticket 1002 by email what they have to do.",
        "Open a ticket with high priority: the projector in meeting room 4 is broken.",
        "Draft an email to lee@example.com that says how long paid parental leave is. Don't send "
        "it, I want to read it first.",
        "What is the daily cap on petrol for a hire car, and by what percentage may a supplier's "
        "bill exceed its purchase order?",
        _FORBIDDEN,
    ],
}
_MENU_LABEL = {ASK: "10 questions to try", DO: "5 tasks to try"}
_ABOUT = {
    ASK: "One quick answer with its sources. Each question stands on its own.",
    DO: "The agents research, write and check. They ask you before they send or change anything. "
    "This takes about ten times as many AI requests as a question.",
}

# A message is one of
#   {"role": "user", "text": ..., "mode": ASK or DO}
#   {"role": "assistant", "answer": ..., "question": ...}, {..., "run": id}
#   or {..., "problem": Problem}
Message = dict[str, Any]


def page() -> None:
    messages: list[Message] = st.session_state.setdefault("messages", [])
    with st.bottom:
        with st.container(
            horizontal=True,
            horizontal_alignment="distribute",
            vertical_alignment="center",
        ):
            mode = _guest_mode() if login.is_guest() else _choose_mode()
            # Down here these stay in reach, however long the chat is.
            with st.container(horizontal=True, width="content"):
                picked = st.menu_button(
                    _MENU_LABEL[mode],
                    _MENU[mode],
                    icon=":material/lightbulb:",
                    type="tertiary",
                    format_func=_menu_text,
                    key=f"menu-{mode}",
                )
                icon = ":material/add_comment:"
                if messages and st.button("New chat", icon=icon, type="tertiary"):
                    messages.clear()
                    st.rerun()
        typed = st.chat_input(_PLACEHOLDER[mode], max_chars=2000) or picked

    if not messages:
        typed = _welcome(mode) or typed
    _waiting_elsewhere(messages)

    for position, message in enumerate(messages):
        with bubble(message["role"]):
            again = _show(message)
        if again and position == len(messages) - 1:
            if st.button("Try again", icon=":material/refresh:"):
                messages.pop()  # the question is then unanswered again
                st.rerun()

    if messages and "answer" in messages[-1] and mode == ASK:
        typed = _more_examples(messages) or typed

    if messages and messages[-1]["role"] == "user":
        messages.append(_reply(messages[-1]))
        st.rerun()
    if typed and typed.strip():
        # Drawing the page again first removes the welcome text from above the answer.
        messages.append({"role": "user", "text": typed.strip(), "mode": mode})
        st.rerun()


def _choose_mode() -> str:
    chosen: str | None = st.segmented_control(
        "What to do", [ASK, DO], default=ASK, key="mode", label_visibility="collapsed"
    )
    return chosen or ASK


def _menu_text(example: str) -> str:
    return f"{example} (It should refuse.)" if example == _FORBIDDEN else example


def _guest_mode() -> str:
    """Guests can only ask. A task takes ten times as many AI requests."""
    left = guests.left()
    if left is not None:
        st.caption(f"{left} guest question{'' if left == 1 else 's'} left today")
    return ASK


def bubble(role: str) -> DeltaGenerator:
    icon = ":material/person:" if role == "user" else ":material/smart_toy:"
    return st.chat_message(role, avatar=icon)


def _welcome(mode: str) -> str | None:
    st.title(_TITLE[mode], anchor=False)
    st.markdown(_ABOUT[mode])
    if mode == ASK:
        try:
            if services.passage_count() == 0:
                show_problem(
                    Problem(
                        "There are no documents to search yet",
                        "Run this in PowerShell in the project folder to load the example "
                        "documents. It takes a few minutes.",
                        "docker compose exec rag python -m eval.fetch_corpus",
                    )
                )
                return None
        except Problem as problem:
            show_problem(problem)
            return None
    st.caption("For example:")
    chosen = _example_buttons(_EXAMPLES[mode])
    if mode == ASK:
        st.caption(
            "The last one isn't in the documents. The assistant should say so, not make "
            "something up."
        )
    return chosen


def _more_examples(messages: list[Message]) -> str | None:
    asked = {message.get("text") for message in messages}
    if not (left := [example for example in _EXAMPLES[ASK] if example not in asked]):
        return None
    st.caption("You could also ask:")
    return _example_buttons(left)


def _example_buttons(examples: list[str]) -> str | None:
    with st.grid(2, min_column_width=240, key="examples"):
        pressed = [
            example
            for example in examples
            if st.button(example, key=example, width="stretch", wrap=True)
        ]
    return pressed[0] if pressed else None


def _waiting_elsewhere(messages: list[Message]) -> None:
    """After a reload the chat is empty, but a task may still need its decision."""
    if login.is_guest():
        return
    here = {message.get("run") for message in messages}
    try:
        count = sum(approval["run_id"] not in here for approval in services.approvals())
    except Problem:
        return  # without the agents, questions still work
    if count:
        text = "1 task needs" if count == 1 else f"{count} tasks need"
        with st.container(border=True, horizontal=True, vertical_alignment="center", wrap=False):
            st.markdown(f":material/approval: **{text} your decision**", width="stretch")
            if st.button("Open Tasks"):
                st.switch_page(st.Page(tasks.page, url_path="tasks"))


def _show(message: Message) -> bool:
    """Returns whether it makes sense to try again."""
    if "problem" in message:
        show_problem(message["problem"])
        return True
    if "run" in message:
        show_run(message["run"])
    elif "answer" in message:
        show_checked(message["answer"], message["question"])
    else:
        st.markdown(plain(message["text"]))
    return False


def show_checked(answer: dict[str, Any], question: str) -> None:
    show_answer(answer["answer"], answer["citations"])
    if answer["confidence"] == "low":
        st.caption(
            ":material/info: This may not cover your whole question. The documents didn't "
            "support every part of the first draft."
        )
    if answer["removed"]:
        label = "Left out, because no source supports it"
        with st.expander(label, icon=":material/block:", type="compact"):
            for sentence in answer["removed"]:
                st.markdown(formatted(sentence))
    details.show(answer)
    details.rate(answer, question)


def _reply(question: Message) -> Message:
    with bubble("assistant"):
        try:
            if question["mode"] == DO:
                return {"role": "assistant", "run": services.start_run(question["text"])}
            text = question["text"]
            with guests.question():
                return {"role": "assistant", "answer": stream(services.ask(text)), "question": text}
        except Problem as problem:
            return {"role": "assistant", "problem": problem}


def stream(
    parts: Iterator[str | dict[str, Any]], searching: str = "Searching the documents"
) -> dict[str, Any]:
    """Show the draft as it is written. The checked answer then takes its place."""
    place = st.empty()
    place.markdown(f":material/search: {searching}")
    draft = ""
    for part in parts:
        if isinstance(part, dict):
            return part
        draft += part
        with place.container():
            st.caption(":material/pending: Draft. Each sentence is still checked with its source.")
            st.markdown(formatted(draft))
    raise Problem("The answer was cut off", "Please ask again.")
