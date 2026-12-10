"""Port for TutorBird data.

TutorBird has no public API or MCP server (docs/adr/0002), so this interface hides
*how* the data arrives: Zapier Tables, a CSV export, a Google Sheet, or a future
API/MCP server. Swapping the source must not change anything downstream.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import date
from typing import Protocol, runtime_checkable

from invoice_tracking.domain.models import Attendance, Invoice, Student


@runtime_checkable
class TutorBirdSource(Protocol):
    """Read-only access to TutorBird students and invoices (payments are not tracked).

    Implementations must:
    - return validated domain models whose ``source`` field holds the TutorBird
      ID as ``source_id``, so storage can upsert idempotently;
    - be safe to call repeatedly (re-reading the same records is expected);
    - never log personal data.
    """

    @property
    def name(self) -> str:
        """Short identifier used in logs and sync reports, e.g. ``"zapier_tables"``."""
        ...

    def fetch_students(self) -> Iterable[Student]:
        """All students known to the source."""
        ...

    def fetch_invoices(self, since: date | None = None) -> Iterable[Invoice]:
        """Invoices issued on or after ``since`` (all, if ``None``)."""
        ...

    def fetch_attendance(self) -> Iterable[Attendance]:
        """Each student's attendance per lesson (empty if the source has none)."""
        ...
