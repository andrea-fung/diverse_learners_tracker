"""Smoke test: the Streamlit page renders (with placeholder data) without exceptions."""

from __future__ import annotations

from pathlib import Path

import pytest

from invoice_tracking.settings import Settings

pytest.importorskip("streamlit")
from streamlit.testing.v1 import AppTest

import invoice_tracking.dashboard.app as dashboard_app


def test_dashboard_renders_placeholder(monkeypatch: pytest.MonkeyPatch, settings: Settings) -> None:
    monkeypatch.setenv("INVOICE_TRACKING_DB_PATH", str(settings.db_path))
    at = AppTest.from_file(str(Path(dashboard_app.__file__)), default_timeout=30).run()
    assert not at.exception
    titles = [m.value for m in at.markdown if 'class="it-title"' in m.value]
    assert titles
    assert "Invoice &amp; staff payment tracker" in titles[0]  # the gradient title
    assert [m.label for m in at.metric] == [
        "Invoices overdue",
        "Staff payments overdue",
        "Awaiting review",
    ]
    assert "placeholder" in at.info[0].value


def test_dashboard_stops_when_the_data_has_not_moved(tmp_path: Path) -> None:
    """Old project-folder data and an empty home: say so, never show an empty database."""
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "invoice_tracking.db").write_bytes(b"")  # tmp_path is the start folder
    at = AppTest.from_file(str(Path(dashboard_app.__file__)), default_timeout=30).run()
    assert not at.exception
    assert any("home migrate" in e.value for e in at.error)
    assert not at.metric  # nothing else rendered
