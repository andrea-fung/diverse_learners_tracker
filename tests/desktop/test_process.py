"""Server lifecycle with fake child processes (tiny Python scripts, no Streamlit)."""

from __future__ import annotations

import socket
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from invoice_tracking.desktop.process import (
    MAX_LOG_BYTES,
    ServerProcess,
    ServerStartError,
    free_port,
    server_command,
    start_server,
)

#: Answers /_stcore/health with "ok" on the port given as its argument.
HEALTHY = """
import sys, http.server as h
class H(h.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200); self.end_headers(); self.wfile.write(b"ok")
    def log_message(self, *args): pass
h.HTTPServer(("127.0.0.1", int(sys.argv[1])), H).serve_forever()
"""
EXITS = "import sys; sys.exit(3)"
NEVER_READY = "import time; time.sleep(60)"
#: Ignores SIGTERM, and says so by creating the file named in its second argument.
IGNORES_TERM = """
import signal, sys, time, pathlib
signal.signal(signal.SIGTERM, signal.SIG_IGN)
pathlib.Path(sys.argv[2]).touch()
time.sleep(60)
"""


def script(source: str, *extra: str) -> Callable[[int], list[str]]:
    return lambda port: [sys.executable, "-c", source, str(port), *extra]


@pytest.fixture
def log_path(tmp_path: Path) -> Path:
    return tmp_path / "logs" / "server.log"


@pytest.fixture
def servers() -> Iterator[list[ServerProcess]]:
    """Every server a test makes is stopped afterwards, whatever happens."""
    made: list[ServerProcess] = []
    yield made
    for server in made:
        server.stop(grace=0.5)


def make(servers: list[ServerProcess], log_path: Path, **kwargs: object) -> ServerProcess:
    server = ServerProcess(log_path, **kwargs)  # type: ignore[arg-type]
    servers.append(server)
    return server


def test_free_port_is_a_loopback_port_nobody_uses() -> None:
    port = free_port()
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", port))  # still free


def test_server_command_in_development() -> None:
    assert server_command(8123) == [
        sys.executable, "-m", "invoice_tracking.desktop", "--serve", "--port", "8123",
    ]  # fmt: skip


def test_healthy_server_is_ready(servers: list[ServerProcess], log_path: Path) -> None:
    server = make(servers, log_path, command=script(HEALTHY))
    assert start_server(server, timeout=10, interval=0.05)
    assert server.alive
    assert server.url == f"http://127.0.0.1:{server.port}/"
    assert log_path.exists()
    server.stop()
    assert not server.alive


def test_child_that_keeps_dying_is_retried_then_reported(
    servers: list[ServerProcess], log_path: Path
) -> None:
    ports: list[int] = []

    def pick() -> int:
        ports.append(free_port())
        return ports[-1]

    server = make(servers, log_path, command=script(EXITS), pick_port=pick)
    with pytest.raises(ServerStartError, match="3 tries"):
        start_server(server, attempts=3, timeout=10, interval=0.05)
    assert len(ports) == 3  # a new port each try
    assert not server.alive


def test_port_taken_retries_on_a_new_port(servers: list[ServerProcess], log_path: Path) -> None:
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        taken.listen()
        busy = taken.getsockname()[1]
        ports = iter([busy, free_port()])
        server = make(servers, log_path, command=script(HEALTHY), pick_port=lambda: next(ports))
        assert start_server(server, timeout=10, interval=0.05)
        assert server.port != busy


def test_timeout_stops_the_server(servers: list[ServerProcess], log_path: Path) -> None:
    server = make(servers, log_path, command=script(NEVER_READY))
    with pytest.raises(ServerStartError, match="didn't start within"):
        start_server(server, timeout=0.5, interval=0.05)
    assert not server.alive


def test_cancel_during_startup_stops_the_server(
    servers: list[ServerProcess], log_path: Path
) -> None:
    server = make(servers, log_path, command=script(NEVER_READY))
    assert not start_server(server, timeout=10, interval=0.05, cancelled=lambda: True)
    assert not server.alive


def test_stop_kills_a_server_that_ignores_sigterm(
    servers: list[ServerProcess], log_path: Path, tmp_path: Path
) -> None:
    ready = tmp_path / "ready"
    server = make(servers, log_path, command=script(IGNORES_TERM, str(ready)))
    server.start()
    deadline = time.monotonic() + 10
    while not ready.exists() and time.monotonic() < deadline:
        time.sleep(0.02)
    assert ready.exists()
    started = time.monotonic()
    server.stop(grace=0.3)
    assert not server.alive
    assert time.monotonic() - started < 5


def test_stop_is_safe_to_repeat(servers: list[ServerProcess], log_path: Path) -> None:
    server = make(servers, log_path, command=script(EXITS))
    server.stop()
    server.start()
    server.stop()
    server.stop()


def test_big_log_is_rotated_on_start(servers: list[ServerProcess], log_path: Path) -> None:
    log_path.parent.mkdir(parents=True)
    log_path.write_bytes(b"x" * (MAX_LOG_BYTES + 1))
    server = make(servers, log_path, command=script(EXITS))
    server.start()
    server.stop()
    assert log_path.with_suffix(".log.1").stat().st_size == MAX_LOG_BYTES + 1
    assert log_path.stat().st_size < MAX_LOG_BYTES
