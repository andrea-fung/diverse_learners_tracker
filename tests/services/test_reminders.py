"""The reminder safety guarantees: dry run by default, dedupe, every attempt logged."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, date, datetime

import pytest

from invoice_tracking.domain.enums import (
    InvoiceMatchLevel,
    InvoiceStatus,
    ReminderKind,
    ReminderOutcome,
)
from invoice_tracking.domain.models import (
    InvoiceEmailCheck,
    InvoiceFinding,
    OutgoingEmail,
    Reminder,
    ReminderRequest,
    StaffBalance,
)
from invoice_tracking.services.reconciliation import ReconciliationReport
from invoice_tracking.services.reminders import (
    RefusingSender,
    ReminderDispatcher,
    next_reminder_check,
    reminder_check_due,
    requests_from_findings,
)
from tests.fakes import FakeClock, FakeEmailSender, InMemoryRepository

REQUEST = ReminderRequest(
    kind=ReminderKind.INVOICE_NOT_SENT, subject_id="fam-example", due_on=date(2026, 11, 6)
)


def _render(requests: Sequence[ReminderRequest]) -> OutgoingEmail:
    return OutgoingEmail(
        to="manager@example.test",
        subject="Reminder",
        body_text="\n".join(r.dedupe_key for r in requests),
    )


def _dispatcher(
    repo: InMemoryRepository, sender: FakeEmailSender, clock: FakeClock, **kwargs: bool
) -> ReminderDispatcher:
    return ReminderDispatcher(
        repository=repo, sender=sender, renderer=_render, clock=clock, **kwargs
    )


def test_dry_run_is_the_default_and_sends_nothing(
    repo: InMemoryRepository, clock: FakeClock
) -> None:
    sender = FakeEmailSender()
    dispatcher = _dispatcher(repo, sender, clock)
    assert dispatcher.dry_run is True
    [attempt] = dispatcher.dispatch([REQUEST])
    assert attempt.outcome is ReminderOutcome.DRY_RUN
    assert sender.sent == []
    assert repo.reminder_log == [attempt]


def test_live_sends_once_then_skips_duplicates(repo: InMemoryRepository, clock: FakeClock) -> None:
    sender = FakeEmailSender()
    dispatcher = _dispatcher(repo, sender, clock, dry_run=False)
    first = dispatcher.dispatch([REQUEST])
    second = dispatcher.dispatch([REQUEST])
    assert [a.outcome for a in first + second] == [
        ReminderOutcome.SENT,
        ReminderOutcome.SKIPPED_DUPLICATE,
    ]
    assert len(sender.sent) == 1
    assert len(repo.reminder_log) == 2  # the skip is logged too


def test_dry_runs_do_not_block_a_later_live_send(
    repo: InMemoryRepository, clock: FakeClock
) -> None:
    sender = FakeEmailSender()
    _dispatcher(repo, sender, clock).dispatch([REQUEST])
    [attempt] = _dispatcher(repo, sender, clock, dry_run=False).dispatch([REQUEST])
    assert attempt.outcome is ReminderOutcome.SENT


def test_send_failure_is_logged_not_raised(repo: InMemoryRepository, clock: FakeClock) -> None:
    [attempt] = _dispatcher(repo, FakeEmailSender(fail=True), clock, dry_run=False).dispatch(
        [REQUEST]
    )
    assert attempt.outcome is ReminderOutcome.FAILED
    assert repo.last_sent_reminder(REQUEST.dedupe_key) is None  # will retry next run


def test_refusing_sender_refuses() -> None:
    with pytest.raises(RuntimeError, match="disabled"):
        RefusingSender().send(_render([REQUEST]))


# ---- one summary email per run

OTHER = ReminderRequest(
    kind=ReminderKind.INVOICE_NOT_SENT, subject_id="s2", due_on=date(2026, 10, 1)
)


def test_all_new_reminders_go_in_one_email(repo: InMemoryRepository, clock: FakeClock) -> None:
    sender = FakeEmailSender()
    attempts = _dispatcher(repo, sender, clock, dry_run=False).dispatch([REQUEST, OTHER])
    (email,) = sender.sent
    assert REQUEST.dedupe_key in email.body_text
    assert OTHER.dedupe_key in email.body_text
    assert [a.outcome for a in attempts] == [ReminderOutcome.SENT, ReminderOutcome.SENT]
    assert len({a.message_id for a in attempts}) == 1  # they share the email


def test_already_sent_reminders_are_left_out_of_the_email(
    repo: InMemoryRepository, clock: FakeClock
) -> None:
    sender = FakeEmailSender()
    dispatcher = _dispatcher(repo, sender, clock, dry_run=False)
    dispatcher.dispatch([REQUEST])
    attempts = dispatcher.dispatch([REQUEST, OTHER])
    assert [a.outcome for a in attempts] == [
        ReminderOutcome.SKIPPED_DUPLICATE,
        ReminderOutcome.SENT,
    ]
    assert REQUEST.dedupe_key not in sender.sent[-1].body_text


def test_nothing_new_means_no_email(repo: InMemoryRepository, clock: FakeClock) -> None:
    sender = FakeEmailSender()
    dispatcher = _dispatcher(repo, sender, clock, dry_run=False)
    dispatcher.dispatch([REQUEST])
    dispatcher.dispatch([REQUEST])
    assert dispatcher.dispatch([]) == []
    assert len(sender.sent) == 1


def test_a_failed_email_fails_every_reminder_in_it(
    repo: InMemoryRepository, clock: FakeClock
) -> None:
    attempts = _dispatcher(repo, FakeEmailSender(fail=True), clock, dry_run=False).dispatch(
        [REQUEST, OTHER]
    )
    assert {a.outcome for a in attempts} == {ReminderOutcome.FAILED}


# ---- which reminders to send (fictional IDs)

NOV1, DEC1 = date(2026, 11, 1), date(2026, 12, 1)


def _finding(
    status: InvoiceStatus,
    students: tuple[str, ...] = ("s1",),
    due: date = NOV1,
    *,
    family: bool = False,
    found: int = 0,
) -> InvoiceFinding:
    return InvoiceFinding(
        level=InvoiceMatchLevel.FAMILY if family else InvoiceMatchLevel.STUDENT,
        family_id="fam-a",
        scheduled_on=due,
        student_ids=students,
        expected=len(students),
        found=found,
        status=status,
    )


def _report(
    *findings: InvoiceFinding, staff: tuple[StaffBalance, ...] = ()
) -> ReconciliationReport:
    short_email = InvoiceEmailCheck(
        email_message_id="m1",
        family_id="fam-a",
        sent_on=NOV1,
        billing_months=(date(2026, 10, 1),),
        expected=2,
        found=1,
    )
    return ReconciliationReport(
        invoice_findings=findings, staff_balances=staff, email_checks=(short_email,)
    )


def test_requests_from_findings() -> None:
    report = _report(
        _finding(InvoiceStatus.OVERDUE, ("s1",), DEC1),
        _finding(InvoiceStatus.OVERDUE, ("s2",)),
        _finding(InvoiceStatus.DUE, ("s3",), DEC1),  # still in the grace period
        _finding(InvoiceStatus.SENT_LATE, ("s4",)),
        _finding(InvoiceStatus.SENT_ON_TIME, ("s5",)),
    )
    requests = requests_from_findings(report)
    assert [(r.subject_id, r.due_on) for r in requests] == [("s2", NOV1), ("s1", DEC1)]
    assert all(r.kind is ReminderKind.INVOICE_NOT_SENT for r in requests)
    assert requests[0].dedupe_key == "invoice_not_sent:s2:2026-11-01"


def test_family_level_reminder_names_the_household_and_shortfall() -> None:
    finding = _finding(InvoiceStatus.OVERDUE, ("s1", "s2"), family=True, found=1)
    (request,) = requests_from_findings(_report(finding))
    assert request.subject_id == "fam-a"
    assert (request.student_ids, request.missing) == (("s1", "s2"), 1)


def test_short_emails_send_no_reminder_of_their_own() -> None:
    assert requests_from_findings(_report()) == []


def test_staff_pay_owed_gets_no_reminder() -> None:
    """Staff pay is a running balance with no due date (10 Dec 2026)."""
    owed = StaffBalance(staff_id="st-1", minutes=60, owed_cents=3000, paid_cents=0)
    assert requests_from_findings(_report(staff=(owed,))) == []


# ---- repeats (re_remind_after_days)


def _log_sent(repo: InMemoryRepository, key: str, on: date) -> None:
    repo.log_reminder(
        Reminder(
            dedupe_key=key,
            kind=ReminderKind.INVOICE_NOT_SENT,
            subject_id="s1",
            due_on=NOV1,
            outcome=ReminderOutcome.SENT,
            attempted_at=datetime(on.year, on.month, on.day, 9, tzinfo=UTC),
        )
    )


def _repeat(repo: InMemoryRepository, today: date) -> list[ReminderRequest]:
    report = _report(_finding(InvoiceStatus.OVERDUE))
    return requests_from_findings(report, re_remind_after_days=7, sent=repo, today=today)


def test_remind_once_by_default(repo: InMemoryRepository, clock: FakeClock) -> None:
    """Without re_remind_after_days the same request comes back; the dispatcher skips
    it once it has been sent."""
    requests = requests_from_findings(_report(_finding(InvoiceStatus.OVERDUE)))
    dispatcher = _dispatcher(repo, FakeEmailSender(), clock, dry_run=False)
    outcomes = [a.outcome for a in dispatcher.dispatch(requests) + dispatcher.dispatch(requests)]
    assert outcomes == [ReminderOutcome.SENT, ReminderOutcome.SKIPPED_DUPLICATE]


def test_first_round_when_nothing_was_sent(repo: InMemoryRepository) -> None:
    (request,) = _repeat(repo, date(2026, 11, 10))
    assert (request.round, request.dedupe_key) == (1, "invoice_not_sent:s1:2026-11-01")


def test_no_repeat_before_the_wait_is_over(repo: InMemoryRepository) -> None:
    _log_sent(repo, "invoice_not_sent:s1:2026-11-01", date(2026, 11, 8))
    assert _repeat(repo, date(2026, 11, 14)) == []  # 6 days later


def test_repeat_after_the_wait_with_its_own_key(repo: InMemoryRepository) -> None:
    _log_sent(repo, "invoice_not_sent:s1:2026-11-01", date(2026, 11, 8))
    (request,) = _repeat(repo, date(2026, 11, 15))  # 7 days later
    assert (request.round, request.dedupe_key) == (2, "invoice_not_sent:s1:2026-11-01:r2")
    _log_sent(repo, request.dedupe_key, date(2026, 11, 15))
    assert _repeat(repo, date(2026, 11, 20)) == []
    (third,) = _repeat(repo, date(2026, 11, 22))
    assert third.round == 3


def test_dry_run_rounds_do_not_count_as_sent(repo: InMemoryRepository, clock: FakeClock) -> None:
    requests = _repeat(repo, date(2026, 11, 10))
    _dispatcher(repo, FakeEmailSender(), clock).dispatch(requests)  # dry run
    (again,) = _repeat(repo, date(2026, 11, 30))
    assert again.round == 1


def test_repeats_need_the_log_and_today() -> None:
    report = _report(_finding(InvoiceStatus.OVERDUE))
    with pytest.raises(ValueError, match="sent-reminder log"):
        requests_from_findings(report, re_remind_after_days=7)
    with pytest.raises(ValueError, match=">= 1"):
        requests_from_findings(
            report, re_remind_after_days=0, sent=InMemoryRepository(), today=NOV1
        )


# ---- the monthly reminder check (invoices.reminder_day_of_month)


@pytest.mark.parametrize(
    ("today", "last_done_on", "due"),
    [
        (date(2026, 12, 7), None, False),  # before the day
        (date(2026, 12, 8), None, True),  # the day
        (date(2026, 12, 11), None, True),  # the Mac was off on the 8th: first run after
        (date(2026, 12, 9), date(2026, 12, 8), False),  # already done this month
        (date(2026, 12, 8), date(2026, 11, 8), True),  # done last month only
        (date(2026, 12, 9), date(2026, 12, 3), True),  # a check before the day doesn't count
        (date(2027, 1, 8), date(2026, 12, 8), True),  # a new year
    ],
)
def test_reminder_check_due_once_a_month_from_the_day(
    today: date, last_done_on: date | None, due: bool
) -> None:
    assert reminder_check_due(today, 8, last_done_on) is due


def test_reminder_check_without_a_day_is_every_run() -> None:
    assert reminder_check_due(date(2026, 12, 2), None, date(2026, 12, 2))


def test_next_reminder_check() -> None:
    assert next_reminder_check(date(2026, 12, 3), 8) == date(2026, 12, 8)
    assert next_reminder_check(date(2026, 12, 8), 8) == date(2027, 1, 8)
    assert next_reminder_check(date(2026, 11, 20), 8) == date(2026, 12, 8)
