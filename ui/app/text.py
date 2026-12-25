"""Shows text that this app didn't write. Answers, documents and requests are untrusted:
they must not load images, hide links or change the layout."""

import re
from datetime import datetime
from typing import Any

import streamlit as st

from app import login
from app.services import Problem

# Each part has a longest length or can end in one place only. Otherwise a text made for it,
# such as a PDF full of "[", takes minutes to search, and nobody else is served meanwhile.
_IMAGE = re.compile(r"!\[([^\[\]\n]{0,500})\]\([^()\n]{0,2000}\)")
_LINK = re.compile(r"\[([^\[\]\n]{1,500})\]\([^()\n]{0,2000}\)")
_HEADING = re.compile(r"^ {0,3}#{1,6}[ \t]+(\S.*)$", re.MULTILINE)
# Code comes first, so that a list index in it isn't taken for a source.
_REFERENCE = re.compile(r"`[^`]*`|\[(\d{1,3})\]")
_SPECIAL = re.compile(r"([\\`*_{}\[\]()#+\-.!|<>~$:])")


def formatted(text: str) -> str:
    """Keep simple formatting such as lists and bold, and drop the rest.

    An image is the dangerous one: a browser loads it without a click, so its address
    could carry data out. Dollar signs would turn the text between them into a formula.
    """
    text = _IMAGE.sub(r"\1", text)
    text = _LINK.sub(r"\1", text)
    # What the two patterns didn't match, such as an image with a nested bracket.
    text = text.replace("![", r"!\[").replace("](", r"]\(").replace("]:", r"]\:")
    text = _HEADING.sub(lambda found: f"**{found[1].rstrip().rstrip('#').rstrip()}**", text)
    text = text.replace("$", r"\$")
    return re.sub(r":(?=[a-z])", r"\\:", text)  # Streamlit's own :red[...] and :icons:


def plain(text: object) -> str:
    """For a label or a sentence: every character stands for itself."""
    return _SPECIAL.sub(r"\\\1", " ".join(str(text).split()))


def shorten(text: str, length: int = 80) -> str:
    text = " ".join(text.split())
    return text if len(text) <= length else text[: length - 1].rstrip() + "…"


def day(timestamp: str) -> str:
    moment = datetime.fromisoformat(timestamp)
    return f"{moment.day} {moment:%b %Y}"


def dollars(amount: float) -> str:
    """One answer costs a fraction of a cent."""
    return f"${amount:.2f}" if amount >= 1 or amount == 0 else f"${amount:.4f}"


def seconds(value: float) -> str:
    return f"{value:.1f} s" if value < 10 else f"{value:.0f} s"


_PROVIDERS = {
    "openai": "OpenAI",
    "openrouter": "OpenRouter",
    "nvidia": "NVIDIA",
    "bedrock": "Amazon Bedrock",
    "cache": "Saved answers",
}


def provider_name(provider: str) -> str:
    return _PROVIDERS.get(provider, provider.capitalize()) or "The AI model"


def show_problem(problem: Problem) -> None:
    """Commands and details are for the person who runs the site. A visitor can't use them."""
    admin = login.is_admin()
    with st.container(border=True):
        st.markdown(f":material/error: **{plain(problem.title)}**")
        if problem.for_admin and not admin:
            st.markdown("Please tell the person who runs this site.")
            return
        if problem.advice:
            st.markdown(plain(problem.advice))
        if problem.command:
            st.code(problem.command, language=None)
        if admin and problem.detail and problem.detail != problem.title:
            with st.expander("Technical details"):
                st.text(problem.detail)


def show_answer(answer: str, citations: list[dict[str, Any]]) -> None:
    st.markdown(_marked(formatted(answer), {citation["number"] for citation in citations}))
    if not citations:
        return
    with st.container(gap="xsmall"):
        st.caption("Sources" if len(citations) > 1 else "Source")
        for citation in citations:
            _show_citation(citation)


def _marked(text: str, numbers: set[int]) -> str:
    """Highlight the numbers that lead to a source below the answer."""

    def mark(found: re.Match[str]) -> str:
        if not found[1] or int(found[1]) not in numbers:
            return found[0]
        return f":yellow-background[\\[{found[1]}\\]]"

    return _REFERENCE.sub(mark, text)


def _show_citation(citation: dict[str, Any]) -> None:
    section = citation["section"]
    heading = f"{citation['title']} › {section}" if section else citation["title"]
    with st.expander(f"\\[{citation['number']}\\] {plain(heading)}", icon=":material/description:"):
        place = [f"File: {citation['source']}"]
        if citation.get("page"):
            place.append(f"page {citation['page']}")
        if citation.get("last_updated"):
            place.append(f"last updated {citation['last_updated']}")
        st.caption(plain(", ".join(place)))
        with st.container(border=True):
            st.markdown(formatted(citation["text"]))
        url = citation.get("url") or ""
        if url.startswith(("https://", "http://")):
            st.link_button("Open the original page", url, icon=":material/open_in_new:")
