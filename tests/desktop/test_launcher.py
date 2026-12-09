"""The window logic with a fake window and fake server children (no GUI)."""

from __future__ import annotations

import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path

import pytest

from invoice_tracking.desktop.launcher import Api, Desktop, acquire_lock
from invoice_tracking.desktop.pages import LOADING_HTML, error_html
from invoice_tracking.desktop.process import ServerProcess
from tests.desktop.test_process import EXITS, HEALTHY, script


class FakeWindow:
    def __init__(self) -> None:
        self.shown: list[tuple[str, str]] = []

    def load_html(self, html: str) -> None:
        self.shown.append(("html", html))

    def load_url(self, url: str) -> None:
        self.shown.append(("url", url))


def _desktop(tmp_path: Path, command: Callable[[int], list[str]]) -> tuple[Desktop, FakeWindow]:
    server = ServerProcess(tmp_path / "server.log", command=command)
    desktop = Desktop(server, watch_interval=0.05)
    desktop.window = FakeWindow()
    return desktop, desktop.window


def _until(condition: Callable[[], bool], timeout: float = 10) -> None:
    deadline = time.monotonic() + timeout
    while not condition() and time.monotonic() < deadline:
        time.sleep(0.02)
    assert condition()


def test_loading_page_then_dashboard_then_closed(tmp_path: Path) -> None:
    desktop, window = _desktop(tmp_path, script(HEALTHY))
    runner = threading.Thread(target=desktop.run)
    runner.start()
    _until(lambda: any(kind == "url" for kind, _ in window.shown))
    assert window.shown[0] == ("html", LOADING_HTML)
    assert window.shown[1] == ("url", desktop.server.url)
    desktop.on_closed()
    runner.join(timeout=5)
    assert not runner.is_alive()
    assert not desktop.server.alive


def test_quit_stops_the_server_and_logs_it_once(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Quit (Cmd-Q) fires only the window's ``closing`` event before macOS ends the
    process; the close button fires ``closing`` then ``closed``. Either way: one stop,
    one "stopped" line."""
    desktop, window = _desktop(tmp_path, script(HEALTHY))
    runner = threading.Thread(target=desktop.run)
    runner.start()
    _until(lambda: any(kind == "url" for kind, _ in window.shown))
    with caplog.at_level("INFO", logger="invoice_tracking.desktop.launcher"):
        desktop.shutdown()  # closing
        assert not desktop.server.alive
        desktop.on_closed()  # closed
        desktop.shutdown()  # after webview.start returns
    runner.join(timeout=5)
    assert not runner.is_alive()
    assert [r.getMessage() for r in caplog.records] == ["stopped"]


def test_server_that_never_starts_shows_the_error_page(tmp_path: Path) -> None:
    desktop, window = _desktop(tmp_path, script(EXITS))
    desktop.run()
    kind, html = window.shown[-1]
    assert kind == "html"
    assert "couldn't start" in html
    assert str(tmp_path / "server.log") in html
    assert "Retry" in html


def test_server_dying_later_shows_the_error_page(tmp_path: Path) -> None:
    desktop, window = _desktop(tmp_path, script(HEALTHY))
    runner = threading.Thread(target=desktop.run)
    runner.start()
    _until(lambda: any(kind == "url" for kind, _ in window.shown))
    proc = desktop.server._proc
    assert proc is not None
    proc.kill()  # the server crashes while the dashboard is open
    runner.join(timeout=10)
    assert "stopped unexpectedly" in window.shown[-1][1]
    desktop.on_closed()


def test_closing_during_startup_leaves_no_server(tmp_path: Path) -> None:
    desktop, window = _desktop(tmp_path, script(HEALTHY))
    desktop.closing.set()  # closed before the server answered
    desktop.run()
    assert not desktop.server.alive
    assert all(kind == "html" for kind, _ in window.shown)


def test_retry_runs_again(tmp_path: Path) -> None:
    desktop, window = _desktop(tmp_path, script(HEALTHY))
    Api(desktop).retry()
    _until(lambda: any(kind == "url" for kind, _ in window.shown))
    desktop.on_closed()
    _until(lambda: not desktop.server.alive)


def test_error_page_escapes_what_it_shows(tmp_path: Path) -> None:
    html = error_html("<b>bad</b>", tmp_path / "<log>")
    assert "<b>bad</b>" not in html
    assert "&lt;b&gt;bad&lt;/b&gt;" in html


def test_second_instance_cannot_take_the_lock(tmp_path: Path) -> None:
    lock_file = tmp_path / "run" / "desktop.lock"
    first = acquire_lock(lock_file)
    assert first is not None
    other = subprocess.run(  # noqa: S603 (fixed argv)
        [
            sys.executable,
            "-c",
            "import sys; from pathlib import Path;"
            "from invoice_tracking.desktop.launcher import acquire_lock;"
            "sys.exit(0 if acquire_lock(Path(sys.argv[1])) is None else 1)",
            str(lock_file),
        ],
        check=False,
    )
    assert other.returncode == 0  # the other process was refused
    first.close()
    again = acquire_lock(lock_file)
    assert again is not None
    again.close()
