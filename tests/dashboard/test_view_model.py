from __future__ import annotations

from dataclasses import asdict
from datetime import UTC, date, datetime

import pytest

from invoice_tracking.dashboard.view_model import (
    STATUS_LABELS,
    load_dashboard_data,
    placeholder_data,
)
from invoice_tracking.domain.enums import (
    BillingMonth,
    Confidence,
    InvoiceMatchLevel,
    InvoiceStatus,
    ReminderKind,
    ReminderOutcome,
    ReviewDecision,
    Source,
    StaffPaymentStatus,
)
from invoice_tracking.domain.models import (
    InvoiceEmailCheck,
    InvoiceFinding,
    ParsedMatch,
    RawEmail,
    Reminder,
    ReviewItem,
    SourceRef,
    Staff,
    Student,
)
from tests.fakes import InMemoryRepository


def test_placeholder_summary_counts() -> None:
    data = placeholder_data(date(2026, 11, 12))
    s = data.summary
    assert data.is_placeholder
    assert (s.invoices_past_due, s.invoices_overdue) == (3, 1)
    assert (s.staff_due, s.staff_paid, s.staff_overdue) == (2, 1, 1)
    assert s.review_pending == 2


def test_every_status_has_a_label() -> None:
    assert set(InvoiceStatus) | set(StaffPaymentStatus) <= set(STATUS_LABELS)


def test_load_from_an_empty_repository() -> None:
    data = load_dashboard_data(InMemoryRepository())
    assert not data.is_placeholder
    assert (data.invoices, data.review) == ((), ())
    assert data.summary.last_sync_at is None


# ---- a fictional store: Pat Example's children s1 + s2, Sam Sample's s3

OCT, NOV1, OCT1 = date(2026, 10, 1), date(2026, 11, 1), date(2026, 10, 1)


def _student(sid: str, name: str, parent: str | None, family: str = "fam-a") -> Student:
    return Student(
        student_id=sid,
        display_name=name,
        family_id=family,
        family_name=parent,
        source=SourceRef(source=Source.TUTORBIRD_ZAPIER_TABLES, source_id=sid),
    )


def _match(target: str | None, rule: str, source_text: str = "text") -> ParsedMatch:
    return ParsedMatch(
        target_id=target,
        score=0.7,
        confidence=Confidence.MEDIUM,
        source_text=source_text,
        rule_id=rule,
    )


@pytest.fixture
def store() -> InMemoryRepository:
    repo = InMemoryRepository()
    repo.upsert_students(
        [
            _student("s1", "Alex Example", "Pat Example"),
            _student("s2", "Jamie Example", None),  # parent only on the sibling
            _student("s3", "Jordan Sample", "Sam Sample", "fam-b"),
        ]
    )
    repo.upsert_staff([Staff(staff_id="st-1", name="Morgan Teacher")])
    repo.replace_findings(
        [
            InvoiceFinding(
                level=InvoiceMatchLevel.STUDENT,
                family_id="fam-b",
                scheduled_on=OCT1,
                student_ids=("s3",),
                expected=1,
                found=1,
                status=InvoiceStatus.SENT_ON_TIME,
                sent_on=OCT1,
            ),
            InvoiceFinding(
                level=InvoiceMatchLevel.FAMILY,
                family_id="fam-a",
                scheduled_on=NOV1,
                student_ids=("s1", "s2"),
                expected=2,
                found=1,
                status=InvoiceStatus.OVERDUE,
                sent_on=date(2026, 11, 3),
            ),
            InvoiceFinding(
                level=InvoiceMatchLevel.STUDENT,
                family_id="fam-a",
                scheduled_on=OCT1,
                student_ids=("s1",),
                expected=1,
                found=1,
                status=InvoiceStatus.SENT_LATE,
                sent_on=date(2026, 10, 4),
            ),
            InvoiceFinding(
                level=InvoiceMatchLevel.STUDENT,
                family_id="fam-b",
                scheduled_on=date(2026, 12, 1),
                student_ids=("s3",),
                expected=1,
                found=0,
                status=InvoiceStatus.DUE,
            ),
        ],
        [],
        [
            InvoiceEmailCheck(
                email_message_id="m1",
                family_id="fam-a",
                sent_on=date(2026, 11, 3),
                billing_months=(OCT,),
                expected=2,
                found=1,
                missing=(("s2", OCT),),
            ),
            InvoiceEmailCheck(
                email_message_id="m2",
                family_id="fam-b",
                sent_on=OCT1,
                billing_months=(date(2026, 9, 1),),
                expected=1,
                found=1,
            ),
        ],
    )
    repo.add_review_items(
        [
            ReviewItem(
                review_id="r1",
                source=SourceRef(source=Source.GMAIL, source_id="invoice_email:m9:unmatched"),
                match=_match(None, "recipient_not_on_file", "someone@example.test"),
            ),
            ReviewItem(
                review_id="r2",
                source=SourceRef(source=Source.GMAIL, source_id="student_invoice:m8:file.pdf"),
                match=_match("s3", "student_in_other_family", "Invoice to Jordan_October.pdf"),
            ),
            ReviewItem(
                review_id="r3",
                source=SourceRef(source=Source.GMAIL, source_id="invoice_months:m7:fam-a"),
                match=_match("fam-a", "months_from_send_date"),
            ),
        ]
    )
    repo.log_reminder(
        Reminder(
            dedupe_key="invoice_not_sent:fam-a:2026-11-01",
            kind=ReminderKind.INVOICE_NOT_SENT,
            subject_id="fam-a",
            due_on=NOV1,
            outcome=ReminderOutcome.DRY_RUN,
            attempted_at=datetime(2026, 11, 12, 9, tzinfo=UTC),
        )
    )
    repo.set_last_sync_at(datetime(2026, 11, 12, 8, tzinfo=UTC))
    return repo


def test_load_from_repository(store: InMemoryRepository) -> None:
    data = load_dashboard_data(store)
    assert not data.is_placeholder
    rows = [(r.students_due, r.invoice_month, r.status) for r in data.invoices]
    assert rows == [
        ("Alex Example, Jamie Example", "October 2026", InvoiceStatus.OVERDUE),
        ("Jordan Sample", "November 2026", InvoiceStatus.DUE),
    ]  # only Overdue and Due; due 1 Nov = the October invoice
    s = data.summary
    assert (s.invoices_overdue, s.invoices_past_due) == (1, 3)
    assert s.review_pending == 3
    assert s.last_sync_at == datetime(2026, 11, 12, 8, tzinfo=UTC)


def test_review_items_get_plain_labels_and_names(store: InMemoryRepository) -> None:
    review = {r.review_id: (r.kind, r.proposed) for r in load_dashboard_data(store).review}
    assert review == {
        "r1": ("Recipient not on file", None),
        "r2": ("Student from another family", "Jordan Sample"),
        "r3": ("Months guessed from send date", "Pat Example"),
    }


def test_only_short_emails_are_listed(store: InMemoryRepository) -> None:
    (row,) = load_dashboard_data(store).short_emails
    assert (row.family, row.months, row.invoices, row.missing) == (
        "Pat Example",
        "October",
        "1/2",
        "Jamie Example (October)",
    )


def test_decided_review_items_leave_the_queue(store: InMemoryRepository) -> None:
    store.decide("r1", ReviewDecision.REJECTED)
    assert {r.review_id for r in load_dashboard_data(store).review} == {"r2", "r3"}


def test_invoice_month_follows_the_billing_month_setting(store: InMemoryRepository) -> None:
    """With billing_month "same", the invoice due 1 Nov is the November invoice."""
    rows = load_dashboard_data(store, billing_month=BillingMonth.SAME).invoices
    assert rows[0].invoice_month == "November 2026"


def test_invoice_rows_have_no_family_or_count_column(store: InMemoryRepository) -> None:
    row = load_dashboard_data(store).invoices[0]
    assert set(asdict(row)) == {"students_due", "invoice_month", "last_sent_on", "status"}


def test_table_sorts_by_status_then_student_then_month(store: InMemoryRepository) -> None:
    """Overdue before Due; within a status by student A-Z, then oldest month first."""
    extra = [
        InvoiceFinding(
            level=InvoiceMatchLevel.STUDENT,
            family_id="fam-b",
            scheduled_on=day,
            student_ids=("s3",),
            expected=1,
            found=0,
            status=InvoiceStatus.OVERDUE,
        )
        for day in (date(2026, 9, 1), date(2026, 10, 1))
    ] + [
        InvoiceFinding(
            level=InvoiceMatchLevel.STUDENT,
            family_id="fam-a",
            scheduled_on=date(2026, 9, 1),
            student_ids=("s1",),
            expected=1,
            found=0,
            status=InvoiceStatus.OVERDUE,
        )
    ]
    store.replace_findings([*store.list_invoice_findings(), *extra], [])
    rows = [
        (r.status, r.students_due, r.invoice_month) for r in load_dashboard_data(store).invoices
    ]
    assert rows == [
        (InvoiceStatus.OVERDUE, "Alex Example", "August 2026"),
        (InvoiceStatus.OVERDUE, "Alex Example, Jamie Example", "October 2026"),
        (InvoiceStatus.OVERDUE, "Jordan Sample", "August 2026"),
        (InvoiceStatus.OVERDUE, "Jordan Sample", "September 2026"),
        (InvoiceStatus.DUE, "Jordan Sample", "November 2026"),
    ]


def test_identical_review_items_are_one_row_with_a_count(store: InMemoryRepository) -> None:
    key = "email:recipient_not_on_file:someone@example.test"
    store.review_items = {
        rid: item.model_copy(update={"issue_key": key}) if rid == "r1" else item
        for rid, item in store.review_items.items()
    }
    store.add_review_items(
        [
            ReviewItem(
                review_id="r0",
                source=SourceRef(source=Source.GMAIL, source_id="invoice_email:m0:unmatched"),
                match=_match(None, "recipient_not_on_file", "someone@example.test"),
                issue_key=key,
            )
        ]
    )
    rows = {r.review_id: (r.kind, r.count) for r in load_dashboard_data(store).review}
    assert rows == {
        "r0": ("Recipient not on file", 2),  # r0 and r1: one row
        "r2": ("Student from another family", 1),
        "r3": ("Months guessed from send date", 1),
    }
    assert load_dashboard_data(store).summary.review_pending == 3


def test_review_rows_carry_the_email_behind_them(store: InMemoryRepository) -> None:
    store.upsert_sent_emails(
        [
            RawEmail(
                message_id="m9",
                sent_at=datetime(2026, 11, 2, 17, tzinfo=UTC),
                to=("someone@example.test",),
                subject="Invoice for October",
                attachment_names=("Invoice to Jordan_October 2026.pdf",),
            )
        ]
    )
    rows = {r.review_id: r for r in load_dashboard_data(store).review}
    (email,) = rows["r1"].emails  # r1 is about message m9
    assert (email.to, email.subject, email.attachments) == (
        "someone@example.test",
        "Invoice for October",
        ("Invoice to Jordan_October 2026.pdf",),
    )
    assert rows["r2"].emails == ()  # m8's headers aren't stored


def test_resolved_short_emails_are_left_out(store: InMemoryRepository) -> None:
    (row,) = load_dashboard_data(store).short_emails
    assert row.email_message_id == "m1"
    store.resolve_email_check("m1")
    assert load_dashboard_data(store).short_emails == ()


def test_invoices_table_shows_the_last_send(store: InMemoryRepository) -> None:
    finding = InvoiceFinding(
        level=InvoiceMatchLevel.FAMILY,
        family_id="fam-a",
        scheduled_on=NOV1,
        student_ids=("s1", "s2"),
        expected=2,
        found=1,
        status=InvoiceStatus.OVERDUE,
        sent_on=date(2026, 11, 3),
        last_sent_on=date(2026, 11, 9),
    )
    store.replace_findings([finding], [])
    (row,) = load_dashboard_data(store).invoices
    assert row.last_sent_on == date(2026, 11, 9)  # the follow-up, not the first email
