"""The app process: one window over the dashboard server (docs/DESKTOP_APP.md 5-6).

1. Take the single-instance lock in the home (Finder already reuses a running app; the
   lock covers a development launch alongside it).
2. Prepare the home (``seed_home``: folders and default config, never overwriting).
3. Open the window at once on a loading page, then start the server in the background
   and switch to the dashboard when it's healthy. Failure -> an error page with Retry.
4. While open, watch the server; if it stops, show the error page (Retry restarts it).
5. Closing the window (also during startup) or quitting (Cmd-Q) stops the server and
   logs "stopped". If the app is killed instead, the server notices and exits itself.

Runs on the main thread (Cocoa requires it); the server work runs on pywebview's
worker thread.
"""

from __future__ import annotations

import atexit
import fcntl
import logging
import threading
from pathlib import Path
from typing import IO, Any

from invoice_tracking.desktop.pages import ALREADY_OPEN_HTML, LOADING_HTML, TITLE, error_html
from invoice_tracking.desktop.process import ServerProcess, ServerStartError, start_server
from invoice_tracking.desktop.resources import defaults_dir
from invoice_tracking.settings import home_dir, logs_dir, seed_home

log = logging.getLogger(__name__)

WINDOW_SIZE = (1400, 900)
MIN_SIZE = (1000, 650)
#: How often the open window checks that the server is still running (seconds).
WATCH_INTERVAL = 1.0


def acquire_lock(path: Path) -> IO[str] | None:
    """Hold an exclusive lock on ``path`` for the life of the process; None if another
    instance holds it. Keep the returned handle open (closing it releases the lock)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = path.open("w")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        handle.close()
        return None
    return handle


class Desktop:
    """Connects the window to the server process. GUI calls go through ``window``
    (any object with ``load_html`` and ``load_url``), so this is testable without one."""

    def __init__(self, server: ServerProcess, *, watch_interval: float = WATCH_INTERVAL) -> None:
        self.server = server
        self.window: Any = None
        self.closing = threading.Event()
        self._watch_interval = watch_interval
        self._run_lock = threading.Lock()
        self._shutdown_lock = threading.Lock()
        self._shut_down = False

    def run(self) -> None:
        """Start the server, show the dashboard, then watch the server until the window
        closes. One run at a time (a Retry during a run is ignored)."""
        if not self._run_lock.acquire(blocking=False):
            return
        try:
            self._run()
        finally:
            self._run_lock.release()

    def _run(self) -> None:
        self.window.load_html(LOADING_HTML)
        try:
            ready = start_server(self.server, cancelled=self.closing.is_set)
        except ServerStartError as exc:
            log.warning("dashboard server failed to start: %s", exc)
            self._show_error(str(exc))
            return
        if not ready or self.closing.is_set():
            self.server.stop()
            return
        self.window.load_url(self.server.url)
        while not self.closing.wait(self._watch_interval):
            if not self.server.alive:
                log.warning("dashboard server stopped unexpectedly")
                self._show_error("the dashboard stopped unexpectedly")
                return

    def _show_error(self, message: str) -> None:
        self.server.stop()
        if not self.closing.is_set():
            self.window.load_html(error_html(message, self.server.log_path))

    def retry(self) -> None:
        """The error page's Retry button."""
        threading.Thread(target=self.run, name="dashboard-retry", daemon=True).start()

    def shutdown(self) -> None:
        """Stop the server and log it, once, however the app ends.

        Runs from the window's ``closing`` event, which fires both for the close button
        and for Quit (Cmd-Q). Quit matters: macOS ends the process straight after it, so
        the code after ``webview.start`` and ``atexit`` never run."""
        self.closing.set()
        with self._shutdown_lock:
            if self._shut_down:
                return
            self._shut_down = True
        self.server.stop()
        log.info("stopped")

    def on_closed(self) -> None:
        self.shutdown()


class Api:
    """What the window's JavaScript may call: only Retry."""

    def __init__(self, desktop: Desktop) -> None:
        self._desktop = desktop

    def retry(self) -> None:
        self._desktop.retry()


def _configure_logging(log_file: Path) -> None:
    """The app's own log: start/stop events only, never dashboard data."""
    log_file.parent.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        filename=log_file,
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )


def main() -> int:
    """Run the desktop app until its window closes."""
    import webview  # the GUI toolkit: only in the app process

    logs = logs_dir()
    _configure_logging(logs / "desktop.log")
    home = home_dir()
    lock = acquire_lock(home / "run" / "desktop.lock")
    if lock is None:
        log.info("already open; showing notice")
        webview.create_window(TITLE, html=ALREADY_OPEN_HTML, width=460, height=240)
        webview.start(debug=False)
        return 0

    try:
        seed_home(home, defaults_dir())
        server = ServerProcess(logs / "server.log")
        atexit.register(server.stop)
        desktop = Desktop(server)
        window = webview.create_window(
            TITLE,
            html=LOADING_HTML,
            js_api=Api(desktop),
            width=WINDOW_SIZE[0],
            height=WINDOW_SIZE[1],
            min_size=MIN_SIZE,
            text_select=True,  # names and addresses can be selected and copied
            zoomable=True,
        )
        if window is None:
            raise RuntimeError("the window couldn't be created")
        desktop.window = window
        # `closing` runs before the window closes, also on Quit; `closed` is the backup.
        window.events.closing += desktop.shutdown
        window.events.closed += desktop.on_closed
        log.info("starting")
        try:
            webview.start(desktop.run, debug=False)
        finally:
            desktop.shutdown()
    finally:
        lock.close()
    return 0
