"""The dashboard server child (``--serve --port N``): Streamlit, in-process, on loopback.

A daemon thread exits the process when its parent (the app) is gone, so a crash or
force-quit of the app never leaves a server running. Streamlit handles SIGTERM itself.
"""

from __future__ import annotations

import os
import threading
import time
from collections.abc import Callable
from typing import Any

from invoice_tracking.dashboard.flags import STREAMLIT_FLAGS
from invoice_tracking.desktop.resources import app_script


def watch_parent(
    parent_pid: int,
    *,
    interval: float = 1.0,
    getppid: Callable[[], int] = os.getppid,
    exit_now: Callable[[int], Any] = os._exit,
) -> threading.Thread:
    """Start a daemon thread that exits the process once ``getppid()`` changes (the
    parent died and the child was re-parented)."""

    def watch() -> None:
        while getppid() == parent_pid:
            time.sleep(interval)
        exit_now(0)

    thread = threading.Thread(target=watch, name="parent-watch", daemon=True)
    thread.start()
    return thread


def server_flags(port: int) -> dict[str, Any]:
    """The shared flags, plus the port and no browser (the window shows the page)."""
    return {**STREAMLIT_FLAGS, "server.port": port, "server.headless": True}


def serve(port: int) -> None:
    """Run the dashboard server until SIGTERM or the parent goes away."""
    from streamlit.web import bootstrap  # heavy: only in the server process

    watch_parent(os.getppid())
    flags = server_flags(port)
    bootstrap.load_config_options(flag_options=flags)
    bootstrap.run(str(app_script()), False, [], flags)
