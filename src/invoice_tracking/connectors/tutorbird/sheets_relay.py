"""Fallback TutorBird source: Zapier writes rows to a Google Sheet.

Only needed if the Zapier Tables + SDK route stops working, or Zapier starts
billing Tables steps as tasks. Costs 1 Zapier task per relayed record (still
inside the free plan at under ~80 records a month). Would use a separate
``spreadsheets.readonly`` OAuth token.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import date

from invoice_tracking.domain.models import Attendance, Invoice, Student


class SheetsRelaySource:
    """``TutorBirdSource`` over a Google Sheet with one tab per Zap. Not built yet."""

    def __init__(self, spreadsheet_id: str) -> None:
        self._spreadsheet_id = spreadsheet_id

    @property
    def name(self) -> str:
        return "tutorbird_sheets"

    def fetch_students(self) -> Iterable[Student]:
        raise NotImplementedError("Fallback only: build if the Zapier Tables route is retired")

    def fetch_invoices(self, since: date | None = None) -> Iterable[Invoice]:
        raise NotImplementedError("Fallback only: build if the Zapier Tables route is retired")

    def fetch_attendance(self) -> Iterable[Attendance]:
        raise NotImplementedError("Fallback only: build if the Zapier Tables route is retired")
