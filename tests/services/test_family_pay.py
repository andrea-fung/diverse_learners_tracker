"""Family payments -> paid invoice months (docs/PAYMENTS.md section 6.3). Fictional data."""

from __future__ import annotations

from datetime import UTC, date, datetime

import pytest

from invoice_tracking.domain.enums import BillingMonth, Confidence, Source
from invoice_tracking.domain.enums import FamilyPaymentStatus as P
from invoice_tracking.domain.models import (
    FamilyPayment,
    FamilyPaymentFinding,
    Invoice,
    ParsedMatch,
    SourceRef,
    Student,
    StudentInvoiceSent,
)
from invoice_tracking.services.reconciliation import (
    ReconciliationService,
    family_pay_findings,
    invoice_billing_month,
)
from invoice_tracking.settings import Settings, load_config
from tests.fakes import FakeClock, InMemoryRepository

OCT, NOV, DEC = date(2026, 10, 1), date(2026, 11, 1), date(2026, 12, 1)


def _invoice(
    invoice_id: str,
    month: date | None,
    cents: int,
    *,
    family: str = "fam-a",
    issued: date | None = None,
    due: date | None = None,
    void: bool = False,
) -> Invoice:
    if issued is None:
        start = month or OCT
        issued = date(start.year + start.month // 12, start.month % 12 + 1, 1)
    return Invoice(
        invoice_id=invoice_id,
        family_id=family,
        issued_on=issued,
        due_on=due,
        period_start=month,
        amount_cents=cents,
        currency="CAD",
        void=void,
        source=SourceRef(source=Source.TUTORBIRD_ZAPIER_TABLES, source_id=invoice_id),
    )


def _paid(message_id: str, on: date, cents: int, family: str | None = "fam-a") -> FamilyPayment:
    return FamilyPayment(
        email_message_id=message_id,
        paid_on=on,
        amount_cents=cents,
        payer_name="Pat Example",
        match=ParsedMatch(
            target_id=family,
            score=1.0 if family else 0.0,
            confidence=Confidence.HIGH if family else Confidence.LOW,
            source_text="Interac e-Transfer",
            rule_id="payer_name" if family else "payer_not_on_file",
        ),
    )


def _run(
    invoices: list[Invoice],
    payments: list[FamilyPayment],
    tolerance: int = 100,
    first_emailed: dict[date, date] | None = None,
) -> dict[date, FamilyPaymentFinding]:
    findings = family_pay_findings(
        "fam-a",
        invoices,
        payments,
        billing_month=BillingMonth.PREVIOUS,
        tolerance_cents=tolerance,
        first_emailed=first_emailed,
    )
    return {f.billing_month: f for f in findings}


def test_billing_month_from_start_date_else_due_date_else_create_date() -> None:
    assert invoice_billing_month(_invoice("i", date(2026, 10, 1), 0), BillingMonth.PREVIOUS) == OCT
    due = _invoice("i", None, 0, issued=date(2026, 11, 2), due=date(2026, 11, 9))
    assert invoice_billing_month(due, BillingMonth.PREVIOUS) == OCT
    assert invoice_billing_month(due, BillingMonth.SAME) == NOV
    created = _invoice("i", None, 0, issued=date(2026, 12, 2))
    assert invoice_billing_month(created, BillingMonth.PREVIOUS) == NOV


def test_exact_payments_pay_oldest_month_first() -> None:
    found = _run(
        [_invoice("i1", OCT, 15000), _invoice("i2", NOV, 15000)],
        [_paid("p1", date(2026, 11, 5), 15000)],
    )
    assert found[OCT].status is P.PAID
    assert found[OCT].paid_dates == (date(2026, 11, 5),)
    assert found[NOV].status is P.UNPAID
    assert (found[NOV].paid_cents, found[NOV].credit_cents) == (0, 0)


def test_one_payment_can_pay_two_months_and_leave_credit() -> None:
    found = _run(
        [_invoice("i1", OCT, 10000), _invoice("i2", NOV, 12000)],
        [_paid("p1", date(2026, 12, 3), 25000)],
    )
    assert found[OCT].status is found[NOV].status is P.PAID
    assert found[NOV].credit_cents == 3000  # left over, on the newest month
    assert found[OCT].credit_cents == 0


def test_short_payment_is_partly_paid_and_a_second_completes_it() -> None:
    invoices = [_invoice("i1", OCT, 15000)]
    short = [_paid("p1", date(2026, 11, 5), 10000)]
    assert _run(invoices, short)[OCT].status is P.PARTLY_PAID
    both = [*short, _paid("p2", date(2026, 11, 20), 5000)]
    found = _run(invoices, both)[OCT]
    assert (found.status, found.paid_cents) == (P.PAID, 15000)
    assert found.paid_dates == (date(2026, 11, 5), date(2026, 11, 20))


def test_tolerance_and_siblings_in_the_same_month() -> None:
    invoices = [_invoice("i1", OCT, 10000), _invoice("i2", OCT, 8000)]  # two siblings
    found = _run(invoices, [_paid("p1", date(2026, 11, 5), 17950)])[OCT]
    assert (found.invoices, found.invoiced_cents) == (2, 18000)
    assert found.status is P.PAID  # 50 cents short, within $1.00
    assert (
        _run(invoices, [_paid("p1", date(2026, 11, 5), 17950)], tolerance=0)[OCT].status
        is P.PARTLY_PAID
    )


def test_payments_before_the_first_month_was_invoiced_are_ignored() -> None:
    invoices = [_invoice("i1", OCT, 15000, issued=date(2026, 11, 28))]  # created late
    old = [_paid("old", date(2026, 10, 20), 15000)]  # paid September's bill
    assert _run(invoices, old)[OCT].status is P.UNPAID
    # Paid on 3 Nov, after October's invoice went out (1 Nov) but before the Zapier
    # record's create date: it counts.
    assert _run(invoices, [_paid("p", date(2026, 11, 3), 15000)])[OCT].status is P.PAID


def test_payments_count_from_when_the_first_month_was_emailed() -> None:
    """A family that pays months late, two months at a time, on the day the invoices
    are emailed: a payment for older (untracked) months must not pay tracked ones."""
    invoices = [_invoice("i1", OCT, 48000), _invoice("i2", NOV, 54000)]
    payments = [
        _paid("aug-sep", date(2026, 11, 8), 72000),  # paid August and September
        _paid("oct", date(2026, 12, 7), 48000),
    ]
    by_due_date = _run(invoices, payments)  # no email known: counts from 1 Nov
    assert by_due_date[OCT].status is by_due_date[NOV].status is P.PAID
    found = _run(invoices, payments, first_emailed={OCT: date(2026, 12, 7)})
    assert found[OCT].status is P.PAID
    assert found[OCT].paid_dates == (date(2026, 12, 7),)
    assert found[NOV].status is P.UNPAID
    assert found[NOV].credit_cents == 0
    # Only the first tracked month's email matters; others are ignored.
    assert _run(invoices, payments, first_emailed={NOV: date(2026, 12, 7)}) == by_due_date


def test_no_invoices_no_findings() -> None:
    assert _run([], [_paid("p1", date(2026, 11, 5), 100)]) == {}


@pytest.fixture
def reconcile(settings: Settings):  # type: ignore[no-untyped-def]
    def run(repo: InMemoryRepository):  # type: ignore[no-untyped-def]
        config = load_config(settings)
        return ReconciliationService(
            repository=repo,
            rules=config.rules,
            schedules=config.invoice_schedules(),
            clock=FakeClock(datetime(2026, 12, 9, 12, 0, tzinfo=UTC)),
        ).run()

    return run


def _student(sid: str, family: str) -> Student:
    return Student(
        student_id=sid,
        display_name=f"Kid {sid}",
        family_id=family,
        source=SourceRef(source=Source.TUTORBIRD_ZAPIER_TABLES, source_id=sid),
    )


def test_reconcile_uses_households_and_accepted_payments(reconcile) -> None:  # type: ignore[no-untyped-def]
    repo = InMemoryRepository()
    repo.upsert_students([_student("s1", "fam-a"), _student("s2", "fam-z")])
    repo.upsert_invoices(
        [
            _invoice("i1", OCT, 15000),
            _invoice("i2", OCT, 9999, void=True),  # void: ignored
            _invoice("i3", OCT, 15000, family="fam-z"),
            _invoice("i4", OCT, 15000, family="fam-unknown"),  # no student: left out
        ]
    )
    repo.upsert_family_payments(
        [
            _paid("p1", date(2026, 11, 5), 15000),
            _paid("p2", date(2026, 11, 5), 15000, family=None),  # unanswered: doesn't count
        ]
    )
    report = reconcile(repo)
    found = {(f.family_id, f.billing_month): f for f in report.family_findings}
    assert set(found) == {("fam-a", OCT), ("fam-z", OCT)}
    assert found["fam-a", OCT].status is P.PAID
    assert found["fam-a", OCT].invoices == 1
    assert found["fam-z", OCT].status is P.UNPAID
    assert repo.list_family_payment_findings() == list(report.family_findings)


def _sent(message_id: str, sid: str, month: date, on: date) -> StudentInvoiceSent:
    return StudentInvoiceSent(
        email_message_id=message_id,
        attachment_name=f"Invoice to {sid}_{month:%B %Y}.pdf",
        sent_on=on,
        billing_month=month,
        match=ParsedMatch(
            target_id=sid,
            score=1.0,
            confidence=Confidence.HIGH,
            source_text=f"Invoice to {sid}",
            rule_id="attachment_student",
        ),
    )


def test_reconcile_counts_payments_from_the_first_invoice_email(reconcile) -> None:  # type: ignore[no-untyped-def]
    repo = InMemoryRepository()
    repo.upsert_students([_student("s1", "fam-a")])
    repo.upsert_invoices([_invoice("i1", OCT, 48000), _invoice("i2", NOV, 54000)])
    repo.upsert_student_invoices_sent(
        [
            _sent("e-late", "s1", OCT, date(2026, 12, 9)),  # a resend: the earliest wins
            _sent("e-oct", "s1", OCT, date(2026, 12, 7)),
        ]
    )
    repo.upsert_family_payments(
        [_paid("aug-sep", date(2026, 11, 8), 72000), _paid("oct", date(2026, 12, 7), 48000)]
    )
    found = {f.billing_month: f for f in reconcile(repo).family_findings}
    assert found[OCT].status is P.PAID
    assert found[NOV].status is P.UNPAID
