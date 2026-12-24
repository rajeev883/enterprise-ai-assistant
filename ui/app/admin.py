"""The admin page: teams, their keys and budgets, and what they used this month."""

import os
from collections.abc import Callable
from typing import Any
from urllib.parse import urlsplit

import streamlit as st

from app import live, login, services
from app.services import Admin, Problem
from app.text import day, plain, show_problem

Team = dict[str, Any]

GRAFANA_URL = os.environ.get("GRAFANA_URL") or "http://localhost:3000"
# Where this service finds Grafana, which isn't where the browser does.
_GRAFANA_CHECK = os.environ.get("GRAFANA_INTERNAL_URL") or GRAFANA_URL
JAEGER_URL = os.environ.get("JAEGER_URL") or "http://localhost:16686"
_JAEGER_CHECK = os.environ.get("JAEGER_INTERNAL_URL") or JAEGER_URL


def page() -> None:
    st.set_page_config(layout="wide")
    st.title("Admin")
    key = st.session_state.get("admin_key")
    if not key:
        _sign_in()
        return
    admin = Admin(key)
    try:
        teams, usage = admin.teams(), admin.usage()
    except Problem as problem:
        if problem.status == 401:
            st.session_state.pop("admin_key")
        show_problem(problem)
        return
    if new := st.session_state.get("new_key"):
        _new_key(new["team"], new["key"])
    _usage(usage)
    st.subheader("Teams")
    for team in teams:
        _team(admin, team)
    _create_team(admin, first=not teams)
    _charts()


def _sign_in() -> None:
    """The key is asked for, not read from the settings. Otherwise everyone who can open
    the chat could also change budgets."""
    st.markdown("Enter the admin key. It is the `ADMIN_API_KEY` line in your `.env` file.")
    with st.form("sign-in", border=False):
        key = st.text_input("Admin key", type="password").strip()
        if not st.form_submit_button("Continue", type="primary") or not key:
            return
    if not key.isascii():
        st.error("That key isn't right.")
        return
    try:
        Admin(key).teams()
    except Problem as problem:
        if problem.status == 401:
            st.error("That key isn't right. Copy the part after `ADMIN_API_KEY=`.")
        else:
            show_problem(problem)
        return
    st.session_state["admin_key"] = key
    st.rerun()


@st.dialog("Your new key", width="medium", dismissible=False)
def _new_key(team: str, key: str) -> None:
    """Stays open until the person says the key is saved, because it can't be shown again."""
    st.markdown(f"This key belongs to {plain(team)}. Copy it now, because it is shown only once.")
    st.code(key, language=None)
    st.markdown(
        "To use it for this assistant, open the `.env` file, replace the line that starts "
        "with `GATEWAY_API_KEY=` with this one, and save:"
    )
    st.code(f"GATEWAY_API_KEY={key}", language=None)
    st.markdown("Then run this in PowerShell in the project folder:")
    st.code("docker compose --profile agents up -d --wait", language=None)
    if st.button("I have saved it", type="primary"):
        st.session_state.pop("new_key")
        st.rerun()


def _usage(usage: list[dict[str, Any]]) -> None:
    st.subheader("Usage this month")
    if not usage:
        st.caption("Nothing yet.")
        return
    rows = []
    for team in usage:
        budget, spent = float(team["monthly_budget_usd"]), float(team["cost_usd"])
        rows.append(
            {
                "Team": team["team"],
                "Spent": spent,
                "Budget": budget,
                "Budget used": 100 * spent / budget if budget else 100,
                "Requests": team["requests"],
                "Failed": team["failed_requests"],
                "From a backup": team["fallbacks"],
                "Tokens": team["input_tokens"] + team["output_tokens"],
            }
        )
    st.dataframe(
        rows,
        hide_index=True,
        column_config={
            "Spent": st.column_config.NumberColumn(format="$%.4f"),
            "Budget": st.column_config.NumberColumn(format="$%.2f"),
            "Budget used": st.column_config.ProgressColumn(
                format="%.0f%%", min_value=0, max_value=100
            ),
            "Tokens": st.column_config.NumberColumn(format="localized"),
        },
    )
    st.caption(
        "Costs use list prices, so calls on a free plan count too. The month starts on the 1st "
        "(UTC)."
    )


def _team(admin: Admin, team: Team) -> None:
    id_ = team["id"]
    if float(team["monthly_budget_usd"]) == 0:
        st.warning(
            f"{plain(team['name'])} has a budget of {plain('$0')}, so all its requests are "
            "refused. Set a higher one below.",
            icon=":material/block:",
        )
    with st.expander(plain(team["name"]), icon=":material/group:", key=f"team-{id_}"):
        budget, confirmed = _budget(float(team["monthly_budget_usd"]), f"budget-{id_}")
        requests = st.number_input(
            "Requests per minute", 1, 2_000_000_000, team["rpm_limit"], key=f"rpm-{id_}"
        )
        tokens = st.number_input(
            "Tokens per minute", 1, 2_000_000_000, team["tpm_limit"], key=f"tpm-{id_}"
        )
        if st.button("Save changes", type="primary", key=f"save-{id_}", disabled=not confirmed):
            _do(lambda: admin.change_team(id_, budget, requests, tokens), "Saved")
        st.markdown("**Keys**")
        for key in team["keys"]:
            _key(admin, key)
        if not team["keys"]:
            st.caption("This team has no key yet.")
        if st.button("Create a key", icon=":material/key:", key=f"key-{id_}"):
            _do(lambda: _remember_key(admin, id_, team["name"]))


def _budget(value: float, key: str) -> tuple[float, bool]:
    """Asks before a budget of 0, which is easy to set by accident and stops everything."""
    budget = float(
        st.number_input("Monthly budget in US dollars", 0.0, 1e9, value, 1.0, "%.2f", key=key)
    )
    if budget > 0:
        return budget, True
    agreed = st.checkbox(
        f"Yes, use {plain('$0')}. Every request of this team will be refused.", key=f"zero-{key}"
    )
    return budget, agreed


def _key(admin: Admin, key: dict[str, Any]) -> None:
    used = f"last used {day(key['last_used_at'])}" if key["last_used_at"] else "not used this month"
    with st.container(horizontal=True, vertical_alignment="center"):
        st.markdown(f"Key {key['id']}, created {day(key['created_at'])}, {used}")
        with st.popover("Revoke", key=f"ask-revoke-{key['id']}"):
            st.markdown("Whatever uses this key stops working at once. This can't be undone.")
            if st.button("Revoke this key", type="primary", key=f"revoke-{key['id']}"):
                _do(lambda: admin.revoke_key(key["id"]), "Key revoked")


def _create_team(admin: Admin, first: bool) -> None:
    label = "Create your first team" if first else "Create a team"
    with st.expander(label, expanded=first, icon=":material/group_add:"):
        name = st.text_input("Name", max_chars=100, key="new-team").strip()
        budget, confirmed = _budget(5.0, "new-budget")
        if st.button("Create the team and a key", type="primary", disabled=not confirmed):
            if name:
                _do(lambda: _remember_key(admin, admin.create_team(name, budget), name))
            else:
                st.error("Please give the team a name.")


def _remember_key(admin: Admin, team_id: int, team: str) -> None:
    st.session_state["new_key"] = {"team": team, "key": admin.create_key(team_id)}


def _do(action: Callable[[], None], done: str = "") -> None:
    try:
        action()
    except Problem as problem:
        show_problem(problem)
        return
    if done:
        st.toast(done)
    st.rerun()


def _charts() -> None:
    st.subheader("Charts")
    live.show()
    if not services.is_up(f"{_GRAFANA_CHECK}/api/health"):
        return
    st.markdown("**More detail in Grafana, and single requests as traces**")
    if not login.settings.is_local:
        _tunnel()
    with st.container(horizontal=True):
        st.link_button("Open the Grafana dashboards", GRAFANA_URL, icon=":material/monitoring:")
        if services.is_up(_JAEGER_CHECK):
            st.link_button("Open the traces", JAEGER_URL, icon=":material/timeline:")


def _tunnel() -> None:
    """On a public site the links lead to the admin's own computer, where SSH passes them on.
    Neither tool has a login, so the internet must not reach them."""
    st.markdown(
        "Both have no login, so they aren't open to the internet. The buttons work on your own "
        "computer while this command runs. Start it in PowerShell, in the folder that has "
        "`assistant-key.pem`, and leave the window open:"
    )
    grafana, jaeger = urlsplit(GRAFANA_URL).port, urlsplit(JAEGER_URL).port
    host = urlsplit(login.settings.public_url).hostname
    st.code(
        f"ssh -i assistant-key.pem -L {grafana}:localhost:3000 -L {jaeger}:localhost:16686 "
        f"ubuntu@{host}",
        language=None,
        wrap_lines=True,
    )
