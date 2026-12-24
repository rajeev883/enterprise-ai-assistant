"""Starts the UI: `python -m app.start`, with Streamlit's options after it.

Streamlit reads its login settings from a file only. This writes that file from the
environment, so that all settings stay in .env.
"""

import json
import os
import sys
import tempfile

from app import login


def auth_section(settings: login.Settings) -> str:
    values = {
        "redirect_uri": f"{settings.public_url}/oauth2callback",
        "cookie_secret": login.derive(settings.secret, "cookie"),
        "client_id": settings.client_id,
        "client_secret": settings.client_secret,
        "server_metadata_url": settings.metadata_url,
    }
    # A JSON string is a TOML string too.
    return "[auth]\n" + "".join(f"{key} = {json.dumps(value)}\n" for key, value in values.items())


def command(settings: login.Settings, options: list[str]) -> list[str]:
    parts = [sys.executable, "-m", "streamlit", "run", "serve.py", *options]
    if settings.on and not settings.problems():
        # mkstemp makes a file that only this user can read.
        handle, path = tempfile.mkstemp(suffix=".toml")
        with open(handle, "w", encoding="utf-8") as file:
            file.write(auth_section(settings))
        parts += ["--secrets.files", path]
    return parts


if __name__ == "__main__":
    line = command(login.settings, sys.argv[1:])
    os.execv(line[0], line)
