"""Streamlit settings shared by ``invoice-tracking dashboard`` and the desktop app
(docs/DESKTOP_APP.md section 5). Kept apart from the CLI so the desktop server can
import it without loading the CLI."""

from __future__ import annotations

from collections.abc import Mapping

#: Every launch: local only, no developer features, the dashboard's violet accent.
STREAMLIT_FLAGS: Mapping[str, str | bool] = {
    "server.address": "127.0.0.1",  # loopback only: never reachable from the network
    "server.fileWatcherType": "none",
    "server.runOnSave": False,
    "global.developmentMode": False,
    "client.toolbarMode": "minimal",  # no Deploy button or developer menu
    "browser.gatherUsageStats": False,
    "theme.primaryColor": "#6D5DF6",
}


def as_cli_args(flags: Mapping[str, str | bool]) -> list[str]:
    """``{"server.port": 8501}`` -> ``["--server.port", "8501"]`` (booleans lower-case)."""
    args: list[str] = []
    for name, value in flags.items():
        args += [f"--{name}", str(value).lower() if isinstance(value, bool) else str(value)]
    return args
