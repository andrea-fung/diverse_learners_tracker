from __future__ import annotations

from dataclasses import asdict
from datetime import UTC, date, datetime

import pytest

from invoice_tracking.dashboard.view_model import (
    MATRIX_CELLS,
    STATUS_LABELS,
    MatrixCell,
    invoice_matrix,
    load_dashboard_data,
    placeholder_data,
    student_labels,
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
    StaffBalance,
    StaffWeek,
    Student,
)
from tests.fakes import InMemoryRepository


def test_placeholder_summary_counts() -> None:
    data = placeholder_data(date(2026, 11, 12))
    s = data.summary
    assert data.is_placeholder
    assert (s.invoices_past_due, s.invoices_overdue) == (3, 1)
    assert (s.staff_owed_cents, s.staff_owed_to) == (3000, 1)
    assert s.review_pending == 2


def test_every_status_has_a_label() -> None:
    assert set(InvoiceStatus) <= set(STATUS_LABELS)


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


# --------------------------------------------------------------------------- matrix


def test_matrix_has_a_row_per_student_and_a_column_per_month(store: InMemoryRepository) -> None:
    m = load_dashboard_data(store).invoice_matrix
    assert m.months == (date(2026, 9, 1), date(2026, 10, 1), date(2026, 11, 1))
    inv, todo = MatrixCell.INVOICED, MatrixCell.TODO
    assert m.rows == (
        ("Alex Example", (inv, todo, None)),  # the family finding counts for each sibling
        ("Jamie Example", (None, todo, None)),
        ("Jordan Sample", (inv, None, todo)),  # sent late is INVOICED too; blank: none due
    )


def test_matrix_cell_is_todo_if_any_due_date_in_the_month_is_not_sent() -> None:
    m = invoice_matrix(
        [
            ("s1", OCT1, InvoiceStatus.SENT_ON_TIME),
            ("s1", OCT1, InvoiceStatus.OVERDUE),
            ("s1", NOV1, InvoiceStatus.SENT_LATE),
            ("s2", NOV1, InvoiceStatus.DUE),
        ],
        {"s1": "Zed", "s2": "Amy"},
    )
    assert m.months == (OCT1, NOV1)
    assert m.rows == (
        ("Amy", (None, MatrixCell.TODO)),  # sorted by name
        ("Zed", (MatrixCell.TODO, MatrixCell.INVOICED)),
    )


def test_every_status_maps_to_a_matrix_cell() -> None:
    assert set(MATRIX_CELLS) == set(InvoiceStatus)


def test_students_sharing_a_name_get_their_family() -> None:
    labels = student_labels(
        ["a", "b", "c"], {"a": "Sam", "b": "Sam", "c": "Lee"}, lambda sid: f"family {sid}"
    )
    assert labels == {"a": "Sam (family a)", "b": "Sam (family b)", "c": "Lee"}


def test_placeholder_has_a_matrix() -> None:
    m = placeholder_data(date(2026, 12, 1)).invoice_matrix
    assert [name for name, _ in m.rows] == ["Alex", "Jamie", "Jordan"]


def test_matrix_keeps_only_the_latest_months() -> None:
    months = [date(2026, m, 1) for m in range(1, 9)]  # Jan..Aug
    entries = [("s1", m, InvoiceStatus.SENT_ON_TIME) for m in months]
    entries.append(("s2", date(2026, 1, 1), InvoiceStatus.OVERDUE))  # only in a dropped month
    m = invoice_matrix(entries, {"s1": "Ann", "s2": "Bo"}, max_months=6)
    assert m.months == tuple(months[2:])  # Mar..Aug: the oldest two dropped
    assert [name for name, _ in m.rows] == ["Ann"]  # Bo has nothing left to show


def test_matrix_fills_up_before_dropping() -> None:
    entries = [("s1", date(2026, m, 1), InvoiceStatus.DUE) for m in (9, 10, 11)]
    assert len(invoice_matrix(entries, {}, max_months=6).months) == 3


def test_dashboard_limits_the_matrix(store: InMemoryRepository) -> None:
    m = load_dashboard_data(store, matrix_months=2).invoice_matrix
    assert m.months == (date(2026, 10, 1), date(2026, 11, 1))


def test_dashboard_hides_months_before_first_month(store: InMemoryRepository) -> None:
    assert date(2026, 10, 1) in load_dashboard_data(store).invoice_matrix.months
    data = load_dashboard_data(store, first_month=date(2026, 11, 15))  # day ignored
    assert data.invoice_matrix.months == (date(2026, 11, 1),)
    assert all(row.invoice_month == "November 2026" for row in data.invoices)


def test_sent_month_turns_paid_when_the_family_paid(store: InMemoryRepository) -> None:
    from invoice_tracking.domain.enums import FamilyPaymentStatus
    from invoice_tracking.domain.models import FamilyPaymentFinding

    household = next(
        f.family_id
        for f in store.list_invoice_findings()
        if f.scheduled_on.month == 10
        and len(f.student_ids) == 1
        and f.status in (InvoiceStatus.SENT_ON_TIME, InvoiceStatus.SENT_LATE)
    )
    store.family_findings = [
        FamilyPaymentFinding(
            family_id=household,
            billing_month=date(2026, 9, 1),
            invoices=1,
            invoiced_cents=100,
            paid_cents=100,
            status=FamilyPaymentStatus.PAID,
        ),
        FamilyPaymentFinding(  # a not-sent month stays TODO even if "paid"
            family_id=household,
            billing_month=date(2026, 10, 1),
            invoices=1,
            invoiced_cents=100,
            paid_cents=100,
            status=FamilyPaymentStatus.PAID,
        ),
    ]
    rows = dict(load_dashboard_data(store).invoice_matrix.rows)
    paid_rows = [name for name, cells in rows.items() if MatrixCell.PAID in cells]
    assert paid_rows  # the family's sent September cell(s) are green
    for name in paid_rows:
        assert rows[name][1] is not MatrixCell.PAID  # October wasn't sent: not PAID


# ---- Staff payments: a running balance per staff member


def _balance(**kwargs: object) -> StaffBalance:
    return StaffBalance.model_validate({"staff_id": "st-1", "minutes": 180, **kwargs})


def test_staff_matrix_has_staff_down_and_weeks_across() -> None:
    repo = InMemoryRepository()
    repo.upsert_staff(
        [
            Staff(staff_id="st-1", name="Morgan Teacher"),
            Staff(staff_id="st-2", name="Casey Tutor"),
            Staff(staff_id="st-3", name="Sam Instructor"),
        ]
    )
    nov2, nov9, nov16 = date(2026, 11, 2), date(2026, 11, 9), date(2026, 11, 16)
    morgan = _balance(
        weeks=(
            StaffWeek(week_start=nov2, minutes=60, owed_cents=3000),
            StaffWeek(week_start=nov16, minutes=60, owed_cents=3000, unpaid_cents=1500),
        )
    )
    casey = _balance(
        staff_id="st-2", weeks=(StaffWeek(week_start=nov9, minutes=60, owed_cents=3000),)
    )
    sam = _balance(staff_id="st-3", weeks=(StaffWeek(week_start=nov9, minutes=90),))
    repo.replace_findings([], [morgan, casey, sam])
    data = load_dashboard_data(repo, today=date(2026, 11, 25))  # a Wednesday
    m = data.staff
    assert m.weeks == (nov2, nov9, nov16, date(2026, 11, 23))  # to the current week
    rows = dict(m.rows)
    assert list(rows) == ["Casey Tutor", "Morgan Teacher", "Sam Instructor"]  # by name
    first, blank, partly, now = rows["Morgan Teacher"]
    assert first is not None
    assert partly is not None
    assert (first.text, first.paid) == ("$30.00", True)
    assert blank is None  # no lessons that week
    assert now is None
    assert (partly.paid, partly.detail) == (False, "1.00 h, $15.00 still unpaid")
    sam_week = rows["Sam Instructor"][1]
    assert sam_week is not None
    assert sam_week.detail == "1.50 h, wage not set"
    assert (data.summary.staff_owed_cents, data.summary.staff_owed_to) == (1500, 1)


def test_staff_matrix_is_empty_without_lessons() -> None:
    repo = InMemoryRepository()
    repo.replace_findings([], [_balance(paid_cents=5000)])  # paid ahead, nothing taught
    assert load_dashboard_data(repo).staff.rows == ()


def test_staff_matrix_keeps_only_the_latest_weeks() -> None:
    """With 12 weeks, the oldest drop off; a staff member left with none has no row."""
    repo = InMemoryRepository()
    repo.upsert_staff([Staff(staff_id="st-1", name="Morgan"), Staff(staff_id="st-2", name="Casey")])
    first = date(2026, 9, 7)  # a Monday, 14 weeks before the current one
    today = date(2026, 12, 16)  # in the week of Mon 14 Dec
    old = _balance(staff_id="st-2", weeks=(StaffWeek(week_start=first, minutes=60),))
    recent = _balance(
        weeks=(
            StaffWeek(week_start=first, minutes=60),
            StaffWeek(week_start=date(2026, 12, 14), minutes=60),
        )
    )
    repo.replace_findings([], [old, recent])
    m = load_dashboard_data(repo, staff_weeks=12, today=today).staff
    assert len(m.weeks) == 12
    assert (m.weeks[0], m.weeks[-1]) == (date(2026, 9, 28), date(2026, 12, 14))
    assert [name for name, _ in m.rows] == ["Morgan"]  # Casey taught only in a dropped week
    assert len(load_dashboard_data(repo, today=today).staff.weeks) == 15  # no limit


# ---- Cash/cheque families (docs/PAYMENTS.md section 8)


def test_cash_payment_card_and_marked_paid(store: InMemoryRepository) -> None:
    from invoice_tracking.domain.models import CashPayment
    from invoice_tracking.ports.repository import CASH_PAYMENT, review_ref_cash_payment
    from invoice_tracking.services.review import mark_cash_paid

    sep = date(2026, 9, 1)
    ref = review_ref_cash_payment("fam-b", sep)
    review_id = f"{ref.source.value}:{ref.source_id}"
    store.add_review_items(
        [
            ReviewItem(
                review_id=review_id,
                source=ref,
                match=_match("fam-b", CASH_PAYMENT, "Jordan Sample"),
            )
        ]
    )
    data = load_dashboard_data(store, cash_families=("fam-b",))
    (card,) = [r for r in data.review if r.review_id == review_id]
    assert card.kind == "Cash/cheque payment"
    assert card.proposed == "Sam Sample"
    assert card.proposed_id == "fam-b"
    assert card.invoice_month == sep
    assert card.invoice_sent_on == OCT1  # the September invoice (due 1 Oct) was sent then
    assert card.emails == ()
    rows = dict(data.invoice_matrix.rows)
    assert rows["Jordan Sample (cash/cheque)"][0] is MatrixCell.INVOICED

    mark_cash_paid(
        store,
        review_id=review_id,
        household_id="fam-b",
        billing_month=sep,
        marked_on=date(2026, 10, 9),
    )
    data = load_dashboard_data(store, cash_families=("fam-b",))
    assert review_id not in {r.review_id for r in data.review}
    assert dict(data.invoice_matrix.rows)["Jordan Sample (cash/cheque)"][0] is MatrixCell.PAID
    assert store.list_cash_payments() == [
        CashPayment(
            household_id="fam-b",
            billing_month=sep,
            marked_on=date(2026, 10, 9),
        )
    ]


def test_cash_card_of_a_family_off_the_list_is_a_former_family_card(
    store: InMemoryRepository,
) -> None:
    from invoice_tracking.dashboard.view_model import FORMER_CASH_PAYMENT_KIND
    from invoice_tracking.ports.repository import CASH_PAYMENT, review_ref_cash_payment

    sep = date(2026, 9, 1)
    ref = review_ref_cash_payment("fam-b", sep)
    review_id = f"{ref.source.value}:{ref.source_id}"
    store.add_review_items(
        [ReviewItem(review_id=review_id, source=ref, match=_match("fam-b", CASH_PAYMENT, "x"))]
    )
    data = load_dashboard_data(store, cash_families=())
    (card,) = [r for r in data.review if r.review_id == review_id]
    assert card.kind == FORMER_CASH_PAYMENT_KIND
    assert (card.proposed, card.invoice_month) == ("Sam Sample", sep)
    assert "Jordan Sample" in dict(data.invoice_matrix.rows)  # no "(cash/cheque)" mark


# ---- Months taken from the email (rule 3b) and mistyped family emails


def _months_from_email_item(store: InMemoryRepository) -> str:
    """An email to Pat Example's family (s1, s2) on 3 Nov with one invoice naming no
    month, counted for October from its subject; its question is pending."""
    from invoice_tracking.domain.models import InvoiceSentEvent
    from invoice_tracking.ports.repository import MONTHS_FROM_EMAIL, review_ref_invoice_months

    event = InvoiceSentEvent(
        email_message_id="m5",
        sent_on=date(2026, 11, 3),
        invoice_attachments=1,
        unnamed_invoice_count=1,
        billing_months=(OCT,),
        match=ParsedMatch(
            target_id="fam-a",
            score=1.0,
            confidence=Confidence.HIGH,
            source_text="parent@example.test",
            rule_id="recipient_email",
        ),
    )
    store.upsert_invoice_sent_events([event])
    ref = review_ref_invoice_months(event)
    review_id = f"{ref.source.value}:{ref.source_id}"
    store.add_review_items(
        [ReviewItem(review_id=review_id, source=ref, match=_match("fam-a", MONTHS_FROM_EMAIL))]
    )
    return review_id


def test_months_taken_from_the_email_card(store: InMemoryRepository) -> None:
    review_id = _months_from_email_item(store)
    (row,) = [r for r in load_dashboard_data(store).review if r.review_id == review_id]
    assert row.kind == "Months taken from the email"
    assert row.email_message_id == "m5"
    assert row.deduced_months == (OCT,)
    assert row.guessed_month is None
    assert row.month_options == (
        date(2026, 8, 1),
        date(2026, 9, 1),
        date(2026, 10, 1),
        date(2026, 11, 1),
    )


def test_cells_counted_from_unconfirmed_months_are_flagged(store: InMemoryRepository) -> None:
    review_id = _months_from_email_item(store)
    matrix = load_dashboard_data(store).invoice_matrix
    # October (due 1 Nov) for both of the family's students; September isn't affected.
    assert matrix.unconfirmed == {("Alex Example", OCT), ("Jamie Example", OCT)}
    store.decide(review_id, ReviewDecision.ACCEPTED)
    assert load_dashboard_data(store).invoice_matrix.unconfirmed == frozenset()


def test_guessed_month_cells_are_flagged_too(store: InMemoryRepository) -> None:
    """Rule 3c: the month guessed from the send date (3 Nov: the invoice due 1 Nov,
    so October)."""
    from invoice_tracking.domain.models import InvoiceSentEvent
    from invoice_tracking.ports.repository import MONTHS_FROM_SEND_DATE, review_ref_invoice_months

    event = InvoiceSentEvent(
        email_message_id="m6",
        sent_on=date(2026, 11, 3),
        invoice_attachments=1,
        unnamed_invoice_count=1,
        match=_match("fam-a", "recipient_email").model_copy(update={"confidence": Confidence.HIGH}),
    )
    store.upsert_invoice_sent_events([event])
    ref = review_ref_invoice_months(event)
    store.add_review_items(
        [
            ReviewItem(
                review_id=f"{ref.source.value}:{ref.source_id}",
                source=ref,
                match=_match("fam-a", MONTHS_FROM_SEND_DATE),
            )
        ]
    )
    assert load_dashboard_data(store).invoice_matrix.unconfirmed == {
        ("Alex Example", OCT),
        ("Jamie Example", OCT),
    }


def test_email_typo_card_lists_both_addresses_with_their_families(
    store: InMemoryRepository,
) -> None:
    from invoice_tracking.ports.repository import EMAIL_TYPO, review_ref_email_typo

    a, b = "pat.example@mail.test", "pat.exmaple@mail.test"
    store.upsert_students(
        [
            _student("s1", "Alex Example", "Pat Example").model_copy(update={"family_email": a}),
            _student("s3", "Jordan Sample", "Sam Sample", "fam-b").model_copy(
                update={"family_email": b}
            ),
        ]
    )
    ref = review_ref_email_typo(a, b)
    review_id = f"{ref.source.value}:{ref.source_id}"
    store.add_review_items(
        [ReviewItem(review_id=review_id, source=ref, match=_match(None, EMAIL_TYPO, f"{a}, {b}"))]
    )
    (row,) = [r for r in load_dashboard_data(store).review if r.review_id == review_id]
    assert row.kind == "Family email may be mistyped"
    assert row.proposed is None
    assert row.emails == ()
    assert [(x.address, x.parent) for x in row.addresses] == [
        (a, "Pat Example"),
        (b, "Sam Sample"),
    ]


def test_family_choices_for_the_add_family_box() -> None:
    """Each family once, labelled "Parent (Students)", by household ID; listed and
    inactive families left out (docs/OPERATIONS_TAB.md section 4.2)."""
    from invoice_tracking.dashboard.view_model import family_choices, family_labels

    students = [
        _student("s1", "Alex Example", "Pat Example"),
        _student("s2", "Jamie Example", None),
        _student("s3", "Jordan Sample", "Sam Sample", "fam-b"),
        _student("s4", "Lou Gone", "Kim Gone", "fam-c").model_copy(update={"active": False}),
    ]
    assert family_labels(students) == {
        "fam-a": "Pat Example (Alex Example, Jamie Example)",
        "fam-b": "Sam Sample (Jordan Sample)",
        "fam-c": "Kim Gone (Lou Gone)",
    }
    choices = family_choices(students)
    assert [(c.household_id, c.label) for c in choices] == [
        ("fam-a", "Pat Example (Alex Example, Jamie Example)"),
        ("fam-b", "Sam Sample (Jordan Sample)"),
    ]
    assert [c.household_id for c in family_choices(students, exclude={"fam-a"})] == ["fam-b"]
    # typing part of a parent's or a student's name finds the family (contains search)
    assert [c.household_id for c in choices if "jordan" in c.label.casefold()] == ["fam-b"]


def test_invoice_matrix_counts_its_todo_cells() -> None:
    from invoice_tracking.dashboard.view_model import InvoiceMatrix

    matrix = InvoiceMatrix(
        months=(date(2026, 10, 1), date(2026, 11, 1)),
        rows=(
            ("Alex", (MatrixCell.TODO, MatrixCell.PAID)),
            ("Jordan", (None, MatrixCell.TODO)),
            ("Kim", (MatrixCell.INVOICED, None)),
        ),
    )
    assert matrix.todo == 2
