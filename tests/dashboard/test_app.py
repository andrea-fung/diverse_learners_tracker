"""Smoke test: the Streamlit page renders (with placeholder data) without exceptions."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from invoice_tracking.settings import Settings

pytest.importorskip("streamlit")
from streamlit.testing.v1 import AppTest

import invoice_tracking.dashboard.app as dashboard_app
from invoice_tracking.dashboard.view_model import InvoiceMatrix, MatrixCell


def test_dashboard_renders_placeholder(monkeypatch: pytest.MonkeyPatch, settings: Settings) -> None:
    monkeypatch.setenv("INVOICE_TRACKING_DB_PATH", str(settings.db_path))
    at = AppTest.from_file(str(Path(dashboard_app.__file__)), default_timeout=30).run()
    assert not at.exception
    titles = [m.value for m in at.markdown if 'class="it-title"' in m.value]
    assert titles
    assert "Diverse Learners Tracker" in titles[0]  # the gradient title
    assert [m.label for m in at.metric] == ["Invoices to send", "Awaiting review"]
    assert at.metric[0].value == str(dashboard_app._load().invoice_matrix.todo)
    assert not any("Last sync" in m.value or "Never synced" in m.value for m in at.markdown)
    assert 'class="it-banner"' in titles[0]
    assert [t.label for t in at.tabs] == ["Review queue", "Invoices", "Staff pay", "Operations"]
    staff = " ".join(m.value for m in at.markdown if "it-matrix" in m.value and "Staff" in m.value)
    assert "Morgan Teacher" in staff
    assert "rgba(52, 199, 123" in staff  # paid weeks are green
    assert "$30.00 still unpaid" in staff  # the hover text of a partly paid week
    assert "Blank: no lessons" not in staff  # the legend keeps Paid and Uncoloured only
    assert "Uncoloured: not (fully) paid yet" in staff
    assert "placeholder" in at.info[0].value


def test_dashboard_stops_when_the_data_has_not_moved(tmp_path: Path) -> None:
    """Old project-folder data and an empty home: say so, never show an empty database."""
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "invoice_tracking.db").write_bytes(b"")  # tmp_path is the start folder
    at = AppTest.from_file(str(Path(dashboard_app.__file__)), default_timeout=30).run()
    assert not at.exception
    assert any("home migrate" in e.value for e in at.error)
    assert not at.metric  # nothing else rendered


def test_invoices_tab_shows_the_matrix(monkeypatch: pytest.MonkeyPatch, settings: Settings) -> None:
    monkeypatch.setenv("INVOICE_TRACKING_DB_PATH", str(settings.db_path))
    at = AppTest.from_file(str(Path(dashboard_app.__file__)), default_timeout=30).run()
    (matrix,) = [
        m.value
        for m in at.markdown
        if 'class="it-matrix"' in m.value and '<th scope="col">Student</th>' in m.value
    ]
    assert '<th scope="row">Alex</th>' in matrix
    assert '<th scope="col">Aug 2026</th>' in matrix
    todo = dashboard_app.MATRIX_COLOURS[MatrixCell.TODO]
    invoiced = dashboard_app.MATRIX_COLOURS[MatrixCell.INVOICED]
    assert f'<td style="background:{todo}">TODO</td>' in matrix
    assert f'<td style="background:{invoiced}">INVOICED</td>' in matrix
    assert "<td></td>" in matrix  # no invoice due that month


def test_staff_matrix_escapes_names() -> None:
    from invoice_tracking.dashboard.view_model import StaffCell, StaffMatrix

    cell = StaffCell("$30.00", paid=False, detail='1.00 h, "unpaid"')
    html = dashboard_app._staff_matrix_html(
        StaffMatrix(weeks=(date(2026, 11, 2),), rows=(("<b>Kim</b>", (cell,)),))
    )
    assert "&lt;b&gt;Kim&lt;/b&gt;" in html
    assert "<b>" not in html
    assert 'title="1.00 h, &quot;unpaid&quot;"' in html
    assert "2 Nov" in html


def test_matrix_escapes_names() -> None:
    html = dashboard_app._matrix_html(
        InvoiceMatrix(months=(date(2026, 10, 1),), rows=(("<b>Kim</b>", (MatrixCell.TODO,)),))
    )
    assert "&lt;b&gt;Kim&lt;/b&gt;" in html
    assert "<b>" not in html
