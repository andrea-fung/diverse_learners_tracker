"""SyncService with fake sources and the in-memory repository. Fictional data only."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from datetime import UTC, date, datetime, timedelta

import pytest

from invoice_tracking.connectors.email.oauth import GmailAuthError
from invoice_tracking.connectors.tutorbird.zapier_tables import TutorBirdSourceError
from invoice_tracking.domain.enums import LessonStatus, ReviewDecision
from invoice_tracking.domain.models import (
    OWNER_TARGET,
    Invoice,
    RawCalendarEvent,
    RawEmail,
    ReviewItem,
    Staff,
    Student,
)
from invoice_tracking.matching.matcher import FuzzyMatcher
from invoice_tracking.parsers.email_parser import EmailInvoiceParser
from invoice_tracking.ports.repository import UpsertResult
from invoice_tracking.services.review import (
    add_parent_name,
    dismiss_parent_name,
    resolve_family_payer,
)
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
        self.payment_since: list[datetime] = []

    def list_sent_messages(self, since: datetime, query: str | None = None) -> Iterable[RawEmail]:
        self.since.append(since)
        return super().list_sent_messages(since, query)

    def list_payment_emails(self, since: datetime, query: str) -> Iterable[RawEmail]:
        self.payment_since.append(since)
        return super().list_payment_emails(since, query)


class _BrokenTutorBird(FakeTutorBirdSource):
    def __init__(self, error: Exception) -> None:
        super().__init__()
        self.error = error

    def fetch_students(self) -> Iterable[Student]:
        raise self.error

    def fetch_invoices(self, since: object = None) -> Iterable[Invoice]:
        raise self.error


#: Staff named in tests/fixtures/calendar/events.json (fictional).
LESSON_ROSTER = [
    Staff(staff_id="c1", name="Casey Tutor"),
    Staff(staff_id="m1", name="Morgan Teacher"),
]


class _DeniedCalendar(FakeCalendarSource):
    def list_events(
        self, start: datetime, end: datetime, calendar_names: Sequence[str]
    ) -> Iterable[RawCalendarEvent]:
        raise PermissionError("Calendar access isn't allowed.")


def _service(
    settings: Settings,
    repo: InMemoryRepository,
    clock: FakeClock,
    *,
    tutorbird: FakeTutorBirdSource | None = None,
    email_reader: FakeEmailReader | None = None,
    with_calendar: bool = False,
    calendar: FakeCalendarSource | None = None,
    calendar_names: list[str] | None = None,
    own_addresses: tuple[str, ...] = (),
) -> SyncService:
    config = load_config(settings)
    matcher = FuzzyMatcher(config.matching)
    return SyncService(
        tutorbird=tutorbird or FakeTutorBirdSource.from_fixtures(),
        email_reader=email_reader or FakeEmailReader.from_fixtures(),
        calendar=calendar or (FakeCalendarSource.from_fixtures() if with_calendar else None),
        repository=repo,
        email_parser=EmailInvoiceParser(
            config.matching.email, matcher, own_addresses=own_addresses
        ),
        staff_roster=LESSON_ROSTER if (with_calendar or calendar) else config.staff_roster(),
        owner_names=["Pat Owner"],
        payment_rules=config.matching.payments,
        calendar_names=(
            calendar_names
            if calendar_names is not None
            else ["Lessons"]
            if (with_calendar or calendar)
            else settings.calendar_names
        ),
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
    assert "lessons" not in report.results
    assert repo.last_sync_at == clock.now()


def test_calendar_with_no_names_counts_as_not_configured(
    settings: Settings, repo: InMemoryRepository, clock: FakeClock
) -> None:
    report = _service(settings, repo, clock, with_calendar=True, calendar_names=[]).run()
    assert report.skipped == {"calendar": NOT_CONFIGURED}
    assert report.ok


def test_calendar_lessons_are_stored_with_who_taught_them(
    settings: Settings, repo: InMemoryRepository, clock: FakeClock
) -> None:
    report = _service(settings, repo, clock, with_calendar=True).run()
    assert report.ok
    assert report.results["lessons"].inserted == 5  # the all-day event isn't a lesson
    stored = {x.event_id: x for x in repo.list_lessons(accepted_only=False)}
    assert stored["evt-fake-001"].status is LessonStatus.STAFF
    assert stored["evt-fake-001"].match.target_id == "c1"
    assert stored["evt-fake-001"].minutes == 60
    assert stored["evt-fake-001"].match.source_text == "Casey Tutor"  # no student name
    assert stored["evt-fake-002"].group
    assert stored["evt-fake-002"].match.target_id == "m1"
    assert stored["evt-fake-003"].match.target_id == OWNER_TARGET
    assert stored["evt-fake-004"].status is LessonStatus.ABSENT
    assert stored["evt-fake-005"].status is LessonStatus.STAFF_UNKNOWN
    assert [x.event_id for x in repo.list_lessons() if x.counts_toward_pay] == [
        "evt-fake-001",
        "evt-fake-002",
    ]


def test_unknown_teacher_gets_one_review_item(
    settings: Settings, repo: InMemoryRepository, clock: FakeClock
) -> None:
    service = _service(settings, repo, clock, with_calendar=True)
    service.run()
    (item,) = [i for i in repo.list_review_items() if i.source.source_id.startswith("lesson:")]
    assert item.source.source_id == "lesson:evt-fake-005"
    assert item.issue_key is None  # each lesson is answered on its own
    assert item.match.source_text == "Riley Example (Lesson with Robin Newperson)"
    assert service.run().review_items_added == 0  # a re-sync doesn't add it again


def test_answered_lesson_counts_for_the_chosen_staff_member(
    settings: Settings, repo: InMemoryRepository, clock: FakeClock
) -> None:
    _service(settings, repo, clock, with_calendar=True).run()
    repo.decide("calendar:lesson:evt-fake-005", ReviewDecision.REASSIGNED, "m1")
    lesson = next(x for x in repo.list_lessons() if x.event_id == "evt-fake-005")
    assert lesson.status is LessonStatus.STAFF
    assert lesson.match.target_id == "m1"
    assert lesson.counts_toward_pay


@pytest.mark.parametrize(
    ("decision", "target", "counted"),
    [(ReviewDecision.REASSIGNED, OWNER_TARGET, False), (ReviewDecision.REJECTED, None, False)],
)
def test_lesson_answered_owner_or_not_a_lesson_doesnt_count(
    settings: Settings,
    repo: InMemoryRepository,
    clock: FakeClock,
    decision: ReviewDecision,
    target: str | None,
    counted: bool,
) -> None:
    _service(settings, repo, clock, with_calendar=True).run()
    repo.decide("calendar:lesson:evt-fake-005", decision, target)
    lessons = [x for x in repo.list_lessons() if x.event_id == "evt-fake-005"]
    assert any(x.counts_toward_pay for x in lessons) is counted
    if decision is ReviewDecision.REJECTED:
        assert lessons == []


def test_lesson_deleted_from_the_calendar_is_removed_and_its_review_closed(
    settings: Settings, repo: InMemoryRepository, clock: FakeClock
) -> None:
    calendar = FakeCalendarSource.from_fixtures()
    service = _service(settings, repo, clock, calendar=calendar)
    service.run()
    calendar.events = [
        e for e in calendar.events if e.event_id not in {"evt-fake-001", "evt-fake-005"}
    ]
    report = service.run()
    assert {x.event_id for x in repo.list_lessons(accepted_only=False)} == {
        "evt-fake-002",
        "evt-fake-003",
        "evt-fake-004",
    }
    assert report.review_items_closed == 1
    assert repo.review_items["calendar:lesson:evt-fake-005"].decision is ReviewDecision.SUPERSEDED


def test_calendar_failure_is_reported_but_doesnt_hold_back_last_sync(
    settings: Settings, repo: InMemoryRepository, clock: FakeClock
) -> None:
    report = _service(settings, repo, clock, calendar=_DeniedCalendar()).run()
    assert report.errors == {"calendar": "PermissionError: Calendar access isn't allowed."}
    assert not report.ok
    assert report.results["invoice_sent_events"].inserted == 7  # emails still saved
    assert repo.last_sync_at == clock.now()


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


def test_payments_keep_their_own_window(
    settings: Settings, repo: InMemoryRepository, clock: FakeClock
) -> None:
    """A database that synced before payments were read reads their whole history once,
    then from its own last read minus the overlap."""
    repo.set_last_sync_at(clock.now() - timedelta(days=2))  # synced before payments existed
    reader = _SpyEmailReader()
    service = _service(settings, repo, clock, email_reader=reader)
    service.run()
    assert reader.since[0] == clock.now() - timedelta(days=2) - timedelta(days=7)
    assert reader.payment_since[0] == clock.now() - timedelta(days=120)
    assert repo.get_payments_synced_at() == clock.now()
    clock.current += timedelta(days=3)
    service.run()
    assert reader.payment_since[1] == clock.now() - timedelta(days=3) - timedelta(days=7)


def test_old_payments_are_read_on_a_database_that_synced_before(
    settings: Settings, repo: InMemoryRepository, clock: FakeClock
) -> None:
    repo.set_last_sync_at(clock.now() - timedelta(hours=1))
    old = _family_transfer("f-old", "Jo Payer").model_copy(
        update={"sent_at": clock.now() - timedelta(days=60)}
    )
    _payments_service(settings, repo, clock, [old]).run()
    assert [p.email_message_id for p in repo.list_family_payments(accepted_only=False)] == ["f-old"]


class _BrokenPaymentsReader(FakeEmailReader):
    def list_payment_emails(self, since: datetime, query: str) -> Iterable[RawEmail]:
        raise RuntimeError("boom")


def test_payments_failure_doesnt_hold_back_last_sync_or_move_its_window(
    settings: Settings, repo: InMemoryRepository, clock: FakeClock
) -> None:
    reader = _BrokenPaymentsReader(FakeEmailReader.from_fixtures().messages)
    report = _service(settings, repo, clock, email_reader=reader).run()
    assert "payments" in report.errors
    assert repo.get_last_sync_at() == clock.now()
    assert repo.get_payments_synced_at() is None  # the next sync retries the whole window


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
    settings: Settings, repo: InMemoryRepository, clock: FakeClock, email: RawEmail | None = None
) -> SyncReport:
    clock.current += timedelta(hours=1)
    emails = [email] if email else []
    return _service(settings, repo, clock, email_reader=FakeEmailReader(emails)).run()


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


def test_months_question_follows_the_email_once_its_subject_names_a_month(
    settings: Settings, repo: InMemoryRepository, clock: FakeClock
) -> None:
    """Re-read with a month in the subject, the invoices still name none: the months
    are now taken from the subject (rule 3b), so the same question asks to confirm
    them instead of closing."""
    to = "parent.example@family.example.test"
    _run_with(settings, repo, clock, _monthless_email(to))
    report = _run_with(settings, repo, clock, _monthless_email(to, "Invoice for October"))
    assert report.review_items_closed == 0
    (item,) = repo.list_review_items()
    assert item.match.rule_id == "months_from_email"


def test_months_from_the_email_are_asked_once_and_not_after_an_answer(
    settings: Settings, repo: InMemoryRepository, clock: FakeClock
) -> None:
    to = "parent.example@family.example.test"
    _run_with(settings, repo, clock, _monthless_email(to, "Invoice for October"))
    (item,) = repo.list_review_items()
    assert item.source.source_id == "invoice_months:msg-monthless:fam-example"
    assert item.match.rule_id == "months_from_email"
    repo.correct_invoice_months("msg-monthless", [date(2026, 10, 1)])
    repo.decide(item.review_id, ReviewDecision.ACCEPTED)
    _run_with(settings, repo, clock, _monthless_email(to, "Invoice for October"))
    assert repo.list_review_items() == []


def test_months_question_for_an_email_stored_before_this_sync(
    settings: Settings, repo: InMemoryRepository, clock: FakeClock
) -> None:
    """An email read by an earlier sync (outside this sync's window) still gets its
    question; one whose months the manager already set doesn't."""
    to = "parent.example@family.example.test"
    _run_with(settings, repo, clock, _monthless_email(to, "Invoice for October"))
    repo.review_items.clear()  # as if stored before months questions were asked
    _run_with(settings, repo, clock)  # reads no email
    assert [i.match.rule_id for i in repo.list_review_items()] == ["months_from_email"]
    repo.review_items.clear()
    repo.count_invoices_as_sent("msg-monthless", 1)  # answered in another card
    _run_with(settings, repo, clock)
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


# ---- received e-transfer emails: staff payments (docs/PAYMENTS.md section 5) ----------


def _beem(message_id: str, name: str, amount: str, key: str | None) -> RawEmail:
    return RawEmail(
        message_id=message_id,
        sent_at=datetime(2026, 11, 10, 18, 0, tzinfo=UTC),
        subject=(
            f"Interac e-Transfer: Your ${amount} transfer to {name} has been successfully "
            "deposited."
        ),
        sender_name="Beem Credit Union",
        payment_key=key,
    )


def _payments_service(
    settings: Settings, repo: InMemoryRepository, clock: FakeClock, emails: list[RawEmail]
) -> SyncService:
    reader = FakeEmailReader(FakeEmailReader.from_fixtures().messages, emails)
    return _service(settings, repo, clock, email_reader=reader, with_calendar=True)


def test_staff_payments_are_stored_and_counted(
    settings: Settings, repo: InMemoryRepository, clock: FakeClock
) -> None:
    family = RawEmail(
        message_id="f1",
        sent_at=datetime(2026, 11, 9, tzinfo=UTC),
        subject="Interac e-Transfer: PAT EXAMPLE sent you $150.00. Claim your deposit!",
        sender_name="PAT EXAMPLE",
    )
    emails = [_beem("b1", "CASEY TUTOR", "1,200.00", "K1"), family]
    report = _payments_service(settings, repo, clock, emails).run()
    assert report.ok
    assert report.payment_emails == {"staff": 1, "family": 1, "neither": 0}
    assert report.results["staff_payments"].inserted == 1
    (payment,) = repo.list_staff_payments()
    assert (payment.match.target_id, payment.amount_cents) == ("c1", 120000)


def test_same_transfer_notified_twice_counts_once(
    settings: Settings, repo: InMemoryRepository, clock: FakeClock
) -> None:
    emails = [_beem("b1", "CASEY TUTOR", "80.00", "K1"), _beem("b2", "CASEY TUTOR", "80.00", "K1")]
    _payments_service(settings, repo, clock, emails).run()
    assert [p.email_message_id for p in repo.list_staff_payments()] == ["b1"]


def test_unknown_payee_is_reviewed_and_the_answer_remembered(
    settings: Settings, repo: InMemoryRepository, clock: FakeClock
) -> None:
    service = _payments_service(settings, repo, clock, [_beem("b1", "ROBIN NEW", "50.00", "K1")])
    service.run()
    (item,) = [i for i in repo.list_review_items() if i.source.source_id.startswith("staff_pay")]
    assert repo.list_staff_payments() == []  # not counted until answered
    repo.decide(item.review_id, ReviewDecision.REASSIGNED, "m1")
    assert [p.match.target_id for p in repo.list_staff_payments()] == ["m1"]
    # A later confirmation to the same name arrives already answered.
    _payments_service(settings, repo, clock, [_beem("b2", "Robin  New", "60.00", "K2")]).run()
    assert not [i for i in repo.list_review_items() if i.source.source_id.startswith("staff_pay")]
    assert sorted(p.email_message_id for p in repo.list_staff_payments()) == ["b1", "b2"]


def test_no_payments_block_skips_the_step(
    settings: Settings, repo: InMemoryRepository, clock: FakeClock
) -> None:
    service = _service(settings, repo, clock)
    service._payment_rules = None  # an older matching_rules.yaml
    report = service.run()
    assert report.skipped["payments"] == NOT_CONFIGURED
    assert report.ok


# ---- received e-transfer emails: family payments (docs/PAYMENTS.md section 6) ---------
# The fixture students: Alex and Jamie Example (fam-example, parent.example@...), Jordan
# Sample (fam-sample), Riley Placeholder (fam-placeholder); family account names
# "Example Family", "Sample Family", "Placeholder Family".


def _family_transfer(
    message_id: str,
    payer: str,
    amount: str = "150.00",
    key: str | None = None,
    reply_to: tuple[str, ...] = (),
) -> RawEmail:
    return RawEmail(
        message_id=message_id,
        sent_at=datetime(2026, 11, 9, 18, 0, tzinfo=UTC),
        subject=(
            f"Interac e-Transfer: You've received ${amount} from {payer.upper()} and it has "
            "been automatically deposited."
        ),
        sender_name=payer,
        reply_to=reply_to,
        payment_key=key,
    )


def _payer_items(repo: InMemoryRepository) -> list[ReviewItem]:
    return [i for i in repo.list_review_items() if i.source.source_id.startswith("family_pay")]


def test_family_payments_are_stored_with_their_family(
    settings: Settings, repo: InMemoryRepository, clock: FakeClock
) -> None:
    emails = [
        _family_transfer("f1", "Jo Q Payer", reply_to=("parent.example@family.example.test",)),
        _family_transfer("f2", "Sample Family Trust", "1,200.00"),  # family account name
    ]
    report = _payments_service(settings, repo, clock, emails).run()
    assert report.ok
    assert report.payment_emails == {"staff": 0, "family": 2, "neither": 0}
    assert report.results["family_payments"].inserted == 2
    assert _payer_items(repo) == []
    paid = {
        p.email_message_id: (p.match.target_id, p.amount_cents) for p in repo.list_family_payments()
    }
    assert paid == {"f1": ("fam-example", 15000), "f2": ("fam-sample", 120000)}


def test_unknown_payer_is_reviewed_and_the_answer_remembered(
    settings: Settings, repo: InMemoryRepository, clock: FakeClock
) -> None:
    _payments_service(settings, repo, clock, [_family_transfer("f1", "Lee Newpayer")]).run()
    (item,) = _payer_items(repo)
    assert item.issue_key == "family_payer:lee newpayer"
    assert repo.list_family_payments() == []  # not counted until answered
    repo.decide(item.review_id, ReviewDecision.REASSIGNED, "fam-sample")
    assert [p.match.target_id for p in repo.list_family_payments()] == ["fam-sample"]
    # The same payer's next transfer arrives already answered.
    clock.current += timedelta(hours=1)
    _payments_service(settings, repo, clock, [_family_transfer("f2", "LEE  NEWPAYER")]).run()
    assert _payer_items(repo) == []
    assert [p.match.target_id for p in repo.list_family_payments()] == ["fam-sample"] * 2


def test_not_a_family_payment_is_remembered_and_never_counts(
    settings: Settings, repo: InMemoryRepository, clock: FakeClock
) -> None:
    _payments_service(settings, repo, clock, [_family_transfer("f1", "Lee Newpayer")]).run()
    (item,) = _payer_items(repo)
    resolve_family_payer(repo, review_id=item.review_id, household_id=None)
    clock.current += timedelta(hours=1)
    _payments_service(settings, repo, clock, [_family_transfer("f2", "Lee Newpayer")]).run()
    assert _payer_items(repo) == []
    assert repo.list_family_payments() == []
    assert len(repo.list_family_payments(accepted_only=False)) == 2


def test_same_transfer_is_never_stored_twice(
    settings: Settings, repo: InMemoryRepository, clock: FakeClock
) -> None:
    emails = [
        _family_transfer("f1", "Jo Payer", key="K1"),
        _family_transfer("f2", "Jo Payer", key="K1"),
        _beem("b1", "CASEY TUTOR", "80.00", "K1"),  # a key is one transfer, of any kind
    ]
    _payments_service(settings, repo, clock, emails).run()
    assert [p.email_message_id for p in repo.list_family_payments(accepted_only=False)] == ["f1"]
    assert repo.list_staff_payments(accepted_only=False) == []


def test_payer_review_closes_once_the_family_is_on_file(
    settings: Settings, repo: InMemoryRepository, clock: FakeClock
) -> None:
    email = _family_transfer("f1", "Jo Payer", reply_to=("jo.payer@family.example.test",))
    _payments_service(settings, repo, clock, [email]).run()
    assert len(_payer_items(repo)) == 1
    # The address is added in TutorBird: the next sync finds the family itself.
    clock.current += timedelta(hours=1)
    reader = FakeEmailReader([], [email])
    report = _service(
        settings,
        repo,
        clock,
        tutorbird=_students("jo.payer@family.example.test"),
        email_reader=reader,
    ).run()
    assert report.review_items_closed == 1
    assert _payer_items(repo) == []
    assert [p.match.target_id for p in repo.list_family_payments()] == ["fam-example"]


# ---- families with no parent name ------------------------------------------------------


def _without_parent_names(*families: str) -> FakeTutorBirdSource:
    source = FakeTutorBirdSource.from_fixtures()
    source.students = [
        s.model_copy(update={"family_name": None, "parent_contact_name": None})
        if s.family_id in families
        else s
        for s in source.students
    ]
    return source


def _parent_items(repo: InMemoryRepository) -> list[ReviewItem]:
    return [i for i in repo.list_review_items() if i.source.source_id.startswith("parent_name:")]


def test_family_without_a_parent_name_is_reviewed(
    settings: Settings, repo: InMemoryRepository, clock: FakeClock
) -> None:
    _service(settings, repo, clock, tutorbird=_without_parent_names("fam-sample")).run()
    (item,) = _parent_items(repo)
    assert item.match.target_id == "fam-sample"
    assert item.match.source_text == "Jordan Sample"
    # The name is added in TutorBird: the card closes on the next sync.
    clock.current += timedelta(hours=1)
    report = _service(settings, repo, clock).run()
    assert _parent_items(repo) == []
    assert report.review_items_closed >= 1


def test_inactive_family_without_a_parent_name_isnt_reviewed(
    settings: Settings, repo: InMemoryRepository, clock: FakeClock
) -> None:
    _service(settings, repo, clock, tutorbird=_without_parent_names("fam-placeholder")).run()
    assert _parent_items(repo) == []  # Riley Placeholder is inactive


def test_no_parent_to_add_is_never_asked_again(
    settings: Settings, repo: InMemoryRepository, clock: FakeClock
) -> None:
    service = _service(settings, repo, clock, tutorbird=_without_parent_names("fam-sample"))
    service.run()
    (item,) = _parent_items(repo)
    dismiss_parent_name(repo, review_id=item.review_id)
    clock.current += timedelta(hours=1)
    service.run()
    assert _parent_items(repo) == []


def test_typed_parent_name_is_kept_until_tutorbird_has_one(
    settings: Settings, repo: InMemoryRepository, clock: FakeClock
) -> None:
    without = _without_parent_names("fam-sample")
    _service(settings, repo, clock, tutorbird=without).run()
    (item,) = _parent_items(repo)
    add_parent_name(repo, review_id=item.review_id, household_id="fam-sample", name="Typed Name")
    # Still missing in TutorBird: the typed name stays, and no new card is raised.
    clock.current += timedelta(hours=1)
    report = _service(settings, repo, clock, tutorbird=without).run()
    assert repo.list_parent_names() == {"fam-sample": "Typed Name"}
    assert report.parent_names_replaced == 0
    assert _parent_items(repo) == []
    # TutorBird's parent contact arrives: it replaces the typed name for good.
    clock.current += timedelta(hours=1)
    report = _service(settings, repo, clock).run()
    assert report.parent_names_replaced == 1
    assert repo.list_parent_names() == {}
    names = {
        s.parent_contact_name or s.family_name
        for s in repo.list_students()
        if s.family_id == "fam-sample"
    }
    assert "Typed Name" not in names


def test_attendance_is_synced(
    settings: Settings, repo: InMemoryRepository, clock: FakeClock
) -> None:
    from datetime import date

    from invoice_tracking.domain.models import Attendance

    source = FakeTutorBirdSource.from_fixtures()
    source.attendance = [
        Attendance(student_id="TB-S-0001", event_on=date(2026, 11, 5), attendance="Absent")
    ]
    report = _service(settings, repo, clock, tutorbird=source).run()
    assert report.results["attendance"].inserted == 1
    assert [a.attendance for a in repo.list_attendance()] == ["Absent"]


# ---- family emails that look mistyped (docs/adr/0015) ----------------------------------

TYPO = "parent.exmaple@family.example.test"  # "example" with two letters swapped


def _with_typo() -> FakeTutorBirdSource:
    """Jordan Sample's family email set to a near copy of the Example family's."""
    source = FakeTutorBirdSource.from_fixtures()
    source.students = [
        s.model_copy(update={"family_email": TYPO}) if s.family_id == "fam-sample" else s
        for s in source.students
    ]
    return source


def _typo_items(repo: InMemoryRepository) -> list[ReviewItem]:
    return [i for i in repo.list_review_items() if i.source.source_id.startswith("email_typo:")]


def test_mistyped_family_email_is_reviewed_and_closes_once_fixed(
    settings: Settings, repo: InMemoryRepository, clock: FakeClock
) -> None:
    _service(settings, repo, clock, tutorbird=_with_typo()).run()
    (item,) = _typo_items(repo)
    assert item.match.source_text == f"parent.example@family.example.test, {TYPO}"
    assert item.match.rule_id == "email_typo"
    assert "@" not in item.review_id  # never the addresses in the ID
    clock.current += timedelta(hours=1)
    _service(settings, repo, clock, tutorbird=_with_typo()).run()
    assert len(_typo_items(repo)) == 1  # asked once
    # Fixed in TutorBird: the card closes on the next sync.
    clock.current += timedelta(hours=1)
    report = _service(settings, repo, clock).run()
    assert _typo_items(repo) == []
    assert report.review_items_closed >= 1


def test_not_a_typo_is_never_asked_again(
    settings: Settings, repo: InMemoryRepository, clock: FakeClock
) -> None:
    from invoice_tracking.services.review import dismiss_email_typo

    _service(settings, repo, clock, tutorbird=_with_typo()).run()
    (item,) = _typo_items(repo)
    dismiss_email_typo(repo, review_id=item.review_id)
    clock.current += timedelta(hours=1)
    _service(settings, repo, clock, tutorbird=_with_typo()).run()
    assert _typo_items(repo) == []
    assert repo.review_items[item.review_id].decision is ReviewDecision.REJECTED
