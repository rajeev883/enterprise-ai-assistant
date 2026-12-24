"""The status page: what the AI gateway did lately, and what people thought of the answers.

It has the main numbers of the Grafana dashboards, which aren't open on a public site.
Only admins get this page.
"""

from datetime import datetime
from typing import Any

import altair as alt
import streamlit as st

from app import login, services
from app.services import Problem
from app.text import dollars, formatted, plain, provider_name, seconds, show_problem

_PERIODS = {"24 hours": 1, "7 days": 7, "30 days": 30}
_COLORS = {"Successful": "#4a6dff", "Failed": "#dc3c3d"}


def page() -> None:
    if not login.is_admin():
        return
    st.set_page_config(layout="wide")
    st.title("System status")
    _services()
    with st.container(horizontal=True, vertical_alignment="center"):
        chosen = st.segmented_control(
            "Period", list(_PERIODS), default="24 hours", label_visibility="collapsed"
        )
        st.button("Refresh", icon=":material/refresh:")
    days = _PERIODS[chosen or "24 hours"]
    st.subheader("Requests to the AI models")
    try:
        _traffic(_load_traffic(days))
    except Problem as problem:
        show_problem(problem)
    st.subheader("What people thought of the answers")
    try:
        _ratings(services.ratings(days))
    except Problem as problem:
        show_problem(problem)


def _services() -> None:
    with st.container(horizontal=True):
        for service in (services.GATEWAY, services.DOCUMENTS, services.AGENTS):
            name = service.name.removeprefix("The ").capitalize()
            if services.is_up(f"{service.url}/health"):
                st.badge(f"{name} is running", icon=":material/check_circle:", color="green")
            else:
                st.badge(f"{name} doesn't answer", icon=":material/error:", color="red")


def _load_traffic(days: int) -> dict[str, Any]:
    """Days start at midnight where the reader is. Browsers still use old names for some
    zones, such as Asia/Calcutta, which not every database knows. The offset then does."""
    try:
        return services.traffic(days, st.context.timezone or "UTC")
    except Problem as problem:
        if problem.status != 400:
            raise
    return services.traffic(days, _offset_zone(st.context.timezone_offset or 0))


def _offset_zone(minutes: int) -> str:
    """Browsers and Postgres's own notation both count minutes behind UTC, so India is -330."""
    hours, rest = divmod(abs(minutes), 60)
    return f"UTC{'-' if minutes < 0 else '+'}{hours:02}:{rest:02}"


def _traffic(traffic: dict[str, Any]) -> None:
    ok, failed = traffic["ok"], traffic["failed"]
    if not ok + failed:
        st.caption("None in this period.")
        return
    tiles = {
        "Requests": f"{ok + failed:,}",
        "Successful": _percent(ok, ok + failed),
        "Typical time": _time(traffic["median_ms"]),
        "Slowest 5% take over": _time(traffic["p95_ms"]),
        "Cost at list prices": plain(dollars(float(traffic["cost_usd"]))),
    }
    with st.container(horizontal=True):
        for label, value in tiles.items():
            st.metric(label, value, border=True, width="content")
    _chart(traffic["bars"], traffic["unit"])
    if traffic["providers"]:
        st.markdown("**Who answered**")
        _providers(traffic["providers"], ok)
    st.caption(
        f"A question takes up to two of these requests, and a task about ten. A backup answered "
        f"{traffic['from_backup']:,} of them. Not counted: {traffic['cancelled']:,} that were "
        "cancelled, and those that a budget or a rate limit refused."
    )


def _chart(bars: list[dict[str, Any]], unit: str) -> None:
    rows = [
        {"start": bar["start"], "Result": result, "Requests": bar[key]}
        for bar in bars
        for result, key in (("Successful", "ok"), ("Failed", "failed"))
    ]
    hourly = unit == "hour"
    # The browser shows times in its own time zone, which is the one the bars were made for.
    chart = (
        alt.Chart(alt.InlineData(values=rows))
        .mark_bar()
        .encode(
            x=alt.X(
                "start:T",
                timeUnit="yearmonthdatehours" if hourly else "yearmonthdate",
                title=None,
                axis=alt.Axis(format="%H:%M" if hourly else "%-d %b", grid=False),
            ),
            y=alt.Y("Requests:Q", title=None, axis=alt.Axis(tickMinStep=1, format="d")),
            color=alt.Color(
                "Result:N",
                scale=alt.Scale(domain=list(_COLORS), range=list(_COLORS.values())),
                legend=alt.Legend(orient="top", title=None),
            ),
            order=alt.Order("Result:N", sort="descending"),
            tooltip=[
                alt.Tooltip("start:T", title="From", format="%-d %b, %H:%M"),
                alt.Tooltip("Result:N"),
                alt.Tooltip("Requests:Q"),
            ],
        )
        .properties(height=240)
    )
    st.markdown(f"**Requests per {unit}**")
    st.altair_chart(chart)


def _providers(providers: list[dict[str, Any]], total: int) -> None:
    st.dataframe(
        [
            {
                "Provider": provider_name(found["provider"]),
                "Requests": found["requests"],
                "Share": 100 * found["requests"] / total,
                "Typical time": _time(found["median_ms"]),
                "Cost": dollars(float(found["cost_usd"])),
            }
            for found in providers
        ],
        hide_index=True,
        column_config={
            "Share": st.column_config.ProgressColumn(format="%.0f%%", min_value=0, max_value=100)
        },
    )


def _ratings(ratings: dict[str, Any]) -> None:
    up, down = ratings["helpful"], ratings["unhelpful"]
    if not up + down:
        st.caption("No ratings in this period.")
        return
    with st.container(horizontal=True):
        st.metric("Thumbs up", f"{up:,}", border=True, width="content")
        st.metric("Thumbs down", f"{down:,}", border=True, width="content")
        st.metric("Helpful", _percent(up, up + down), border=True, width="content")
    if ratings["latest_unhelpful"]:
        st.markdown("**Latest thumbs down**")
    for rating in ratings["latest_unhelpful"]:
        if rating["question"] is None:
            st.caption("An answer about somebody's own document. Its text isn't stored.")
            continue
        with st.expander(plain(rating["question"]), icon=":material/thumb_down:"):
            st.caption(f"{datetime.fromisoformat(rating['ts']):%d %b %Y}")
            st.markdown(formatted(rating["answer"] or ""))


def _percent(part: int, whole: int) -> str:
    """Rounded down, so that 100% means all of them."""
    return f"{1000 * part // whole / 10:g}%"


def _time(milliseconds: int | None) -> str:
    return "–" if milliseconds is None else seconds(milliseconds / 1000)
