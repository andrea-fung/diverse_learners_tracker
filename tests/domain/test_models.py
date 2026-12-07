from __future__ import annotations

from datetime import date
from typing import Any

import pytest
from pydantic import ValidationError

from invoice_tracking.domain.enums import (
    Confidence,
    InvoiceMatchLevel,
    InvoiceStatus,
    ReminderKind,
    Source,
)
from invoice_tracking.domain.models import (
    Invoice,
    InvoiceEmailCheck,
    InvoiceFinding,
    InvoiceSentEvent,
    ParsedMatch,
    RawCalendarEvent,
    RawEmail,
    ReminderRequest,
    SourceRef,
    Student,
    StudentInvoiceSent,
)
from tests.fakes.fixtures import load_models


def test_all_fixtures_validate() -> None:
    assert len(load_models("tutorbird/students.json", Student)) == 4
    assert len(load_models("tutorbird/invoices.json", Invoice)) == 3
    assert len(load_models("emails/sent_messages.json", RawEmail)) == 9
    assert len(load_models("calendar/events.json", RawCalendarEvent)) == 6


def test_models_are_immutable() -> None:
    student = load_models("tutorbird/students.json", Student)[0]
    with pytest.raises(ValidationError):
        student.display_name = "changed"  # type: ignore[misc]


@pytest.mark.parametrize("currency", ["usd", "US", "USDX"])
def test_currency_must_be_iso_code(currency: str) -> None:
    with pytest.raises(ValidationError):
        Invoice(
            invoice_id="i",
            family_id="f",
            issued_on=date(2026, 1, 1),
            amount_cents=1,
            currency=currency,
            source=SourceRef(source=Source.TUTORBIRD_ZAPIER_TABLES, source_id="i"),
        )


@pytest.mark.parametrize(
    ("confidence", "target", "needs_review"),
    [
        (Confidence.HIGH, "staff-001", False),
        (Confidence.MEDIUM, "staff-001", True),
        (Confidence.LOW, "staff-001", True),
        (Confidence.HIGH, None, True),
    ],
)
def test_parsed_match_needs_review(
    confidence: Confidence, target: str | None, needs_review: bool
) -> None:
    match = ParsedMatch(
        target_id=target, score=0.9, confidence=confidence, source_text="paid X", rule_id="r"
    )
    assert match.needs_review is needs_review


def test_reminder_dedupe_key_is_stable() -> None:
    a = ReminderRequest(
        kind=ReminderKind.INVOICE_NOT_SENT, subject_id="TB-S-1", due_on=date(2026, 11, 15)
    )
    b = ReminderRequest(
        kind=ReminderKind.INVOICE_NOT_SENT, subject_id="TB-S-1", due_on=date(2026, 11, 15)
    )
    assert a.dedupe_key == b.dedupe_key == "invoice_not_sent:TB-S-1:2026-11-15"


def _student(**kwargs: Any) -> Student:
    fields: dict[str, Any] = {
        "student_id": "s",
        "display_name": "Alex Example",
        "source": SourceRef(source=Source.TUTORBIRD_ZAPIER_TABLES, source_id="s"),
    }
    return Student(**(fields | kwargs))


@pytest.mark.parametrize(
    ("student", "day", "expected"),
    [
        (_student(started_on=date(2026, 9, 1)), date(2026, 8, 31), False),  # not started
        (_student(started_on=date(2026, 9, 1)), date(2026, 9, 1), True),
        (_student(inactive_on=date(2026, 11, 1), active=False), date(2026, 10, 31), True),
        (_student(inactive_on=date(2026, 11, 1), active=False), date(2026, 11, 1), False),
        # The usual case: no dates, so Status alone decides, for any day.
        (_student(active=False), date(2026, 10, 1), False),
        (_student(active=False), date(2020, 1, 1), False),
        (_student(), date(2026, 10, 1), True),
        (_student(), date(2020, 1, 1), True),
    ],
)
def test_student_was_active_on(student: Student, day: date, expected: bool) -> None:
    assert student.was_active_on(day) is expected


def test_invoice_student_is_optional_family_is_required() -> None:
    source = SourceRef(source=Source.TUTORBIRD_ZAPIER_TABLES, source_id="i")
    invoice = Invoice(
        invoice_id="i",
        family_id="fam",
        issued_on=date(2026, 1, 1),
        amount_cents=1,
        currency="CAD",
        source=source,
    )
    assert invoice.student_id is None
    with pytest.raises(ValidationError):
        Invoice.model_validate(invoice.model_dump() | {"family_id": ""})


@pytest.mark.parametrize(("expected", "found", "shortfall"), [(2, 1, 1), (2, 2, 0), (1, 3, 0)])
def test_invoice_finding_shortfall(expected: int, found: int, shortfall: int) -> None:
    finding = InvoiceFinding(
        level=InvoiceMatchLevel.FAMILY,
        family_id="fam",
        scheduled_on=date(2026, 11, 1),
        student_ids=("a", "b"),
        expected=expected,
        found=found,
        status=InvoiceStatus.OVERDUE,
    )
    assert finding.shortfall == shortfall


def _student_finding(**overrides: Any) -> InvoiceFinding:
    fields: dict[str, Any] = {
        "level": InvoiceMatchLevel.STUDENT,
        "family_id": "fam",
        "scheduled_on": date(2026, 11, 1),
        "student_ids": ("a",),
        "expected": 1,
        "found": 0,
        "status": InvoiceStatus.OVERDUE,
    }
    return InvoiceFinding.model_validate(fields | overrides)


def test_finding_subject_is_the_student_or_the_family() -> None:
    assert _student_finding().subject_id == "a"
    family = _student_finding(level=InvoiceMatchLevel.FAMILY, student_ids=("a", "b"), expected=2)
    assert family.subject_id == "fam"


def test_student_level_finding_names_exactly_one_student() -> None:
    with pytest.raises(ValidationError, match="exactly one student"):
        _student_finding(student_ids=("a", "b"))


def test_student_invoice_billing_month_is_first_of_month() -> None:
    match = ParsedMatch(
        target_id="TB-S-0001",
        score=1.0,
        confidence=Confidence.HIGH,
        source_text="attachment",
        rule_id="invoice_to_student_month",
    )
    fields: dict[str, Any] = {
        "email_message_id": "m",
        "attachment_name": "Invoice to Alex_October 2026.pdf",
        "sent_on": date(2026, 11, 3),
        "billing_month": date(2026, 10, 1),
        "match": match,
    }
    assert StudentInvoiceSent.model_validate(fields).billing_month == date(2026, 10, 1)
    with pytest.raises(ValidationError, match="first day"):
        StudentInvoiceSent.model_validate(fields | {"billing_month": date(2026, 10, 15)})


def _summary(**overrides: Any) -> InvoiceSentEvent:
    match = ParsedMatch(
        target_id="fam",
        score=1.0,
        confidence=Confidence.HIGH,
        source_text="recipient",
        rule_id="recipient_email",
    )
    fields: dict[str, Any] = {
        "email_message_id": "m",
        "sent_on": date(2026, 11, 10),
        "invoice_attachments": 4,
        "unnamed_invoice_count": 0,
        "billing_months": (date(2026, 9, 1), date(2026, 10, 1)),
        "match": match,
    }
    return InvoiceSentEvent.model_validate(fields | overrides)


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"unnamed_invoice_count": 5}, "cannot exceed"),
        ({"billing_months": (date(2026, 9, 15),)}, "first days"),
        ({"billing_months": (date(2026, 10, 1), date(2026, 9, 1))}, "ascending"),
        (
            {"unnamed_invoice_count": 1, "unnamed_by_month": ((date(2026, 10, 1), 2),)},
            "cannot exceed unnamed",
        ),
        (
            {"unnamed_invoice_count": 1, "unnamed_by_month": ((date(2026, 11, 1), 1),)},
            "in billing_months",
        ),
    ],
)
def test_invoice_email_summary_is_consistent(overrides: dict[str, Any], message: str) -> None:
    assert _summary().invoice_attachments == 4
    with pytest.raises(ValidationError, match=message):
        _summary(**overrides)


@pytest.mark.parametrize(
    ("expected", "found", "missing", "complete", "shortfall"),
    [
        (4, 4, (), True, 0),
        (4, 3, (("j", date(2026, 10, 1)),), False, 1),
        (4, 4, (("j", date(2026, 10, 1)),), False, 1),  # a duplicate hid the gap
        (4, 2, (), False, 2),
    ],
)
def test_invoice_email_check(
    expected: int,
    found: int,
    missing: tuple[tuple[str, date], ...],
    complete: bool,
    shortfall: int,
) -> None:
    check = InvoiceEmailCheck(
        email_message_id="m",
        family_id="fam",
        sent_on=date(2026, 11, 10),
        billing_months=(date(2026, 9, 1), date(2026, 10, 1)),
        expected=expected,
        found=found,
        missing=missing,
    )
    assert (check.complete, check.shortfall) == (complete, shortfall)


def test_unnamed_without_month_is_the_rest() -> None:
    event = _summary(unnamed_invoice_count=3, unnamed_by_month=((date(2026, 10, 1), 2),))
    assert event.unnamed_without_month == 1
