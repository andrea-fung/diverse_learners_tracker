"""Reads the manager's macOS Calendar (iCloud or "On My Mac") through EventKit.

Requires the ``calendar`` extra (``pyobjc-framework-EventKit``) and macOS.

Permissions: the first call triggers the macOS prompt. Grant **Full Calendar
Access** to the app that runs Python (Terminal, iTerm, VS Code, or the Python
binary when run by launchd) in System Settings -> Privacy & Security -> Calendars.
If access was denied, re-enable it there. The app cannot re-prompt.

EventKit reads every account synced into Calendar.app, so iCloud and local
calendars behave identically. Which calendars to scan is set by
``INVOICE_TRACKING_CALENDAR_NAMES``.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from datetime import datetime

from invoice_tracking.domain.models import RawCalendarEvent


class EventKitCalendarSource:
    """``CalendarSource`` backed by EventKit's ``EKEventStore``.

    Input: a time window and calendar names.
    Output: ``RawCalendarEvent`` models including the event ``notes`` field.
    Raises ``PermissionError`` when Full Calendar Access has not been granted.
    """

    def list_events(
        self, start: datetime, end: datetime, calendar_names: Sequence[str]
    ) -> Iterable[RawCalendarEvent]:
        raise NotImplementedError(
            "TODO(task: calendar): EKEventStore.requestFullAccessToEventsWithCompletion_, "
            "predicateForEventsWithStartDate_endDate_calendars_, map EKEvent -> RawCalendarEvent"
        )

    def request_access(self) -> bool:
        """Trigger the macOS permission prompt. Returns True if access is granted."""
        raise NotImplementedError("TODO(task: calendar): request full access and wait for reply")
