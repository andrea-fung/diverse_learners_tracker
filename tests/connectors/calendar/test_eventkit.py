from __future__ import annotations

from datetime import UTC, datetime

from invoice_tracking.connectors.calendar.eventkit import EventKitCalendarSource
from tests.fakes import FakeCalendarSource
from tests.todo import todo


def test_fake_calendar_filters_window_and_calendar() -> None:
    cal = FakeCalendarSource.from_fixtures()
    start = datetime(2026, 11, 4, tzinfo=UTC)
    end = datetime(2026, 11, 6, tzinfo=UTC)
    assert {e.event_id for e in cal.list_events(start, end, ["Personal"])} == {
        "evt-fake-002",
        "evt-fake-003",
    }
    assert list(cal.list_events(start, end, ["Work"])) == []


@todo
def test_eventkit_lists_events() -> None:
    start = datetime(2026, 11, 1, tzinfo=UTC)
    list(EventKitCalendarSource().list_events(start, start, ["Personal"]))
