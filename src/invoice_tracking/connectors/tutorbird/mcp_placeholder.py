"""Placeholder for a future TutorBird MCP server or public API.

As of 2026-11 TutorBird offers neither (docs/adr/0002). If one appears, implement
it here behind ``TutorBirdSource``, and nothing downstream needs to change.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import date

from invoice_tracking.domain.models import Attendance, Invoice, Student


class McpTutorBirdSource:
    """``TutorBirdSource`` for a hypothetical TutorBird MCP server or API."""

    @property
    def name(self) -> str:
        return "tutorbird_mcp"

    def fetch_students(self) -> Iterable[Student]:
        raise NotImplementedError("TutorBird has no MCP server or API yet")

    def fetch_invoices(self, since: date | None = None) -> Iterable[Invoice]:
        raise NotImplementedError("TutorBird has no MCP server or API yet")

    def fetch_attendance(self) -> Iterable[Attendance]:
        raise NotImplementedError("TutorBird has no MCP server or API yet")
