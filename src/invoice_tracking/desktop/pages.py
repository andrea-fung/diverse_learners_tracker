"""The pages the window shows before (or instead of) the dashboard. Inline HTML in the
dashboard's palette; every inserted value is escaped."""

from __future__ import annotations

from html import escape
from pathlib import Path

TITLE = "Invoice & Staff Payment Tracker"

_STYLE = """
<style>
  :root { --violet:#6D5DF6; --coral:#FF7A6B; --ink:#1f1b3a; --muted:#6b6785; --bg:#faf9ff; }
  @media (prefers-color-scheme: dark) {
    :root { --ink:#eeeaff; --muted:#a9a4c7; --bg:#15131f; }
  }
  html, body { height:100%; margin:0; }
  body { display:flex; align-items:center; justify-content:center; background:var(--bg);
         color:var(--ink); font:15px -apple-system, BlinkMacSystemFont, sans-serif; }
  .box { text-align:center; max-width:520px; padding:24px; }
  h1 { font-size:26px; margin:0 0 8px;
       background:linear-gradient(90deg, var(--violet), var(--coral));
       -webkit-background-clip:text; background-clip:text; color:transparent; }
  p { color:var(--muted); line-height:1.5; }
  code { font-size:13px; word-break:break-all; }
  .spin { width:34px; height:34px; margin:22px auto 0; border-radius:50%;
          border:3px solid rgba(109,93,246,.2); border-top-color:var(--violet);
          animation:spin .9s linear infinite; }
  @keyframes spin { to { transform:rotate(360deg); } }
  button { margin-top:16px; padding:9px 22px; border:0; border-radius:8px; cursor:pointer;
           background:var(--violet); color:#fff; font:inherit; }
</style>
"""


def _page(body: str) -> str:
    head = f'<meta charset="utf-8">{_STYLE}'
    return f"<!doctype html><html><head>{head}</head><body>{body}</body></html>"


LOADING_HTML = _page(
    f'<div class="box"><h1>{escape(TITLE)}</h1><p>Opening the dashboard…</p>'
    '<div class="spin"></div></div>'
)

ALREADY_OPEN_HTML = _page(
    f'<div class="box"><h1>{escape(TITLE)}</h1>'
    "<p>The tracker is already open in another window. Close this one.</p></div>"
)


def error_html(message: str, log_path: Path) -> str:
    """The dashboard couldn't start, or stopped: what happened, where the log is, and a
    Retry button (calls the window's ``retry`` API)."""
    return _page(
        f'<div class="box"><h1>{escape(TITLE)}</h1>'
        f"<p>The dashboard couldn't start: {escape(message)}.</p>"
        f"<p>Details are in the log:<br><code>{escape(str(log_path))}</code></p>"
        '<button onclick="window.pywebview.api.retry()">Retry</button></div>'
    )
