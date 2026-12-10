"""Reads the manager's macOS Calendar through EventKit (docs/adr/0009).

Requires the ``calendar`` extra (``pyobjc-framework-EventKit``) and macOS.

EventKit reads every account synced into Calendar.app (iCloud, "On My Mac", Google), so
the TutorBird lessons calendar, synced to Google Calendar, is read here once the Google
account is added in System Settings -> Internet Accounts with that calendar ticked
(docs/PAYMENTS.md section 5.3). Which calendars to read is set by
``INVOICE_TRACKING_CALENDAR_NAMES``.

Permissions: the first call shows the macOS prompt. Grant **Full Calendar Access** to the
app that runs Python (Terminal, VS Code, or the Python binary when run by launchd) in
System Settings -> Privacy & Security -> Calendars. If access was denied, turn it on
there: the app can't ask again.
"""

from __future__ import annotations

import threading
from collections.abc import Iterable, Sequence
from datetime import UTC, datetime
from typing import Any

from invoice_tracking.domain.models import RawCalendarEvent

#: ``EKEntityTypeEvent`` and the ``EKAuthorizationStatus`` values used here.
_ENTITY_EVENT = 0
_STATUS_NOT_DETERMINED = 0
_STATUS_FULL_ACCESS = 3  # "authorized" before macOS 14
_ACCESS_TIMEOUT_SECONDS = 120

_DENIED = (
    "Calendar access isn't allowed. Turn it on for the app running the tracker (Terminal, "
    "VS Code or DL Tracker) in System Settings -> Privacy & Security -> Calendars "
    "(Full Access), then try again."
)


class CalendarNotFoundError(LookupError):
    """A calendar named in ``INVOICE_TRACKING_CALENDAR_NAMES`` isn't in Calendar.app."""


class EventKitCalendarSource:
    """``CalendarSource`` backed by EventKit's ``EKEventStore``.

    Input: a time window and calendar names.
    Output: ``RawCalendarEvent`` models, including the event notes.
    Raises ``PermissionError`` when Full Calendar Access isn't granted, and
    ``CalendarNotFoundError`` when a named calendar doesn't exist.

    ``store`` is an already-built ``EKEventStore``-like object, injected by tests.
    """

    def __init__(self, store: Any | None = None) -> None:
        self._store = store

    def list_events(
        self, start: datetime, end: datetime, calendar_names: Sequence[str]
    ) -> Iterable[RawCalendarEvent]:
        if start.tzinfo is None or end.tzinfo is None:
            raise ValueError("start and end must be timezone-aware")
        store = self._event_store()
        if not self.request_access():
            raise PermissionError(_DENIED)
        calendars = [
            c for c in store.calendarsForEntityType_(_ENTITY_EVENT) if c.title() in calendar_names
        ]
        missing = sorted(set(calendar_names) - {c.title() for c in calendars})
        if missing:
            raise CalendarNotFoundError(
                f"{len(missing)} calendar name(s) in INVOICE_TRACKING_CALENDAR_NAMES "
                "aren't in the Calendar app. Check the spelling against the Calendar "
                "app's sidebar, and that the calendar is ticked there."
            )
        predicate = store.predicateForEventsWithStartDate_endDate_calendars_(
            _ns_date(start), _ns_date(end), calendars
        )
        events = [to_raw_event(e) for e in store.eventsMatchingPredicate_(predicate) or ()]
        return sorted(events, key=lambda e: (e.starts_at, e.event_id))

    def request_access(self) -> bool:
        """Ask for Full Calendar Access if not yet asked (shows the macOS prompt) and
        return whether it's granted."""
        store = self._event_store()
        status = int(self._authorization_status())
        if status == _STATUS_FULL_ACCESS:
            return True
        if status != _STATUS_NOT_DETERMINED:
            return False
        done = threading.Event()
        result: dict[str, bool] = {}

        def completion(granted: bool, error: Any) -> None:
            result["granted"] = bool(granted)
            done.set()

        if hasattr(store, "requestFullAccessToEventsWithCompletion_"):  # macOS 14+
            store.requestFullAccessToEventsWithCompletion_(completion)
        else:
            store.requestAccessToEntityType_completion_(_ENTITY_EVENT, completion)
        done.wait(_ACCESS_TIMEOUT_SECONDS)
        return result.get("granted", False)

    def _authorization_status(self) -> int:
        store = self._event_store()
        if hasattr(store, "authorizationStatusForEntityType_"):  # a test double
            return int(store.authorizationStatusForEntityType_(_ENTITY_EVENT))
        import EventKit

        return int(EventKit.EKEventStore.authorizationStatusForEntityType_(_ENTITY_EVENT))

    def _event_store(self) -> Any:
        if self._store is None:
            import EventKit

            self._store = EventKit.EKEventStore.alloc().init()
        return self._store


def to_raw_event(event: Any) -> RawCalendarEvent:
    """One ``EKEvent`` as a ``RawCalendarEvent``.

    A repeating event's occurrences share an ``eventIdentifier``, so the start time is
    added to make each occurrence's ID unique.
    """
    starts_at = _from_ns_date(event.startDate())
    identifier = str(event.eventIdentifier() or event.calendarItemIdentifier())
    return RawCalendarEvent(
        event_id=f"{identifier}@{int(starts_at.timestamp())}",
        calendar_name=str(event.calendar().title()),
        starts_at=starts_at,
        ends_at=_from_ns_date(event.endDate()),
        title=str(event.title() or ""),
        notes=str(event.notes()) if event.notes() is not None else None,
        all_day=bool(event.isAllDay()),
    )


def _ns_date(value: datetime) -> Any:
    from Foundation import NSDate

    return NSDate.dateWithTimeIntervalSince1970_(value.timestamp())


def _from_ns_date(value: Any) -> datetime:
    return datetime.fromtimestamp(float(value.timeIntervalSince1970()), tz=UTC)
