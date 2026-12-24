"""What a visitor sees before signing in, and the look that all pages share."""

from pathlib import Path

import streamlit as st

_ASSETS = Path(__file__).parent.parent / "assets"

# Fixed text only. Nothing that a person or a model wrote may go into st.html.
_TITLE = """<div class="front">
<h1 class="front-title">Company answers you can check</h1>
<p class="front-lead">Ask about company rules. Every sentence of the answer is
<mark>checked against its source</mark>, and you can open the exact passage. Or give a team of AI
agents a task: they ask you before they send anything.</p></div>"""

_EXAMPLE = """<div class="front example" role="img" aria-label="Example: a question about booking
a flight, the answer with its source, and the passage it comes from">
<p class="asked">How early do I have to book an international flight?</p>
<div class="sheet"><p><strong>At least 21 days</strong> in advance <mark>[1]</mark></p></div>
<div class="sheet"><span class="from">[1] Travel and expenses</span>
<p>International: <mark>At least 21 days in advance</mark></p></div>
<p class="note">An example, shortened</p></div>"""

_STEPS = """<div class="steps">
<div><b>Search</b><p>Finds the best passages in the documents, by meaning and by keyword.</p></div>
<div><b>Write</b><p>An AI model writes a draft from those passages only.</p></div>
<div><b>Check</b><p>A second AI call compares each sentence with its source and removes what the
source doesn't support.</p></div></div>"""

_CODE = "https://github.com/rajeev883/enterprise-ai-assistant"


def style() -> None:
    st.html(_ASSETS / "style.css")
    st.logo(_ASSETS / "logo.svg", size="large")


def title() -> None:
    st.html(_TITLE)


def example() -> None:
    st.html(_EXAMPLE)


def more() -> None:
    st.space("medium")
    st.subheader("What happens to a question", anchor=False)
    st.html(_STEPS)
    st.space("small")
    st.caption(
        "This is a portfolio project. The documents are examples from GitLab's public handbook. "
        f"[See the code on GitHub]({_CODE})"
    )
