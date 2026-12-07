"""SyncService with fake sources and the in-memory repository. Fictional data only."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, datetime, timedelta

import pytest

from invoice_tracking.connectors.email.oauth import GmailAuthError
from invoice_tracking.connectors.tutorbird.zapier_tables import TutorBirdSourceError
from invoice_tracking.domain.enums import ReviewDecision
from invoice_tracking.domain.models import Invoice, RawEmail, Student
from invoice_tracking.matching.matcher import FuzzyMatcher
from invoice_tracking.parsers.calendar_parser import CalendarPaymentParser
from invoice_tracking.parsers.email_parser import EmailInvoiceParser
from invoice_tracking.ports.repository import UpsertResult
from invoice_tracking.services.sync import NOT_CONFIGURED, SyncReport, SyncService
from invoice_tracking.settings import Settings, load_config
from tests.fakes import (
    FakeCalendarSource,
    FakeClock,
    FakeEmailReader,
    FakeTutorBirdSource,
    InMemoryRepository,
)


class _SpyEmailReader(FakeEmailReader):
    """Records the ``since`` of each call."""

    def __init__(self) -> None:
        super().__init__(FakeEmailReader.from_fixtures().messages)
        self.since: list[datetime] = []

    def list_sent_messages(self, since: datetime, query: str | None = None) -> Iterable[RawEmail]:
        self.since.append(since)
        return super().list_sent_messages(since, query)


class _BrokenTutorBird(FakeTutorBirdSource):
    def __init__(self, error: Exception) -> None:
        super().__init__()
        self.error = error

    def fetch_students(self) -> Iterable[Student]:
        raise self.error

    def fetch_invoices(self, since: object = None) -> Iterable[Invoice]:
        raise self.error


def _service(
    settings: Settings,
    repo: InMemoryRepository,
    clock: FakeClock,
    *,
    tutorbird: FakeTutorBirdSource | None = None,
    email_reader: FakeEmailReader | None = None,
    with_calendar: bool = False,
    calendar_names: list[str] | None = None,
    own_addresses: tuple[str, ...] = (),
) -> SyncService:
    config = load_config(settings)
    matcher = FuzzyMatcher(config.matching)
    return SyncService(
        tutorbird=tutorbird or FakeTutorBirdSource.from_fixtures(),
        email_reader=email_reader or FakeEmailReader.from_fixtures(),
        calendar=FakeCalendarSource.from_fixtures() if with_calendar else None,
        repository=repo,
        email_parser=EmailInvoiceParser(
            config.matching.email, matcher, own_addresses=own_addresses
        ),
        calendar_parser=(
            CalendarPaymentParser(config.matching.calendar, matcher) if with_calendar else None
        ),
        staff_roster=config.staff_roster(),
        calendar_names=settings.calendar_names if calendar_names is None else calendar_names,
        clock=clock,
    )


@pytest.fixture
def service(settings: Settings, repo: InMemoryRepository, clock: FakeClock) -> SyncService:
    return _service(settings, repo, clock)


def test_report_ok_until_an_error_is_recorded() -> None:
    report = SyncReport(results={"students": UpsertResult(inserted=2)})
    report.skipped["calendar"] = NOT_CONFIGURED
    assert report.ok  # skipped is not a failure
    report.errors["calendar"] = "PermissionError"
    assert not report.ok


def test_sync_is_idempotent(service: SyncService, repo: InMemoryRepository) -> None:
    first = service.run()
    assert first.ok
    assert first.results["students"].inserted == 4
    assert first.results["invoice_sent_events"].inserted == 7  # 7 invoice emails
    second = service.run()
    assert all(r.inserted == 0 and r.updated == 0 for r in second.results.values())
    assert second.review_items_added == 0
    assert repo.last_sync_at is not None


def test_unconfigured_calendar_is_skipped_and_does_not_block_last_sync(
    service: SyncService, repo: InMemoryRepository, clock: FakeClock
) -> None:
    report = service.run()
    assert report.skipped == {"calendar": NOT_CONFIGURED}
    assert "staff_payments" not in report.results
    assert repo.last_sync_at == clock.now()


def test_calendar_with_no_names_counts_as_not_configured(
    settings: Settings, repo: InMemoryRepository, clock: FakeClock
) -> None:
    report = _service(settings, repo, clock, with_calendar=True, calendar_names=[]).run()
    assert report.skipped == {"calendar": NOT_CONFIGURED}
    assert report.ok


def test_configured_calendar_that_fails_blocks_last_sync_but_not_other_stages(
    settings: Settings, repo: InMemoryRepository, clock: FakeClock
) -> None:
    """The calendar parser isn't built yet, so a configured calendar fails."""
    report = _service(settings, repo, clock, with_calendar=True).run()
    assert report.errors == {"calendar": "NotImplementedError"}
    assert report.results["invoice_sent_events"].inserted == 7  # emails still saved
    assert repo.last_sync_at is None


def test_review_items_only_for_rows_that_need_a_decision(
    service: SyncService, repo: InMemoryRepository
) -> None:
    report = service.run()
    pending = repo.list_review_items()
    assert report.review_items_added == len(pending) == 2
    assert {r.source.source_id for r in pending} == {
        "invoice_email:msg-fake-004:fam-example",  # invoice subject, nothing attached
        "invoice_months:msg-fake-002:fam-sample",  # unnamed invoice, no month anywhere
    }


def test_window_is_last_sync_minus_overlap(
    settings: Settings, repo: InMemoryRepository, clock: FakeClock
) -> None:
    reader = _SpyEmailReader()
    service = _service(settings, repo, clock, email_reader=reader)
    service.run()
    assert reader.since[0] == clock.now() - timedelta(days=120)  # first run
    clock.current += timedelta(days=5)
    service.run()
    assert reader.since[1] == clock.now() - timedelta(days=5) - timedelta(days=7)


def test_tutorbird_failure_still_parses_email_with_stored_students(
    settings: Settings, repo: InMemoryRepository, clock: FakeClock
) -> None:
    _service(settings, repo, clock).run()  # an earlier good sync stored the students
    broken = _BrokenTutorBird(TutorBirdSourceError("Zapier bridge timed out after 120s"))
    clock.current += timedelta(days=1)
    report = _service(settings, repo, clock, tutorbird=broken).run()
    message = "TutorBirdSourceError: Zapier bridge timed out after 120s"
    assert report.errors == {"tutorbird": message}  # our own errors carry a safe message
    emails = report.results["invoice_sent_events"]  # re-read window: the last 7 days
    assert (emails.inserted, emails.updated) == (0, 0)  # matched exactly as before
    assert emails.unchanged > 0
    assert repo.last_sync_at == clock.now() - timedelta(days=1)  # not advanced


def test_unknown_errors_are_reported_by_type_only(
    settings: Settings, repo: InMemoryRepository, clock: FakeClock
) -> None:
    """An arbitrary error message might quote a record: never put it in the report."""
    broken = _BrokenTutorBird(ValueError("Alex Example has a bad date"))
    report = _service(settings, repo, clock, tutorbird=broken).run()
    assert report.errors["tutorbird"] == "ValueError"


# ---- closing review items whose row became confident or was replaced

UNKNOWN = "new.parent@example.test"


def _unknown_recipient_email() -> RawEmail:
    return RawEmail(
        message_id="msg-new",
        sent_at=datetime(2026, 11, 10, 17, 0, tzinfo=UTC),
        to=(UNKNOWN,),
        subject="Invoice for October",
        attachment_names=("Invoice to Alex_October 2026.pdf",),
    )


def _students(alex_email: str) -> FakeTutorBirdSource:
    """The fixture students, with Alex's household email set to ``alex_email``."""
    source = FakeTutorBirdSource.from_fixtures()
    source.students = [
        s.model_copy(update={"family_email": alex_email}) if s.family_id == "fam-example" else s
        for s in source.students
    ]
    return source


def _sync(
    settings: Settings, repo: InMemoryRepository, clock: FakeClock, alex_email: str
) -> SyncReport:
    clock.current += timedelta(hours=1)
    reader = FakeEmailReader([_unknown_recipient_email()])
    return _service(
        settings, repo, clock, tutorbird=_students(alex_email), email_reader=reader
    ).run()


def _pending(repo: InMemoryRepository) -> set[str]:
    return {r.source.source_id for r in repo.list_review_items()}


def test_items_close_when_the_address_is_added_in_tutorbird(
    settings: Settings, repo: InMemoryRepository, clock: FakeClock
) -> None:
    first = _sync(settings, repo, clock, "parent.example@family.example.test")
    assert first.review_items_added == 2  # the student suggestion + the email summary
    assert _pending(repo) == {
        "student_invoice:msg-new:Invoice to Alex_October 2026.pdf",
        "invoice_email:msg-new:unmatched",
    }
    second = _sync(settings, repo, clock, UNKNOWN)  # the address is now on file
    assert second.ok
    assert second.review_items_closed == 2  # one became confident, one was replaced
    assert _pending(repo) == set()
    counted = repo.list_invoice_sent_events()
    assert [e.match.target_id for e in counted] == ["fam-example"]


def test_decided_items_are_never_closed(
    settings: Settings, repo: InMemoryRepository, clock: FakeClock
) -> None:
    _sync(settings, repo, clock, "parent.example@family.example.test")
    summary_item = next(
        r for r in repo.list_review_items() if r.source.source_id.startswith("invoice_email:")
    )
    repo.decide(summary_item.review_id, ReviewDecision.REJECTED)
    report = _sync(settings, repo, clock, UNKNOWN)
    assert report.review_items_closed == 1  # only the still-pending student item
    decisions = {r.review_id: r.decision for r in repo.list_review_items(decision=None)}
    assert decisions[summary_item.review_id] is ReviewDecision.REJECTED


def test_closed_items_reopen_if_the_row_becomes_uncertain_again(
    settings: Settings, repo: InMemoryRepository, clock: FakeClock
) -> None:
    _sync(settings, repo, clock, "parent.example@family.example.test")
    _sync(settings, repo, clock, UNKNOWN)
    third = _sync(settings, repo, clock, "parent.example@family.example.test")  # removed
    assert third.review_items_added == 0  # same items, reopened rather than duplicated
    assert len(_pending(repo)) == 2


def test_items_still_uncertain_stay_open(service: SyncService, repo: InMemoryRepository) -> None:
    service.run()
    report = service.run()
    assert report.review_items_closed == 0
    assert len(repo.list_review_items()) == 2  # msg-fake-004 and -002 still need them


def test_no_cleanup_when_the_email_step_failed(
    settings: Settings, repo: InMemoryRepository, clock: FakeClock
) -> None:
    _sync(settings, repo, clock, "parent.example@family.example.test")

    class _BrokenReader(FakeEmailReader):
        def list_sent_messages(
            self, since: datetime, query: str | None = None
        ) -> Iterable[RawEmail]:
            raise GmailAuthError("Gmail login expired or was revoked.")

    report = _service(
        settings, repo, clock, tutorbird=_students(UNKNOWN), email_reader=_BrokenReader()
    ).run()
    assert "email" in report.errors
    assert "review_cleanup" not in report.errors
    assert report.review_items_closed == 0
    assert len(_pending(repo)) == 2


# ---- rule 3c: invoices with no month anywhere are put up for review


def _monthless_email(to: str, subject: str = "Your invoice") -> RawEmail:
    return RawEmail(
        message_id="msg-monthless",
        sent_at=datetime(2026, 11, 10, 17, 0, tzinfo=UTC),
        to=(to,),
        subject=subject,
        attachment_names=("Invoice_1002.pdf",),  # names no student and no month
    )


def _run_with(
    settings: Settings, repo: InMemoryRepository, clock: FakeClock, email: RawEmail
) -> SyncReport:
    clock.current += timedelta(hours=1)
    return _service(settings, repo, clock, email_reader=FakeEmailReader([email])).run()


def test_email_with_no_month_anywhere_gets_a_months_review_and_still_counts(
    settings: Settings, repo: InMemoryRepository, clock: FakeClock
) -> None:
    report = _run_with(
        settings, repo, clock, _monthless_email("parent.example@family.example.test")
    )
    assert report.review_items_added == 1
    (item,) = repo.list_review_items()
    assert item.source.source_id == "invoice_months:msg-monthless:fam-example"
    assert item.match.rule_id == "months_from_send_date"
    assert item.match.target_id == "fam-example"
    counted = repo.list_invoice_sent_events()  # still counted while under review
    assert [e.email_message_id for e in counted] == ["msg-monthless"]


def test_months_review_closes_once_the_email_names_a_month(
    settings: Settings, repo: InMemoryRepository, clock: FakeClock
) -> None:
    to = "parent.example@family.example.test"
    _run_with(settings, repo, clock, _monthless_email(to))
    report = _run_with(settings, repo, clock, _monthless_email(to, "Invoice for October"))
    assert report.review_items_closed == 1
    assert repo.list_review_items() == []


def test_no_months_review_when_the_household_is_unknown(
    settings: Settings, repo: InMemoryRepository, clock: FakeClock
) -> None:
    """The recipient review comes first; months are asked once the family is known."""
    _run_with(settings, repo, clock, _monthless_email("someone@unrelated.example.test"))
    sources = [r.source.source_id for r in repo.list_review_items()]
    assert sources == ["invoice_email:msg-monthless:unmatched"]


# ---- emails to yourself (the tracker's own reminders and test email)


def _note_to_self() -> RawEmail:
    return RawEmail(
        message_id="msg-test-email",
        sent_at=datetime(2026, 11, 10, 17, 0, tzinfo=UTC),
        to=("manager@example.test",),
        subject="Invoice tracker: test email",
    )


def test_old_rows_of_a_note_to_self_are_removed_and_its_review_closed(
    settings: Settings, repo: InMemoryRepository, clock: FakeClock
) -> None:
    """Stored before the to-yourself rule existed: the next sync cleans it up."""
    reader = FakeEmailReader([_note_to_self()])
    _service(settings, repo, clock, email_reader=reader).run()  # no own address known
    assert [r.source.source_id for r in repo.list_review_items()] == [
        "invoice_email:msg-test-email:unmatched"
    ]
    clock.current += timedelta(hours=1)
    report = _service(
        settings, repo, clock, email_reader=reader, own_addresses=("manager@example.test",)
    ).run()
    assert repo.list_invoice_sent_events(accepted_only=False) == []
    assert repo.list_review_items() == []
    assert report.review_items_closed == 1


def test_note_to_self_is_never_stored(
    settings: Settings, repo: InMemoryRepository, clock: FakeClock
) -> None:
    reader = FakeEmailReader([_note_to_self()])
    report = _service(
        settings, repo, clock, email_reader=reader, own_addresses=("Manager@Example.test",)
    ).run()
    assert report.review_items_added == 0
    assert repo.list_invoice_sent_events(accepted_only=False) == []


# ---- identical issues across emails (issue keys)


def test_reassigned_recipient_applies_to_later_emails_to_that_address(
    settings: Settings, repo: InMemoryRepository, clock: FakeClock
) -> None:
    def email(message_id: str, day: int) -> RawEmail:
        return RawEmail(
            message_id=message_id,
            sent_at=datetime(2026, 11, day, 17, 0, tzinfo=UTC),
            to=("new.parent@example.test",),
            subject="Invoice for October",
            attachment_names=("Invoice_1001.pdf",),  # unnamed, so only the family matters
        )

    _service(settings, repo, clock, email_reader=FakeEmailReader([email("m1", 2)])).run()
    (item,) = repo.list_review_items()
    assert item.issue_key == "email:recipient_not_on_file:new.parent@example.test"
    repo.decide(item.review_id, ReviewDecision.REASSIGNED, "fam-example")
    clock.current += timedelta(days=1)
    reader = FakeEmailReader([email("m1", 2), email("m2", 9)])  # next email, same parent
    report = _service(settings, repo, clock, email_reader=reader).run()
    assert repo.list_review_items() == []  # nothing new to review
    assert report.review_items_added == 1  # stored, but already decided
    counted = {e.email_message_id: e.match.target_id for e in repo.list_invoice_sent_events()}
    assert counted == {"m1": "fam-example", "m2": "fam-example"}


def test_email_with_nothing_attached_to_an_unknown_address_groups_with_its_others(
    settings: Settings, repo: InMemoryRepository, clock: FakeClock
) -> None:
    def email(message_id: str, attachments: tuple[str, ...]) -> RawEmail:
        return RawEmail(
            message_id=message_id,
            sent_at=datetime(2026, 11, 2, 17, 0, tzinfo=UTC),
            to=("new.parent@example.test",),
            subject="Invoice for October",
            attachment_names=attachments,
        )

    reader = FakeEmailReader([email("m1", ("Invoice_1001.pdf",)), email("m2", ())])
    _service(settings, repo, clock, email_reader=reader).run()
    keys = {i.review_id: i.issue_key for i in repo.list_review_items()}
    assert set(keys.values()) == {"email:recipient_not_on_file:new.parent@example.test"}
    assert len(keys) == 2  # one issue, shown once on the dashboard


# ---- headers kept only for emails that need review


def test_headers_are_kept_only_for_emails_that_need_review(
    service: SyncService, repo: InMemoryRepository
) -> None:
    service.run()
    # fixtures: msg-fake-004 (nothing attached) and -002 (months guessed) need review
    assert set(repo.sent_emails) == {"msg-fake-004", "msg-fake-002"}
    stored = repo.sent_emails["msg-fake-004"]
    assert stored.subject == "Invoices for November"
    assert stored.to == ("parent.example@family.example.test",)


def test_headers_are_dropped_once_the_email_no_longer_needs_review(
    settings: Settings, repo: InMemoryRepository, clock: FakeClock
) -> None:
    _sync(settings, repo, clock, "parent.example@family.example.test")  # unknown recipient
    assert set(repo.sent_emails) == {"msg-new"}
    _sync(settings, repo, clock, UNKNOWN)  # the address is now on file: confident
    assert repo.sent_emails == {}


def test_old_emails_under_review_get_their_details_filled_in(
    settings: Settings, repo: InMemoryRepository, clock: FakeClock
) -> None:
    """An email read before details were stored, now older than the re-read window."""
    old = RawEmail(
        message_id="msg-old",
        sent_at=datetime(2026, 9, 1, 17, 0, tzinfo=UTC),
        to=("parent.example@family.example.test",),
        subject="Invoices for September",  # invoice-like, nothing attached
    )
    reader = FakeEmailReader([old])
    service = _service(settings, repo, clock, email_reader=reader)
    service.run()
    repo.sent_emails.clear()  # as if read before headers were kept
    clock.current += timedelta(days=30)  # now outside the re-read window
    report = service.run()
    assert report.ok
    assert repo.sent_emails["msg-old"].subject == "Invoices for September"
