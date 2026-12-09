"""Entry point for the desktop app and its server child.

- no arguments: the app (window + server);
- ``--serve --port N``: the server child (started by the app, not by hand);
- ``--self-test``: without a window, (1) render the dashboard page once, then (2) start
  the server, check it answers and stop it. Exit 0, or 1 with the reason. Used by the
  build to check the packaged app has everything it needs.
"""

from __future__ import annotations

import argparse
import sys
import tempfile
from collections.abc import Sequence
from pathlib import Path

from invoice_tracking.desktop.process import ServerProcess, ServerStartError, start_server
from invoice_tracking.desktop.resources import app_script

#: Seconds allowed for one headless render of the dashboard page.
RENDER_TIMEOUT = 60


def render_check() -> str | None:
    """Run the dashboard page once, headless. None if it rendered; else the error.

    The server's health check doesn't run the page, so a module or data file missing from
    the packaged app would only show once the window opens. This runs it now."""
    from streamlit.testing.v1 import AppTest  # heavy: only when checking

    at = AppTest.from_file(str(app_script()), default_timeout=RENDER_TIMEOUT).run()
    if at.exception:
        return "; ".join(str(e.message) for e in at.exception)
    return None


def self_test(log_path: Path | None = None) -> int:
    """Render the page, then start the real server headless, wait for it, stop it."""
    log_path = log_path or Path(tempfile.gettempdir()) / "diverse-learners-tracking-self-test.log"
    if error := render_check():
        print(f"self-test failed: the dashboard page didn't render: {error}", file=sys.stderr)
        return 1
    server = ServerProcess(log_path)
    try:
        start_server(server, timeout=60)
    except ServerStartError as exc:
        print(f"self-test failed: {exc} (log: {log_path})", file=sys.stderr)
        return 1
    finally:
        server.stop()
    print("self-test ok")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="diverse-learners-tracking", description=__doc__)
    parser.add_argument("--serve", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--port", type=int, default=0, help=argparse.SUPPRESS)
    parser.add_argument("--self-test", action="store_true", help="check the app works")
    args, _ = parser.parse_known_args(argv)  # macOS may add its own arguments
    if args.serve:
        if args.port <= 0:
            parser.error("--serve needs --port")
        from invoice_tracking.desktop.server import serve

        serve(args.port)
        return 0
    if args.self_test:
        return self_test()
    from invoice_tracking.desktop.launcher import main as run_app

    return run_app()


if __name__ == "__main__":
    sys.exit(main())
