"""Below an answer: how it was made, and thumbs up or down."""

from typing import Any

import streamlit as st

from app import services
from app.services import Problem
from app.text import dollars, plain, provider_name, seconds

Answer = dict[str, Any]

_DID = ("wrote the draft", "checked each sentence against its source")


def show(answer: Answer) -> None:
    details = answer.get("details")
    if not details:
        return
    with st.expander("How this answer was made", icon=":material/account_tree:", type="compact"):
        for number, step in enumerate(_steps(answer, details), start=1):
            st.markdown(f"{number}. {step}")
        cost = sum(call["cost_usd"] for call in details["calls"])
        st.caption(
            f"In total {seconds(details['seconds'])} and {plain(dollars(cost))}. The cost uses "
            "list prices, so it counts on a free plan too."
        )
        if details["passages"]:
            st.markdown("**Passages found, best match first**")
        for passage in details["passages"]:
            heading = " › ".join(filter(None, (passage["title"], passage["section"])))
            icon, use = ("check_circle", "used") if passage["cited"] else ("circle", "not used")
            st.markdown(f":material/{icon}: \\[{passage['number']}\\] {plain(heading)}, {use}")


def _steps(answer: Answer, details: dict[str, Any]) -> list[str]:
    count = len(details["passages"])
    found = f"kept the best {count} passages" if count else "found nothing"
    steps = [f"The search took {seconds(details['search_seconds'])} and {found}."]
    for call, did in zip(details["calls"], _DID, strict=False):
        if call["provider"] == "cache":
            steps.append(
                f"**Saved answer**: {plain(call['model'])} {did} when this was last asked, so "
                "the AI wasn't asked again."
            )
            continue
        who = f"**{plain(provider_name(call['provider']))}** ({plain(call['model'])})"
        backup = " It stood in for the first choice." if call["from_backup"] else ""
        steps.append(f"{who} {did} in {seconds(call['seconds'])}.{backup}")
    if removed := len(answer["removed"]):
        sentences = "1 sentence was" if removed == 1 else f"{removed} sentences were"
        steps.append(f"{sentences} left out, because no source supports it.")
    return steps


def rate(answer: Answer, question: str) -> None:
    if "id" not in answer:
        return
    key = f"rate-{answer['id']}"
    # Streamlit forgets a widget while another page is open, so the answer remembers it.
    if key not in st.session_state:
        st.session_state[key] = answer.get("rating")
    with st.container(horizontal=True, vertical_alignment="center"):
        st.feedback("thumbs", key=key, on_change=_save, args=(key, answer, question))
        st.caption(
            "Your rating is stored without the question and the answer."
            if answer.get("private")
            else "A rating shares this question and answer with the person who runs this site."
        )


def _save(key: str, answer: Answer, question: str) -> None:
    rating: int | None = st.session_state[key]  # 1 is up, 0 is down, None is taken back
    text = None if answer.get("private") else (question, answer["answer"])
    try:
        if rating is None:
            services.withdraw_rating(answer["id"])
        else:
            services.rate(answer["id"], rating == 1, text)
    except Problem:
        st.session_state[key] = answer.get("rating")
        st.toast("Your rating wasn't saved. Please try again.", icon=":material/error:")
        return
    answer["rating"] = rating
