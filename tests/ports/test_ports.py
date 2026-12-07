"""Every fake and every real connector satisfies its port.

``isinstance`` checks method presence at runtime. The annotated assignments below
make mypy check full signatures.
"""

from __future__ import annotations

from pathlib import Path

from pydantic import SecretStr
from sqlalchemy import Engine

from invoice_tracking.connectors.calendar.eventkit import EventKitCalendarSource
from invoice_tracking.connectors.email.gmail_reader import GmailReader
from invoice_tracking.connectors.email.gmail_sender import GmailSender
from invoice_tracking.connectors.tutorbird.mcp_placeholder import McpTutorBirdSource
from invoice_tracking.connectors.tutorbird.sheets_relay import SheetsRelaySource
from invoice_tracking.connectors.tutorbird.zapier_tables import ZapierTableIds, ZapierTablesSource
from invoice_tracking.ports import (
    CalendarSource,
    Clock,
    EmailReader,
    EmailSender,
    Repository,
    ReviewDecisions,
    SystemClock,
    TutorBirdSource,
)
from invoice_tracking.services.reminders import RefusingSender
from invoice_tracking.storage.sqlite_repository import SqliteRepository
from tests.fakes import (
    FakeCalendarSource,
    FakeClock,
    FakeEmailReader,
    FakeEmailSender,
    FakeTutorBirdSource,
    InMemoryRepository,
)


def test_fakes_satisfy_ports() -> None:
    tutorbird: TutorBirdSource = FakeTutorBirdSource()
    reader: EmailReader = FakeEmailReader()
    sender: EmailSender = FakeEmailSender()
    calendar: CalendarSource = FakeCalendarSource()
    clock: Clock = FakeClock()
    repo: Repository = InMemoryRepository()
    review: ReviewDecisions = InMemoryRepository()
    for obj, port in [
        (tutorbird, TutorBirdSource),
        (reader, EmailReader),
        (sender, EmailSender),
        (calendar, CalendarSource),
        (clock, Clock),
        (repo, Repository),
        (review, ReviewDecisions),
    ]:
        assert isinstance(obj, port)


def test_real_adapters_satisfy_ports(tmp_path: Path, engine: Engine) -> None:
    secret = SecretStr("x")
    sources: list[TutorBirdSource] = [
        ZapierTablesSource(
            bridge_dir=tmp_path,
            table_ids=ZapierTableIds("t1", "t3"),
            client_id=secret,
            client_secret=secret,
        ),
        SheetsRelaySource("sheet-id"),
        McpTutorBirdSource(),
    ]
    assert all(isinstance(s, TutorBirdSource) for s in sources)
    assert len({s.name for s in sources}) == len(sources)

    reader: EmailReader = GmailReader(client_secrets_path=tmp_path, token_path=tmp_path)
    sender: EmailSender = GmailSender(client_secrets_path=tmp_path, token_path=tmp_path)
    refusing: EmailSender = RefusingSender()
    calendar: CalendarSource = EventKitCalendarSource()
    repo: Repository = SqliteRepository(engine)
    review: ReviewDecisions = SqliteRepository(engine)
    clock: Clock = SystemClock()
    for obj in (reader, sender, refusing, calendar, repo, review, clock):
        assert obj is not None


def test_system_clock_is_timezone_aware() -> None:
    assert SystemClock().now().tzinfo is not None
