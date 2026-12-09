"""Start, health-check and stop the dashboard server process (no GUI).

The server is a child process: the app re-launched with ``--serve`` (packaged) or
``python -m invoice_tracking.desktop --serve`` (development). ``sys.executable -m
streamlit`` doesn't exist inside a PyInstaller build, so the child always runs
Streamlit in-process (``server.py``).

- Port: the OS picks a free loopback port; if the child dies during startup (e.g. the
  port was taken in between), ``start_server`` tries again on a new one.
- Ready: ``/_stcore/health`` answers ``ok``.
- Stop: SIGTERM, then SIGKILL after a grace period. Never leaves a server running.
"""

from __future__ import annotations

import contextlib
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path

from invoice_tracking.desktop.resources import is_frozen

HEALTH_PATH = "/_stcore/health"
#: Rotate the server log when it grows past this on start.
MAX_LOG_BYTES = 5 * 1024 * 1024


class ServerStartError(RuntimeError):
    """The dashboard server didn't start. The message is safe to show the user."""


def free_port() -> int:
    """A port that is free on the loopback interface right now."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        port: int = sock.getsockname()[1]
        return port


def server_command(port: int) -> list[str]:
    """The command that runs the dashboard server on ``port``."""
    if is_frozen():
        return [sys.executable, "--serve", "--port", str(port)]
    return [sys.executable, "-m", "invoice_tracking.desktop", "--serve", "--port", str(port)]


def _rotate(log_path: Path) -> None:
    if log_path.exists() and log_path.stat().st_size > MAX_LOG_BYTES:
        log_path.replace(log_path.with_suffix(log_path.suffix + ".1"))


class ServerProcess:
    """One dashboard server child. ``start`` may be called again after ``stop``."""

    def __init__(
        self,
        log_path: Path,
        *,
        command: Callable[[int], list[str]] = server_command,
        pick_port: Callable[[], int] = free_port,
    ) -> None:
        self._log_path = log_path
        self._command = command
        self._pick_port = pick_port
        self._proc: subprocess.Popen[bytes] | None = None
        self.port: int | None = None

    @property
    def url(self) -> str:
        if self.port is None:
            raise RuntimeError("the server hasn't been started")
        return f"http://127.0.0.1:{self.port}/"

    @property
    def alive(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    @property
    def log_path(self) -> Path:
        return self._log_path

    def start(self) -> None:
        """Start a child on a fresh port (stopping any previous one first)."""
        self.stop()
        self.port = self._pick_port()
        self._log_path.parent.mkdir(parents=True, exist_ok=True)
        _rotate(self._log_path)
        with self._log_path.open("ab") as log:  # the child keeps its own copy of the handle
            self._proc = subprocess.Popen(  # noqa: S603 (fixed argv, no shell)
                self._command(self.port),
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
            )

    def healthy(self) -> bool:
        """One health check: the server answers ``ok``."""
        try:
            with urllib.request.urlopen(  # noqa: S310 (loopback http URL built here)
                self.url.rstrip("/") + HEALTH_PATH, timeout=1
            ) as response:
                return bool(response.read().strip() == b"ok")
        except (urllib.error.URLError, OSError):
            return False

    def wait_healthy(
        self,
        timeout: float = 30.0,
        interval: float = 0.1,
        cancelled: Callable[[], bool] = lambda: False,
    ) -> bool:
        """Wait until the server is ready. False if it exited or ``cancelled()``;
        raises ``ServerStartError`` after ``timeout`` seconds."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if cancelled() or not self.alive:
                return False
            if self.healthy():
                return True
            time.sleep(interval)
        raise ServerStartError(f"the dashboard didn't start within {timeout:.0f} seconds")

    def stop(self, grace: float = 5.0) -> None:
        """SIGTERM, wait ``grace`` seconds, then SIGKILL. Safe to call repeatedly."""
        proc, self._proc = self._proc, None
        if proc is None:
            return
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=grace)
            except subprocess.TimeoutExpired:
                proc.kill()
        with contextlib.suppress(subprocess.TimeoutExpired):
            proc.wait(timeout=grace)


def start_server(
    server: ServerProcess,
    *,
    attempts: int = 3,
    timeout: float = 30.0,
    interval: float = 0.1,
    cancelled: Callable[[], bool] = lambda: False,
) -> bool:
    """Start ``server`` and wait until it's ready, on a new port each attempt if the
    child exits during startup. True when ready; False if ``cancelled()`` (the server
    is stopped). Raises ``ServerStartError`` (the server stopped) otherwise."""
    for _ in range(attempts):
        server.start()
        try:
            if server.wait_healthy(timeout=timeout, interval=interval, cancelled=cancelled):
                return True
        except ServerStartError:
            server.stop()
            raise
        server.stop()
        if cancelled():
            return False
    raise ServerStartError(f"the dashboard stopped while starting ({attempts} tries)")
