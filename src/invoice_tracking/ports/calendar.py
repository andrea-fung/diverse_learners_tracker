"""Port for the manager's calendar (staff payment notes live here, docs/adr/0009)."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from datetime import datetime
from typing import Protocol, runtime_checkable

from invoice_tracking.domain.models import RawCalendarEvent


@runtime_checkable
class CalendarSource(Protocol):
    """Read-only access to calendar events, including their notes."""

    def list_events(
        self, start: datetime, end: datetime, calendar_names: Sequence[str]
    ) -> Iterable[RawCalendarEvent]:
        """Events overlapping ``[start, end)`` in the named calendars.

        Raises ``PermissionError`` if the OS has not granted calendar access.
        """
        ...
