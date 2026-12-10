# The test doubles mimic EventKit's Objective-C method names.
# ruff: noqa: N802
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from invoice_tracking.connectors.calendar import eventkit
from invoice_tracking.connectors.calendar.eventkit import (
    CalendarNotFoundError,
    EventKitCalendarSource,
)
from tests.fakes import FakeCalendarSource


def test_fake_calendar_filters_window_and_calendar() -> None:
    cal = FakeCalendarSource.from_fixtures()
    start = datetime(2026, 11, 4, tzinfo=UTC)
    end = datetime(2026, 11, 6, tzinfo=UTC)
    assert {e.event_id for e in cal.list_events(start, end, ["Lessons"])} == {
        "evt-fake-002",
        "evt-fake-003",
        "evt-fake-004",
    }
    assert list(cal.list_events(start, end, ["Work"])) == []


class _NSDate:
    def __init__(self, value: datetime) -> None:
        self._value = value

    def timeIntervalSince1970(self) -> float:
        return self._value.timestamp()


class _Calendar:
    def __init__(self, title: str) -> None:
        self._title = title

    def title(self) -> str:
        return self._title


class _Event:
    def __init__(self, ident: str, start: datetime, title: str, cal: _Calendar) -> None:
        self._ident, self._start, self._title, self._cal = ident, start, title, cal

    def eventIdentifier(self) -> str:
        return self._ident

    def calendarItemIdentifier(self) -> str:
        return "item-" + self._ident

    def startDate(self) -> _NSDate:
        return _NSDate(self._start)

    def endDate(self) -> _NSDate:
        return _NSDate(self._start + timedelta(hours=1))

    def title(self) -> str:
        return self._title

    def notes(self) -> str | None:
        return "- Alex Example"

    def isAllDay(self) -> bool:
        return False

    def calendar(self) -> _Calendar:
        return self._cal


LESSONS = _Calendar("Lessons")
OTHER = _Calendar("Other")


class _Store:
    def __init__(self, status: int = 3, *, grant: bool = True) -> None:
        self.status = status
        self.grant = grant
        self.requested = False
        self.calendars: list[_Calendar] = []

    def authorizationStatusForEntityType_(self, entity: int) -> int:
        return self.status

    def requestFullAccessToEventsWithCompletion_(self, completion: Any) -> None:
        self.requested = True
        completion(self.grant, None)

    def calendarsForEntityType_(self, entity: int) -> list[_Calendar]:
        return [LESSONS, OTHER]

    def predicateForEventsWithStartDate_endDate_calendars_(
        self, start: Any, end: Any, calendars: list[_Calendar]
    ) -> list[_Calendar]:
        self.calendars = calendars
        return calendars

    def eventsMatchingPredicate_(self, predicate: Any) -> list[_Event]:
        later = datetime(2026, 11, 5, 16, tzinfo=UTC)
        earlier = datetime(2026, 11, 3, 16, tzinfo=UTC)
        return [
            _Event("repeat", later, "Alex Example (Lesson)", LESSONS),
            _Event("repeat", earlier, "Alex Example (Lesson)", LESSONS),
        ]


@pytest.fixture(autouse=True)
def _no_foundation(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(eventkit, "_ns_date", lambda value: value)


NOV1 = datetime(2026, 11, 1, tzinfo=UTC)
NOV9 = datetime(2026, 11, 9, tzinfo=UTC)


def test_lists_only_the_named_calendars_events_oldest_first() -> None:
    store = _Store()
    events = list(EventKitCalendarSource(store).list_events(NOV1, NOV9, ["Lessons"]))
    assert store.calendars == [LESSONS]
    assert [e.starts_at.day for e in events] == [3, 5]
    first = events[0]
    assert first.calendar_name == "Lessons"
    assert first.title == "Alex Example (Lesson)"
    assert first.notes == "- Alex Example"
    assert first.ends_at - first.starts_at == timedelta(hours=1)
    assert not first.all_day
    assert events[0].event_id != events[1].event_id  # a repeating event's occurrences


def test_missing_calendar_name_is_an_error_without_the_name() -> None:
    with pytest.raises(CalendarNotFoundError) as caught:
        list(EventKitCalendarSource(_Store()).list_events(NOV1, NOV9, ["Private Name"]))
    assert "Private Name" not in str(caught.value)


def test_asks_for_access_when_not_yet_asked() -> None:
    store = _Store(status=0)
    assert EventKitCalendarSource(store).request_access()
    assert store.requested


@pytest.mark.parametrize(("status", "grant"), [(0, False), (2, True)])
def test_no_access_raises_permission_error(status: int, grant: bool) -> None:
    with pytest.raises(PermissionError, match="Privacy & Security"):
        list(
            EventKitCalendarSource(_Store(status, grant=grant)).list_events(NOV1, NOV9, ["Lessons"])
        )


def test_rejects_naive_times() -> None:
    with pytest.raises(ValueError, match="timezone"):
        list(EventKitCalendarSource(_Store()).list_events(datetime(2026, 11, 1), NOV9, ["Lessons"]))
