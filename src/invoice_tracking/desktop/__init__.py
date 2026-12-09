"""The desktop app: a native window over the Streamlit dashboard (docs/DESKTOP_APP.md).

- ``launcher``: the app process. Takes the single-instance lock, opens the window, and
  starts, watches and stops the server.
- ``server``: the child process (``--serve``) running Streamlit on loopback; it exits
  by itself if the app process disappears.
- ``process``: starting, health-checking and stopping the child (no GUI, unit-tested).
- ``pages``: the loading, error and "already open" pages shown in the window.
- ``resources``: where bundled files are, in development and in the packaged app.

Run with ``invoice-tracking desktop`` (development) or ``python -m
invoice_tracking.desktop``. The dashboard itself is unchanged.
"""
