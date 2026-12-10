"""In-memory fakes for the external-facing ports: TutorBird, email, calendar, clock."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from datetime import UTC, date, datetime

from invoice_tracking.domain.models import (
    Attendance,
    Invoice,
    OutgoingEmail,
    RawCalendarEvent,
    RawEmail,
    Student,
)
from tests.fakes.fixtures import load_models


class FakeTutorBirdSource:
    """``TutorBirdSource`` returning fixed records."""

    def __init__(
        self,
        students: Sequence[Student] = (),
        invoices: Sequence[Invoice] = (),
        attendance: Sequence[Attendance] = (),
    ) -> None:
        self.students = list(students)
        self.invoices = list(invoices)
        self.attendance = list(attendance)

    @classmethod
    def from_fixtures(cls) -> FakeTutorBirdSource:
        return cls(
            load_models("tutorbird/students.json", Student),
            load_models("tutorbird/invoices.json", Invoice),
        )

    @property
    def name(self) -> str:
        return "fake_tutorbird"

    def fetch_students(self) -> Iterable[Student]:
        return list(self.students)

    def fetch_invoices(self, since: date | None = None) -> Iterable[Invoice]:
        return [i for i in self.invoices if since is None or i.issued_on >= since]

    def fetch_attendance(self) -> Iterable[Attendance]:
        return list(self.attendance)


class FakeEmailReader:
    """``EmailReader`` over a fixed list of sent messages, and of received payment emails."""

    def __init__(
        self, messages: Sequence[RawEmail] = (), payment_emails: Sequence[RawEmail] = ()
    ) -> None:
        self.messages = list(messages)
        self.payment_emails = list(payment_emails)
        self.payment_queries: list[str] = []

    @classmethod
    def from_fixtures(cls) -> FakeEmailReader:
        return cls(load_models("emails/sent_messages.json", RawEmail))

    def list_sent_messages(self, since: datetime, query: str | None = None) -> Iterable[RawEmail]:
        return [m for m in self.messages if m.sent_at >= since]

    def list_payment_emails(self, since: datetime, query: str) -> Iterable[RawEmail]:
        self.payment_queries.append(query)
        return [m for m in self.payment_emails if m.sent_at >= since]

    def get_messages(self, message_ids: Iterable[str]) -> list[RawEmail]:
        wanted = set(message_ids)
        return [m for m in self.messages if m.message_id in wanted]


class FakeEmailSender:
    """``EmailSender`` that records messages instead of sending. Can be told to fail."""

    def __init__(self, *, fail: bool = False) -> None:
        self.sent: list[OutgoingEmail] = []
        self.fail = fail

    def send(self, message: OutgoingEmail) -> str:
        if self.fail:
            raise ConnectionError("fake send failure")
        self.sent.append(message)
        return f"fake-sent-{len(self.sent)}"


class FakeCalendarSource:
    """``CalendarSource`` over a fixed list of events."""

    def __init__(self, events: Sequence[RawCalendarEvent] = ()) -> None:
        self.events = list(events)

    @classmethod
    def from_fixtures(cls) -> FakeCalendarSource:
        return cls(load_models("calendar/events.json", RawCalendarEvent))

    def list_events(
        self, start: datetime, end: datetime, calendar_names: Sequence[str]
    ) -> Iterable[RawCalendarEvent]:
        return [
            e
            for e in self.events
            if e.calendar_name in calendar_names and e.starts_at < end and e.ends_at > start
        ]


class FakeClock:
    """``Clock`` frozen at a given moment (settable)."""

    def __init__(self, now: datetime | None = None) -> None:
        self.current = now or datetime(2026, 11, 12, 12, 0, tzinfo=UTC)

    def now(self) -> datetime:
        return self.current

    def today(self) -> date:
        return self.current.date()
