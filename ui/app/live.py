"""Live charts for the Admin page, from the numbers that Prometheus collects every 5 seconds.

The queries are fixed. Nothing that a visitor types gets into them.
"""

import time
from dataclasses import dataclass
from typing import Any

import altair as alt
import streamlit as st

from app import services
from app.services import Problem
from app.text import show_problem

_REFRESH_SECONDS = 15
# How far back, and how much time one bar stands for, both in seconds.
_PERIODS = {
    "Last hour": (3600, 120),
    "Last 6 hours": (6 * 3600, 600),
    "Last 24 hours": (24 * 3600, 1800),
}
_BLUE, _RED, _AMBER = "#4a6dff", "#dc3c3d", "#d98a00"


@dataclass(frozen=True)
class Line:
    name: str
    color: str
    query: str  # SPAN is the time that one point stands for


def _count(name: str, color: str, metric: str) -> Line:
    return Line(name, color, f"round(sum(increase({metric}[SPAN])))")


def _time(name: str, color: str, share: float) -> Line:
    buckets = "sum by (le) (increase(gateway_request_seconds_bucket[SPAN]))"
    return Line(name, color, f"histogram_quantile({share}, {buckets})")


_COUNTS = {
    "Requests to the AI models": [
        _count("Successful", _BLUE, 'gateway_requests_total{status="ok"}'),
        _count("Failed or refused", _RED, 'gateway_requests_total{status!~"ok|cancelled"}'),
    ],
    "Questions to the documents": [
        _count("Answered", _BLUE, 'rag_answers_total{confidence!="none"}'),
        _count("Nothing found", _AMBER, 'rag_answers_total{confidence="none"}'),
    ],
    "Tasks of the agents": [
        _count("Finished", _BLUE, 'agents_runs_total{status=~"completed|rejected"}'),
        _count("Stopped or failed", _RED, 'agents_runs_total{status=~"stopped|failed"}'),
    ],
}
_TIMES = [_time("Typical", _BLUE, 0.5), _time("Slowest 5% take over", _AMBER, 0.95)]


@st.fragment(run_every=_REFRESH_SECONDS)
def show() -> None:
    """Only this part of the page is drawn again, so a form above it keeps its text."""
    chosen = st.segmented_control(
        "Period", list(_PERIODS), default="Last hour", label_visibility="collapsed"
    )
    length, step = _PERIODS[chosen or "Last hour"]
    # Whole steps, so that the bars don't change their borders at each refresh.
    end = (int(time.time()) // step + 1) * step
    start = end - length
    try:
        counts = {title: _rows(lines, start, end, step) for title, lines in _COUNTS.items()}
        times = _rows(_TIMES, start, end, step)
    except Problem as problem:
        show_problem(problem)
        return
    span = [start * 1000, end * 1000]
    with st.grid(2, min_column_width=320):
        for title, lines in _COUNTS.items():
            with st.container(border=True):
                st.markdown(f"**{title}**")
                st.altair_chart(_bars(counts[title], lines, span))
        with st.container(border=True):
            st.markdown("**Seconds for an answer of an AI model**")
            st.altair_chart(_levels(times, _TIMES, span))
    st.caption(
        f"New numbers every {_REFRESH_SECONDS} seconds. They are close estimates. "
        "The exact ones are on the Status page."
    )


def _rows(lines: list[Line], start: int, end: int, step: int) -> list[dict[str, Any]]:
    rows = []
    for line in lines:
        query = line.query.replace("SPAN", f"{step}s")
        # Prometheus names a span of time by its end, a chart by its start.
        for at, value in services.measure(query, start + step, end, step).items():
            row = {"from": (at - step) * 1000, "to": at * 1000, "what": line.name, "value": value}
            rows.append(row)
    return rows


def _base(rows: list[dict[str, Any]], lines: list[Line], span: list[int]) -> alt.Chart:
    names, colors = [line.name for line in lines], [line.color for line in lines]
    return (
        alt.Chart(alt.InlineData(values=rows))
        .encode(
            x=alt.X(
                "from:T",
                title=None,
                scale=alt.Scale(domain=span),
                axis=alt.Axis(format="%H:%M", grid=False, tickCount=6),
            ),
            color=alt.Color(
                "what:N",
                scale=alt.Scale(domain=names, range=colors),
                legend=alt.Legend(orient="top", title=None),
            ),
        )
        .properties(height=200)
    )


def _bars(rows: list[dict[str, Any]], lines: list[Line], span: list[int]) -> alt.Chart:
    """Vega stacks bars only if they have a width of their own, not from one time to another."""
    tops: dict[int, float] = {}
    stacked = []
    for row in rows:
        low = tops.get(row["from"], 0)
        tops[row["from"]] = high = low + row["value"]
        if row["value"]:
            stacked.append(row | {"low": low, "high": high})
    # Few requests would otherwise look like many, or get an axis with fractions.
    scale = alt.Scale(domain=[0, max(4, *tops.values(), 0)], nice=True)
    chart: alt.Chart = (
        _base(stacked, lines, span)
        .mark_bar()
        .encode(
            x2="to:T",
            y=alt.Y("low:Q", title=None, scale=scale, axis=alt.Axis(tickMinStep=1, format="d")),
            y2="high:Q",
            tooltip=_tooltip("Number", "d"),
        )
    )
    return chart


def _levels(rows: list[dict[str, Any]], lines: list[Line], span: list[int]) -> alt.Chart:
    """A short line for each span of time. They aren't connected, because without a request
    there is no time to show."""
    chart: alt.Chart = (
        _base(rows, lines, span)
        .mark_bar(height=4)
        .encode(
            x2="to:T",
            y=alt.Y("value:Q", title=None, scale=alt.Scale(zero=True)),
            tooltip=_tooltip("Seconds", ".1f"),
        )
    )
    return chart


def _tooltip(name: str, format_: str) -> list[alt.Tooltip]:
    return [
        alt.Tooltip("from:T", title="From", format="%-d %b, %H:%M"),
        alt.Tooltip("what:N", title="What"),
        alt.Tooltip("value:Q", title=name, format=format_),
    ]
