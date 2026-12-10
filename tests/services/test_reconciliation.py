from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest

from invoice_tracking.domain.enums import (
    BillingMonth,
    Confidence,
    InvoiceMatchLevel,
    InvoiceStatus,
    LessonStatus,
    ReviewDecision,
    Source,
)
from invoice_tracking.domain.households import HouseholdIndex
from invoice_tracking.domain.lessons import MonthlyAttendance
from invoice_tracking.domain.models import (
    Attendance,
    InvoiceFinding,
    InvoiceSentEvent,
    LessonRecord,
    ParsedMatch,
    ReviewItem,
    SourceRef,
    Student,
    StudentInvoiceSent,
)
from invoice_tracking.domain.schedules import InvoiceScheduleBook
from invoice_tracking.ports.repository import review_ref_student_invoice
from invoice_tracking.services.reconciliation import (
    ReconciliationReport,
    ReconciliationService,
    billing_month_for,
    check_invoice_email,
    classify_invoice,
    count_family_invoices,
    due_by_billing_month,
    family_due_dates,
    match_student_invoices,
    only_attended,
)
from invoice_tracking.settings import ReconciliationRules, Settings, load_config
from tests.fakes import FakeClock, InMemoryRepository
from tests.fakes.fixtures import load_models


def _finding(family_id: str, status: InvoiceStatus) -> InvoiceFinding:
    return InvoiceFinding(
        level=InvoiceMatchLevel.FAMILY,
        family_id=family_id,
        scheduled_on=date(2026, 11, 1),
        student_ids=("s",),
        expected=1,
        found=0 if status is InvoiceStatus.OVERDUE else 1,
        status=status,
    )


def test_report_filters_overdue() -> None:
    findings = (_finding("a", InvoiceStatus.OVERDUE), _finding("b", InvoiceStatus.SENT_ON_TIME))
    report = ReconciliationReport(invoice_findings=findings)
    assert [f.family_id for f in report.overdue_invoices] == ["a"]


def test_unsent_invoice_is_overdue_the_day_after() -> None:
    status = classify_invoice(
        date(2026, 11, 15), None, False, date(2026, 11, 16), reminder_delay_days=1
    )
    assert status is InvoiceStatus.OVERDUE


DUE = date(2026, 11, 15)


@pytest.mark.parametrize(
    ("first_sent_on", "complete", "today", "delay", "expected"),
    [
        # sent in full
        (date(2026, 11, 15), True, date(2026, 11, 20), 1, InvoiceStatus.SENT_ON_TIME),  # on the day
        (date(2026, 11, 13), True, date(2026, 11, 20), 1, InvoiceStatus.SENT_ON_TIME),  # early
        (date(2026, 11, 16), True, date(2026, 11, 20), 1, InvoiceStatus.SENT_LATE),  # a day late
        (
            date(2026, 11, 16),
            True,
            date(2026, 11, 16),
            3,
            InvoiceStatus.SENT_LATE,
        ),  # delay irrelevant
        # nothing sent
        (None, False, date(2026, 11, 14), 1, InvoiceStatus.DUE),  # before the due date
        (None, False, date(2026, 11, 15), 1, InvoiceStatus.DUE),  # due today, delay 1
        (None, False, date(2026, 11, 16), 1, InvoiceStatus.OVERDUE),  # first run after
        (None, False, date(2026, 11, 15), 0, InvoiceStatus.OVERDUE),  # delay 0: due day itself
        (None, False, date(2026, 11, 17), 3, InvoiceStatus.DUE),  # inside a 3-day delay
        (None, False, date(2026, 11, 18), 3, InvoiceStatus.OVERDUE),  # delay used up
        # partly sent (1 of 2 siblings): still incomplete
        (date(2026, 11, 15), False, date(2026, 11, 14), 1, InvoiceStatus.DUE),
        (date(2026, 11, 15), False, date(2026, 11, 16), 1, InvoiceStatus.OVERDUE),
    ],
)
def test_classify_invoice(
    first_sent_on: date | None,
    complete: bool,
    today: date,
    delay: int,
    expected: InvoiceStatus,
) -> None:
    assert classify_invoice(DUE, first_sent_on, complete, today, delay) is expected


def test_classify_invoice_rejects_impossible_input() -> None:
    with pytest.raises(ValueError, match="first sent"):
        classify_invoice(DUE, None, True, DUE, 1)  # complete, but no evidence
    with pytest.raises(ValueError, match="reminder_delay_days"):
        classify_invoice(DUE, None, False, DUE, -1)


@pytest.mark.parametrize(
    ("due", "mode", "expected"),
    [
        (date(2026, 11, 1), BillingMonth.PREVIOUS, date(2026, 10, 1)),
        (date(2026, 11, 16), BillingMonth.PREVIOUS, date(2026, 10, 1)),
        (date(2026, 1, 1), BillingMonth.PREVIOUS, date(2025, 12, 1)),
        (date(2026, 11, 16), BillingMonth.SAME, date(2026, 11, 1)),
    ],
)
def test_billing_month_for(due: date, mode: BillingMonth, expected: date) -> None:
    assert billing_month_for(due, mode) == expected


# Family "fam" = Alex (a) + Jamie (j), both due Nov 1 (bills October); next due Dec 1.
OCT, SEP = date(2026, 10, 1), date(2026, 9, 1)
NOV1, DEC1, TODAY = date(2026, 11, 1), date(2026, 12, 1), date(2026, 11, 12)
BOTH = {NOV1: ("a", "j")}
STUDENT, FAMILY = InvoiceMatchLevel.STUDENT, InvoiceMatchLevel.FAMILY

Row = tuple[InvoiceMatchLevel, str, date, int, int, InvoiceStatus]


def _rows(findings: list[InvoiceFinding]) -> list[Row]:
    return [
        (f.level, f.subject_id, f.scheduled_on, f.expected, f.found, f.status) for f in findings
    ]


# ---- step 1: per student, from attachments naming the student and billing month


def _match(
    sent: Mapping[tuple[str, date], list[date]], due: Mapping[date, tuple[str, ...]] = BOTH
) -> tuple[list[Row], dict[date, tuple[str, ...]]]:
    findings, remaining = match_student_invoices(
        "fam", due, sent, billing_month=BillingMonth.PREVIOUS
    )
    return _rows(findings), remaining


def test_both_siblings_named_on_time() -> None:
    rows, remaining = _match({("a", OCT): [NOV1], ("j", OCT): [NOV1]})
    assert rows == [
        (STUDENT, "a", NOV1, 1, 1, InvoiceStatus.SENT_ON_TIME),
        (STUDENT, "j", NOV1, 1, 1, InvoiceStatus.SENT_ON_TIME),
    ]
    assert remaining == {}


def test_one_sibling_named_the_other_is_left_for_the_family_fallback() -> None:
    rows, remaining = _match({("a", OCT): [date(2026, 11, 3)]})
    assert rows == [(STUDENT, "a", NOV1, 1, 1, InvoiceStatus.SENT_LATE)]
    assert remaining == {NOV1: ("j",)}


def test_multi_month_email_credits_each_month() -> None:
    """One email on Nov 8 with Alex's September and October invoices."""
    due = {date(2026, 10, 1): ("a",), NOV1: ("a",)}
    rows, remaining = _match(
        {("a", SEP): [date(2026, 11, 8)], ("a", OCT): [date(2026, 11, 8)]}, due
    )
    assert rows == [
        (STUDENT, "a", date(2026, 10, 1), 1, 1, InvoiceStatus.SENT_LATE),
        (STUDENT, "a", NOV1, 1, 1, InvoiceStatus.SENT_LATE),
    ]
    assert remaining == {}


def test_invoice_for_another_month_does_not_count() -> None:
    rows, remaining = _match({("a", SEP): [NOV1]}, {NOV1: ("a",)})
    assert rows == []
    assert remaining == {NOV1: ("a",)}


def test_one_invoice_covers_every_due_date_billing_its_month() -> None:
    """Due Nov 1 and Nov 15 both bill October: Alex's one October invoice covers both
    (one invoice per student per billing month, decided Dec 2026)."""
    nov15 = date(2026, 11, 15)
    due = {NOV1: ("a",), nov15: ("a",)}
    rows, remaining = _match({("a", OCT): [date(2026, 11, 3), date(2026, 10, 30)]}, due)
    assert rows == [
        (STUDENT, "a", NOV1, 1, 1, InvoiceStatus.SENT_ON_TIME),  # earliest send: Oct 30
        (STUDENT, "a", nov15, 1, 1, InvoiceStatus.SENT_ON_TIME),
    ]
    assert remaining == {}


# SEVERAL-DUE-DATES (disabled Dec 2026, a later feature). Uncomment to restore.
# def test_kth_due_date_in_a_month_takes_kth_attachment() -> None:
#     """Due Nov 1 and Nov 16 both bill October; only one October invoice was sent."""
#     due = {NOV1: ("a",), date(2026, 11, 16): ("a",)}
#     rows, remaining = _match({("a", OCT): [NOV1]}, due)
#     assert rows == [(STUDENT, "a", NOV1, 1, 1, InvoiceStatus.SENT_ON_TIME)]
#     assert remaining == {date(2026, 11, 16): ("a",)}


# SEVERAL-DUE-DATES (disabled Dec 2026, a later feature). Uncomment to restore.
# def test_kth_due_dates_both_resolved_by_two_attachments_in_send_order() -> None:
#     """Every-two-weeks student: Nov 1 and Nov 15 both bill October; two sent."""
#     nov15 = date(2026, 11, 15)
#     due = {NOV1: ("a",), nov15: ("a",)}
#     rows, remaining = _match({("a", OCT): [date(2026, 11, 16), date(2026, 10, 30)]}, due)
#     assert rows == [
#         (STUDENT, "a", NOV1, 1, 1, InvoiceStatus.SENT_ON_TIME),  # earliest send: Oct 30
#         (STUDENT, "a", nov15, 1, 1, InvoiceStatus.SENT_LATE),  # second send: Nov 16
#     ]
#     assert remaining == {}


def test_resent_invoice_is_not_credited_to_another_month() -> None:
    """The October invoice sent twice still leaves November's due date unresolved."""
    due = {NOV1: ("a",), DEC1: ("a",)}  # bill October and November
    rows, remaining = _match({("a", OCT): [NOV1, date(2026, 11, 20)]}, due)
    assert rows == [(STUDENT, "a", NOV1, 1, 1, InvoiceStatus.SENT_ON_TIME)]
    assert remaining == {DEC1: ("a",)}


def test_findings_record_the_send_date_and_family() -> None:
    findings, _ = match_student_invoices(
        "fam-x",
        {NOV1: ("a",)},
        {("a", OCT): [date(2026, 10, 29)]},
        billing_month=BillingMonth.PREVIOUS,
    )
    (finding,) = findings
    assert (finding.family_id, finding.sent_on) == ("fam-x", date(2026, 10, 29))


def test_same_billing_month_setting() -> None:
    """With billing_month 'same', the Nov 1 due date wants the November invoice."""
    findings, remaining = match_student_invoices(
        "fam", {NOV1: ("a",)}, {("a", OCT): [NOV1]}, billing_month=BillingMonth.SAME
    )
    assert findings == []
    assert remaining == {NOV1: ("a",)}


# ---- step 2: family fallback, counting attachments that named no known student


def _event(
    sent_on: date,
    unnamed: int,
    months: tuple[date, ...] = (),
    by_month: tuple[tuple[date, int], ...] = (),
) -> InvoiceSentEvent:
    match = ParsedMatch(
        target_id="fam",
        score=1.0,
        confidence=Confidence.HIGH,
        source_text="recipient",
        rule_id="recipient_email",
    )
    return InvoiceSentEvent(
        email_message_id=f"m-{sent_on}-{unnamed}",
        sent_on=sent_on,
        invoice_attachments=unnamed,
        unnamed_invoice_count=unnamed,
        unnamed_by_month=by_month,
        billing_months=months,
        match=match,
    )


def _count(
    evidence: list[InvoiceSentEvent], due: Mapping[date, tuple[str, ...]] = BOTH
) -> list[Row]:
    findings = count_family_invoices(
        "fam",
        due,
        DEC1,
        evidence,
        billing_month=BillingMonth.PREVIOUS,
        early_days=2,
        today=TODAY,
        reminder_delay_days=1,
    )
    return _rows(findings)


@pytest.mark.parametrize(
    ("evidence", "expected"),
    [
        ([_event(NOV1, 2)], [(FAMILY, "fam", NOV1, 2, 2, InvoiceStatus.SENT_ON_TIME)]),
        ([_event(NOV1, 1)], [(FAMILY, "fam", NOV1, 2, 1, InvoiceStatus.OVERDUE)]),
        ([_event(date(2026, 11, 3), 2)], [(FAMILY, "fam", NOV1, 2, 2, InvoiceStatus.SENT_LATE)]),
        (
            [_event(date(2026, 10, 30), 2)],
            [(FAMILY, "fam", NOV1, 2, 2, InvoiceStatus.SENT_ON_TIME)],
        ),
        (
            [_event(NOV1, 2), _event(NOV1, 2)],
            [(FAMILY, "fam", NOV1, 2, 4, InvoiceStatus.SENT_ON_TIME)],
        ),
    ],
    ids=["both-on-time", "one-missing", "late", "early", "re-sent"],
)
def test_count_family_invoices(evidence: list[InvoiceSentEvent], expected: list[Row]) -> None:
    assert _count(evidence) == expected


def test_nothing_unnamed_sent_means_the_missing_students_are_known() -> None:
    """No unnamed attachment in the window: no ambiguity, one finding per student."""
    assert _count([]) == [
        (STUDENT, "a", NOV1, 1, 0, InvoiceStatus.OVERDUE),
        (STUDENT, "j", NOV1, 1, 0, InvoiceStatus.OVERDUE),
    ]


def test_extra_invoices_never_spill_into_the_next_window() -> None:
    due = {date(2026, 10, 1): ("a", "j"), NOV1: ("a", "j")}
    got = _count([_event(date(2026, 10, 1), 4)], due)
    assert got[0] == (FAMILY, "fam", date(2026, 10, 1), 2, 4, InvoiceStatus.SENT_ON_TIME)
    assert got[1:] == [
        (STUDENT, "a", NOV1, 1, 0, InvoiceStatus.OVERDUE),
        (STUDENT, "j", NOV1, 1, 0, InvoiceStatus.OVERDUE),
    ]


# Oct 1 bills September, Nov 1 bills October.
TWO_MONTHS = {date(2026, 10, 1): ("a", "j"), NOV1: ("a", "j")}


def test_unnamed_multi_month_email_credits_every_month_it_covers() -> None:
    """Sent Nov 8, covers September + October: 2 siblings x 2 months = 4 invoices."""
    got = _count([_event(date(2026, 11, 8), 4, (SEP, OCT))], TWO_MONTHS)
    assert got == [
        (FAMILY, "fam", date(2026, 10, 1), 2, 2, InvoiceStatus.SENT_LATE),
        (FAMILY, "fam", NOV1, 2, 2, InvoiceStatus.SENT_LATE),
    ]


def test_short_multi_month_email_fills_the_oldest_month_first() -> None:
    got = _count([_event(date(2026, 11, 8), 3, (SEP, OCT))], TWO_MONTHS)
    assert got == [
        (FAMILY, "fam", date(2026, 10, 1), 2, 2, InvoiceStatus.SENT_LATE),
        (FAMILY, "fam", NOV1, 2, 1, InvoiceStatus.OVERDUE),
    ]


def test_unnamed_invoice_with_a_month_counts_for_that_month() -> None:
    """3 unnamed: 2 say "October", 1 has no month. October gets its 2; the month-less
    one goes to September (the only month still short). Pooling oldest-first would
    instead have filled September and left October short."""
    got = _count([_event(date(2026, 11, 8), 3, (SEP, OCT), ((OCT, 2),))], TWO_MONTHS)
    assert got == [
        (FAMILY, "fam", date(2026, 10, 1), 2, 1, InvoiceStatus.OVERDUE),
        (FAMILY, "fam", NOV1, 2, 2, InvoiceStatus.SENT_LATE),
    ]


def test_unnamed_invoice_month_is_never_moved_to_another_month() -> None:
    """4 unnamed all saying "October": October is over-sent, September gets nothing."""
    got = _count([_event(date(2026, 11, 8), 4, (OCT,), ((OCT, 4),))], TWO_MONTHS)
    assert got == [
        (STUDENT, "a", date(2026, 10, 1), 1, 0, InvoiceStatus.OVERDUE),
        (STUDENT, "j", date(2026, 10, 1), 1, 0, InvoiceStatus.OVERDUE),
        (FAMILY, "fam", NOV1, 2, 4, InvoiceStatus.SENT_LATE),
    ]


def test_month_less_invoices_never_go_to_a_month_the_email_does_not_cover() -> None:
    """ "Invoices for August and September", 4 unnamed, no months in filenames:
    the October due date (Nov 1) gets nothing from this email."""
    aug = date(2026, 8, 1)
    due = {date(2026, 9, 1): ("a", "j"), date(2026, 10, 1): ("a", "j"), NOV1: ("a", "j")}
    got = _count([_event(date(2026, 11, 8), 4, (aug, SEP))], due)
    assert got == [
        (FAMILY, "fam", date(2026, 9, 1), 2, 2, InvoiceStatus.SENT_LATE),
        (FAMILY, "fam", date(2026, 10, 1), 2, 2, InvoiceStatus.SENT_LATE),
        (STUDENT, "a", NOV1, 1, 0, InvoiceStatus.OVERDUE),
        (STUDENT, "j", NOV1, 1, 0, InvoiceStatus.OVERDUE),
    ]


def test_single_student_family_expects_one() -> None:
    assert _count([_event(NOV1, 1)], {NOV1: ("a",)}) == [
        (FAMILY, "fam", NOV1, 1, 1, InvoiceStatus.SENT_ON_TIME)
    ]


def test_email_before_the_first_window_is_ignored() -> None:
    """Sent Oct 20, before Nov 1's window (Oct 30 onward): it belongs to October."""
    assert _count([_event(date(2026, 10, 20), 2)], {NOV1: ("a",)}) == [
        (STUDENT, "a", NOV1, 1, 0, InvoiceStatus.OVERDUE)
    ]


def test_last_window_ends_at_the_following_due_date() -> None:
    """Sent Nov 29: Dec 1 - 2 early days = Nov 29 starts December's window."""
    assert _count([_event(date(2026, 11, 29), 1)], {NOV1: ("a",)}) == [
        (STUDENT, "a", NOV1, 1, 0, InvoiceStatus.OVERDUE)
    ]


def test_without_a_following_due_date_the_last_window_stays_open() -> None:
    findings = count_family_invoices(
        "fam",
        {NOV1: ("a",)},
        None,
        [_event(date(2026, 12, 20), 1)],
        billing_month=BillingMonth.PREVIOUS,
        early_days=2,
        today=TODAY,
        reminder_delay_days=1,
    )
    assert _rows(findings) == [(FAMILY, "fam", NOV1, 1, 1, InvoiceStatus.SENT_LATE)]


def test_month_named_for_a_month_with_no_due_date_is_dropped() -> None:
    """An unnamed "August" invoice when no due date in range bills August."""
    got = _count([_event(NOV1, 1, (date(2026, 8, 1),), ((date(2026, 8, 1), 1),))])
    assert got == [
        (STUDENT, "a", NOV1, 1, 0, InvoiceStatus.OVERDUE),
        (STUDENT, "j", NOV1, 1, 0, InvoiceStatus.OVERDUE),
    ]


def test_no_due_dates_no_findings() -> None:
    assert _count([_event(NOV1, 2)], {}) == []


@pytest.mark.parametrize(
    ("event", "unknown"),
    [
        (_event(NOV1, 2), True),  # unnamed, no month anywhere
        (_event(NOV1, 2, (OCT,)), False),  # subject gives October
        (_event(NOV1, 1, (OCT,), ((OCT, 1),)), False),  # filename gives October
        (_event(NOV1, 0), False),  # nothing unnamed
    ],
)
def test_months_unknown(event: InvoiceSentEvent, unknown: bool) -> None:
    assert event.months_unknown is unknown


# ---- step 3: each invoice email carries active students x months invoices


def test_due_by_billing_month_groups_due_dates_by_the_month_they_bill() -> None:
    due = {date(2026, 10, 1): ("a", "j"), NOV1: ("a",), date(2026, 11, 16): ("a",)}
    assert due_by_billing_month(due, BillingMonth.PREVIOUS) == {
        SEP: ("a", "j"),
        OCT: ("a",),  # two due dates bill October: still one invoice (one per month)
    }


def _check(
    email: InvoiceSentEvent,
    named: list[tuple[str, date]],
    due_by_month: Mapping[date, tuple[str, ...]],
) -> tuple[int, int, tuple[tuple[str, date], ...], bool] | None:
    result = check_invoice_email("fam", email, named, due_by_month)
    if result is None:
        return None
    return (result.expected, result.found, result.missing, result.complete)


def _named_email(names: list[tuple[str, date]], months: tuple[date, ...]) -> InvoiceSentEvent:
    return _event(date(2026, 11, 10), 0, months).model_copy(
        update={"invoice_attachments": len(names)}
    )


SIBLINGS_BOTH_MONTHS = {SEP: ("a", "j"), OCT: ("a", "j")}


def test_email_for_two_siblings_and_two_months_expects_four() -> None:
    named = [("a", SEP), ("j", SEP), ("a", OCT), ("j", OCT)]
    email = _named_email(named, (SEP, OCT))
    assert _check(email, named, SIBLINGS_BOTH_MONTHS) == (4, 4, (), True)


def test_email_missing_one_sibling_month_names_the_gap() -> None:
    """Fixture msg-fake-009: Jamie's October invoice is missing."""
    named = [("a", SEP), ("j", SEP), ("a", OCT)]
    email = _named_email(named, (SEP, OCT))
    assert _check(email, named, SIBLINGS_BOTH_MONTHS) == (4, 3, (("j", OCT),), False)


def test_email_expects_only_students_active_in_each_month() -> None:
    """Jamie started in October: 1 (September) + 2 (October) = 3 expected."""
    named = [("a", SEP), ("a", OCT), ("j", OCT)]
    email = _named_email(named, (SEP, OCT))
    assert _check(email, named, {SEP: ("a",), OCT: ("a", "j")}) == (3, 3, (), True)


def test_unnamed_email_is_checked_by_count_only() -> None:
    email = _event(date(2026, 11, 10), 3, (SEP, OCT))
    assert _check(email, [], SIBLINGS_BOTH_MONTHS) == (4, 3, (), False)


def test_email_with_unknown_months_is_not_checked() -> None:
    assert _check(_event(NOV1, 2), [], SIBLINGS_BOTH_MONTHS) is None


def test_month_nobody_was_due_for_adds_nothing() -> None:
    """Covers September and October, but only Alex was due, and only in October."""
    email = _named_email([("a", OCT)], (SEP, OCT))
    assert _check(email, [("a", OCT)], {OCT: ("a",)}) == (1, 1, (), True)


def test_extra_invoice_still_complete() -> None:
    email = _named_email([("a", OCT), ("a", OCT)], (OCT,))  # sent twice
    assert _check(email, [("a", OCT), ("a", OCT)], {OCT: ("a",)}) == (1, 2, (), True)


def test_extra_invoice_does_not_hide_a_missing_student() -> None:
    """2 attachments for 2 due, but both are Alex's: Jamie is still missing."""
    named = [("a", OCT), ("a", OCT)]
    email = _named_email(named, (OCT,))
    assert _check(email, named, {OCT: ("a", "j")}) == (2, 2, (("j", OCT),), False)


def test_check_carries_the_email_identity() -> None:
    email = _named_email([("a", OCT)], (OCT,))
    result = check_invoice_email("fam-x", email, [("a", OCT)], {OCT: ("a",)})
    assert result is not None
    assert (result.email_message_id, result.family_id, result.sent_on) == (
        email.email_message_id,
        "fam-x",
        email.sent_on,
    )


def test_family_due_dates_counts_only_active_siblings(settings: Settings) -> None:
    students = load_models("tutorbird/students.json", Student)
    schedules = InvoiceScheduleBook.from_config({"defaults": {"cadence": "monthly", "day": 1}})
    riley = [s for s in students if s.family_id == "fam-placeholder"]  # inactive from Nov 1
    due = family_due_dates(riley, schedules, date(2026, 10, 1), date(2026, 12, 31))
    assert due == {date(2026, 10, 1): ("TB-S-0003",)}  # Nov 1 and Dec 1 dropped


def test_siblings_on_different_schedules_get_separate_dates() -> None:
    students = load_models("tutorbird/students.json", Student)
    example = [s for s in students if s.family_id == "fam-example"]
    schedules = InvoiceScheduleBook.from_config(
        {
            "defaults": {"cadence": "monthly", "day": 1},
            "students": [{"student_id": "TB-S-0004", "cadence": "monthly", "day": 15}],
        }
    )
    due = family_due_dates(example, schedules, date(2026, 11, 1), date(2026, 11, 30))
    assert due == {date(2026, 11, 1): ("TB-S-0001",), date(2026, 11, 15): ("TB-S-0004",)}


def _split_sibling(student_id: str, family_id: str, **kwargs: Any) -> Student:
    """A sibling TutorBird put in its own family account, same parent email."""
    return Student(
        student_id=student_id,
        display_name=f"Student {student_id}",
        family_id=family_id,
        family_email="pat@example.test",
        source=SourceRef(source=Source.TUTORBIRD_ZAPIER_TABLES, source_id=student_id),
        **kwargs,
    )


def test_household_siblings_on_one_date_are_expected_together() -> None:
    """Siblings split across family IDs are one household, so one date expects both."""
    siblings = [_split_sibling("s2", "fam-b"), _split_sibling("s1", "fam-a")]
    households = HouseholdIndex.build(siblings).group(siblings)
    assert list(households) == ["fam-a"]
    schedules = InvoiceScheduleBook.from_config({"defaults": {"cadence": "monthly", "day": 1}})
    due = family_due_dates(households["fam-a"], schedules, NOV1, date(2026, 11, 30))
    assert due == {NOV1: ("s1", "s2")}


def test_inactive_sibling_without_dates_is_never_due() -> None:
    siblings = [_split_sibling("s1", "fam-a"), _split_sibling("s2", "fam-a", active=False)]
    schedules = InvoiceScheduleBook.from_config({"defaults": {"cadence": "monthly", "day": 1}})
    due = family_due_dates(siblings, schedules, date(2026, 10, 1), date(2026, 11, 30))
    assert due == {date(2026, 10, 1): ("s1",), NOV1: ("s1",)}


def test_family_due_dates_empty_when_nobody_active() -> None:
    siblings = [_split_sibling("s1", "fam-a", active=False)]
    schedules = InvoiceScheduleBook.from_config({"defaults": {"cadence": "monthly", "day": 1}})
    assert family_due_dates(siblings, schedules, NOV1, date(2026, 11, 30)) == {}


# ---- put it together: ReconciliationService.run over the in-memory store

MONTHLY_1ST = InvoiceScheduleBook.from_config({"defaults": {"cadence": "monthly", "day": 1}})


def _sibling(student_id: str, family_id: str = "fam-a") -> Student:
    return Student(
        student_id=student_id,
        display_name=f"Student {student_id}",
        family_id=family_id,
        family_email=f"{family_id}@example.test",
        source=SourceRef(source=Source.TUTORBIRD_ZAPIER_TABLES, source_id=student_id),
    )


def _named(student: str, month: date, sent_on: date, message: str, *, sure: bool = True):  # type: ignore[no-untyped-def]
    return StudentInvoiceSent(
        email_message_id=message,
        attachment_name=f"Invoice to {student}_{month:%B %Y}.pdf",
        sent_on=sent_on,
        billing_month=month,
        match=ParsedMatch(
            target_id=student,
            score=1.0 if sure else 0.7,
            confidence=Confidence.HIGH if sure else Confidence.MEDIUM,
            source_text="filename",
            rule_id="invoice_to_student_month",
        ),
    )


def _summary(message: str, sent_on: date, attachments: int, months: tuple[date, ...]):  # type: ignore[no-untyped-def]
    return InvoiceSentEvent(
        email_message_id=message,
        sent_on=sent_on,
        invoice_attachments=attachments,
        unnamed_invoice_count=0,
        billing_months=months,
        match=ParsedMatch(
            target_id="fam-a",
            score=1.0,
            confidence=Confidence.HIGH,
            source_text="fam-a@example.test",
            rule_id="recipient_email",
        ),
    )


@pytest.fixture
def store(repo: InMemoryRepository) -> InMemoryRepository:
    """Siblings s1 + s2 (monthly on the 1st). Today is Nov 12 (FakeClock).
    - October (due Nov 1): s1 sent Oct 30 (on time), s2 sent Nov 3 (late), one email;
    - September (due Oct 1): only s1 sent, Sep 30 (on time); s2 missing;
    - a review-pending invoice for s2's September must not count."""
    repo.upsert_students([_sibling("s1"), _sibling("s2")])
    repo.upsert_student_invoices_sent(
        [
            _named("s1", OCT, date(2026, 10, 30), "m-oct-1"),
            _named("s2", OCT, date(2026, 11, 3), "m-oct-2"),
            _named("s1", SEP, date(2026, 9, 30), "m-sep"),
            _named("s2", SEP, date(2026, 10, 5), "m-sep-unsure", sure=False),
        ]
    )
    repo.upsert_invoice_sent_events(
        [
            _summary("m-oct-1", date(2026, 10, 30), 1, (OCT,)),
            _summary("m-oct-2", date(2026, 11, 3), 1, (OCT,)),
            _summary("m-sep", date(2026, 9, 30), 1, (SEP,)),  # sent alone: s2 missing
        ]
    )
    return repo


def _reconcile(  # type: ignore[no-untyped-def]
    settings: Settings,
    repo: InMemoryRepository,
    clock: FakeClock,
    window: ReconciliationRules | None = None,
):
    """Reconcile with the repo's rules, but a fixed window (120 days, no start date) by
    default, so these tests don't depend on the business's ``start_on``."""
    rules = load_config(settings).rules
    window = window or ReconciliationRules(lookback_days=120, start_on=None)
    return ReconciliationService(
        repository=repo,
        rules=rules.model_copy(update={"reconciliation": window}),
        schedules=MONTHLY_1ST,
        clock=clock,
    ).run()


def test_service_run(settings: Settings, store: InMemoryRepository, clock: FakeClock) -> None:
    report = _reconcile(settings, store, clock)
    rows = {(f.scheduled_on, f.subject_id): f.status for f in report.invoice_findings}
    assert rows[(NOV1, "s1")] is InvoiceStatus.SENT_ON_TIME
    assert rows[(NOV1, "s2")] is InvoiceStatus.SENT_LATE
    assert rows[(date(2026, 10, 1), "s1")] is InvoiceStatus.SENT_ON_TIME
    assert rows[(date(2026, 10, 1), "s2")] is InvoiceStatus.OVERDUE  # pending review: not counted
    # nothing at all for August (due Sep 1) and July (due Aug 1): both siblings overdue
    assert rows[(date(2026, 9, 1), "s1")] is InvoiceStatus.OVERDUE
    assert rows[(date(2026, 8, 1), "s2")] is InvoiceStatus.OVERDUE
    assert {f.family_id for f in report.invoice_findings} == {"fam-a"}


def test_window_is_the_lookback_period(
    settings: Settings, store: InMemoryRepository, clock: FakeClock
) -> None:
    """lookback_days 120 from Nov 12 starts Jul 15: Aug 1 is the first due date."""
    report = _reconcile(settings, store, clock)
    assert min(f.scheduled_on for f in report.invoice_findings) == date(2026, 8, 1)
    assert max(f.scheduled_on for f in report.invoice_findings) == NOV1  # Dec 1 is future


def test_no_due_date_before_start_on(
    settings: Settings, store: InMemoryRepository, clock: FakeClock
) -> None:
    """A long window still never reaches back before ``start_on``."""
    window = ReconciliationRules(lookback_days=184, start_on=date(2026, 10, 1))
    report = _reconcile(settings, store, clock, window)
    assert min(f.scheduled_on for f in report.invoice_findings) == date(2026, 10, 1)


def test_window_start() -> None:
    today = date(2026, 12, 31)
    assert ReconciliationRules(lookback_days=184).window_start(today) == date(2026, 6, 30)
    floored = ReconciliationRules(lookback_days=184, start_on=date(2026, 9, 1))
    assert floored.window_start(today) == date(2026, 9, 1)
    assert floored.window_start(date(2027, 6, 1)) == date(2026, 11, 29)  # floor passed


def test_184_days_always_hold_6_monthly_due_dates() -> None:
    """The default window holds six due dates on the 1st, whatever the day of the year."""
    rules = ReconciliationRules()
    day = date(2026, 1, 1)
    while day.year == 2026:
        start = rules.window_start(day)
        firsts = [
            date(y, m, 1)
            for y in (2025, 2026)
            for m in range(1, 13)
            if start <= date(y, m, 1) <= day
        ]
        assert len(firsts) >= 6, day
        day += timedelta(days=1)


def test_findings_and_email_checks_are_saved(
    settings: Settings, store: InMemoryRepository, clock: FakeClock
) -> None:
    report = _reconcile(settings, store, clock)
    assert list(store.list_invoice_findings()) == list(report.invoice_findings)
    assert list(store.list_invoice_email_checks()) == list(report.email_checks)
    assert report.staff_balances == ()  # no staff roster here


def test_only_emails_whose_gap_is_still_open_are_short(
    settings: Settings, store: InMemoryRepository, clock: FakeClock
) -> None:
    """October went out as two one-sibling emails: October is complete, so neither is
    short. September's email is still short: s2's September invoice was never sent."""
    report = _reconcile(settings, store, clock)
    short = {c.email_message_id: (c.expected, c.found, c.missing) for c in report.incomplete_emails}
    assert short == {"m-sep": (2, 1, (("s2", SEP),))}
    assert len(report.email_checks) == 1  # the two October checks drop out entirely


def test_follow_up_email_clears_the_short_one(
    settings: Settings, store: InMemoryRepository, clock: FakeClock
) -> None:
    """Sending s2's September invoice in a follow-up email resolves September."""
    store.upsert_student_invoices_sent([_named("s2", SEP, date(2026, 11, 5), "m-sep-2")])
    store.upsert_invoice_sent_events([_summary("m-sep-2", date(2026, 11, 5), 1, (SEP,))])
    report = _reconcile(settings, store, clock)
    assert report.incomplete_emails == ()


def test_missing_list_keeps_only_what_is_still_unsent(
    settings: Settings, repo: InMemoryRepository, clock: FakeClock
) -> None:
    """One email for Sep + Oct carried only s1's two invoices; s2's October was sent
    later on its own. The first email is still short, but only s2's September."""
    repo.upsert_students([_sibling("s1"), _sibling("s2")])
    repo.upsert_student_invoices_sent(
        [
            _named("s1", SEP, date(2026, 11, 2), "m-both"),
            _named("s1", OCT, date(2026, 11, 2), "m-both"),
            _named("s2", OCT, date(2026, 11, 4), "m-late"),
        ]
    )
    repo.upsert_invoice_sent_events(
        [
            _summary("m-both", date(2026, 11, 2), 2, (SEP, OCT)),
            _summary("m-late", date(2026, 11, 4), 1, (OCT,)),
        ]
    )
    (short,) = _reconcile(settings, repo, clock).incomplete_emails
    assert short.email_message_id == "m-both"
    assert short.missing == (("s2", SEP),)  # (s2, October) was sent later: dropped


def test_reassigning_in_review_changes_the_result(
    settings: Settings, store: InMemoryRepository, clock: FakeClock
) -> None:
    """Accepting the unsure September invoice resolves s2's Oct 1 due date (late)."""
    unsure = next(
        e
        for e in store.list_student_invoices_sent(accepted_only=False)
        if e.email_message_id == "m-sep-unsure"
    )
    store.add_review_items(
        [ReviewItem(review_id="r1", source=review_ref_student_invoice(unsure), match=unsure.match)]
    )
    store.decide("r1", ReviewDecision.ACCEPTED)
    report = _reconcile(settings, store, clock)
    rows = {(f.scheduled_on, f.subject_id): f.status for f in report.invoice_findings}
    assert rows[(date(2026, 10, 1), "s2")] is InvoiceStatus.SENT_LATE


def test_run_is_repeatable(settings: Settings, store: InMemoryRepository, clock: FakeClock) -> None:
    first = _reconcile(settings, store, clock)
    assert _reconcile(settings, store, clock) == first


def test_inactive_student_has_no_findings(
    settings: Settings, repo: InMemoryRepository, clock: FakeClock
) -> None:
    repo.upsert_students([_sibling("s1"), _sibling("s9").model_copy(update={"active": False})])
    report = _reconcile(settings, repo, clock)
    assert {f.subject_id for f in report.invoice_findings} == {"s1"}


def test_household_spanning_two_family_ids_is_reconciled_once(
    settings: Settings, repo: InMemoryRepository, clock: FakeClock
) -> None:
    """Siblings TutorBird split (fam-b, fam-a) with one email: one household, fam-a."""
    split = _sibling("s2", "fam-b").model_copy(update={"family_email": "fam-a@example.test"})
    repo.upsert_students([_sibling("s1"), split])
    report = _reconcile(settings, repo, clock)
    assert {f.family_id for f in report.invoice_findings} == {"fam-a"}
    assert {f.subject_id for f in report.invoice_findings} == {"s1", "s2"}


# ---- first vs last send


def test_student_finding_keeps_the_first_and_last_send() -> None:
    """October invoice sent Oct 30, then re-sent Nov 4: on time, last sent Nov 4."""
    findings, _ = match_student_invoices(
        "fam",
        {NOV1: ("a",)},
        {("a", OCT): [date(2026, 11, 4), date(2026, 10, 30)]},
        billing_month=BillingMonth.PREVIOUS,
    )
    (f,) = findings
    assert (f.status, f.sent_on, f.last_sent_on) == (
        InvoiceStatus.SENT_ON_TIME,
        date(2026, 10, 30),
        date(2026, 11, 4),
    )


def test_family_finding_keeps_the_first_and_last_send() -> None:
    """Two emails credited to Nov 1: Oct 30 (1 invoice) and a follow-up Nov 5 (1)."""
    findings = count_family_invoices(
        "fam",
        BOTH,
        DEC1,
        [_event(date(2026, 10, 30), 1), _event(date(2026, 11, 5), 1)],
        billing_month=BillingMonth.PREVIOUS,
        early_days=2,
        today=TODAY,
        reminder_delay_days=1,
    )
    (f,) = findings
    assert (f.found, f.sent_on, f.last_sent_on) == (2, date(2026, 10, 30), date(2026, 11, 5))


# ---- only students who had a lesson that month are expected (invoices.lessons_from)


def _attendance(attended: set[tuple[str, date]], covered: set[date]) -> MonthlyAttendance:
    return MonthlyAttendance(frozenset(attended), frozenset(covered))


def test_only_attended_drops_students_without_a_lesson_that_month() -> None:
    due = {NOV1: ("a", "j"), DEC1: ("a", "j")}  # bill October and November
    seen = _attendance({("a", OCT), ("j", OCT), ("j", date(2026, 11, 1))}, {OCT, NOV1})
    kept = only_attended(due, seen, billing_month=BillingMonth.PREVIOUS, lessons_from=SEP)
    assert kept == {NOV1: ("a", "j"), DEC1: ("j",)}


def test_only_attended_drops_a_due_date_nobody_attended() -> None:
    seen = _attendance(set(), {OCT})  # the calendar has October, but nobody came
    kept = only_attended(BOTH, seen, billing_month=BillingMonth.PREVIOUS, lessons_from=SEP)
    assert kept == {}


def test_only_attended_keeps_months_the_calendar_does_not_cover() -> None:
    """No lessons at all for October (calendar not synced): the schedule decides."""
    seen = _attendance(set(), {SEP})
    kept = only_attended(BOTH, seen, billing_month=BillingMonth.PREVIOUS, lessons_from=SEP)
    assert kept == BOTH


def test_only_attended_keeps_months_before_lessons_from() -> None:
    seen = _attendance(set(), {OCT})
    later = date(2026, 11, 15)  # the day is ignored: from November
    assert (
        only_attended(BOTH, seen, billing_month=BillingMonth.PREVIOUS, lessons_from=later) == BOTH
    )
    assert only_attended(BOTH, seen, billing_month=BillingMonth.PREVIOUS, lessons_from=None) == BOTH


def test_service_expects_only_students_who_had_a_lesson(
    settings: Settings, store: InMemoryRepository, clock: FakeClock
) -> None:
    """October: s1 had a lesson, s2 was only absent with notice. September: s1 came,
    s2 had nothing. November: s2 was absent without notice, which is billable."""

    def lesson(event_id: str, day: date, who: str, status: LessonStatus) -> LessonRecord:
        return LessonRecord(
            event_id=event_id,
            starts_at=datetime(day.year, day.month, day.day, 12, tzinfo=UTC),
            minutes=60,
            status=status,
            students=(f"Student {who}",),
            match=ParsedMatch(
                target_id=None, score=1.0, confidence=Confidence.HIGH, source_text="", rule_id="t"
            ),
        )

    store.replace_lessons(
        datetime(2026, 1, 1, tzinfo=UTC),
        datetime(2027, 1, 1, tzinfo=UTC),
        [
            lesson("e1", date(2026, 10, 7), "s1", LessonStatus.OWNER),
            lesson("e2", date(2026, 10, 7), "s2", LessonStatus.ABSENT),
            lesson("e3", date(2026, 9, 9), "s1", LessonStatus.STAFF),
            lesson("e4", date(2026, 11, 4), "s2", LessonStatus.ABSENT),
        ],
    )
    store.replace_attendance(
        [Attendance(student_id="s2", event_on=date(2026, 10, 7), attendance="Absent, notice given")]
    )
    rules = load_config(settings).rules
    rules = rules.model_copy(
        update={
            "reconciliation": ReconciliationRules(lookback_days=120, start_on=None),
            "invoices": rules.invoices.model_copy(update={"lessons_from": SEP}),
        }
    )
    clock.current = datetime(2026, 12, 12, 12, tzinfo=UTC)  # Dec 1 has passed
    report = ReconciliationService(
        repository=store, rules=rules, schedules=MONTHLY_1ST, clock=clock
    ).run()
    rows = {(f.scheduled_on, f.subject_id): f.status for f in report.invoice_findings}
    assert rows[(NOV1, "s1")] is InvoiceStatus.SENT_ON_TIME
    assert (NOV1, "s2") not in rows  # only absent with notice in October
    assert rows[(date(2026, 10, 1), "s1")] is InvoiceStatus.SENT_ON_TIME
    assert (date(2026, 10, 1), "s2") not in rows  # no September lesson
    # August (due Sep 1) is before lessons_from: both still expected
    assert rows[(date(2026, 9, 1), "s2")] is InvoiceStatus.OVERDUE
    # November: absent without notice is billable, so s2 is expected (and overdue)
    assert rows[(DEC1, "s2")] is InvoiceStatus.OVERDUE
