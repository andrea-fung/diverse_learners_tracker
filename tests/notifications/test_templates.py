"""The reminder email: one summary per run, families named by the parent. Fictional."""

from __future__ import annotations

from datetime import date

import pytest

from invoice_tracking.domain.enums import BillingMonth, ReminderKind, Source
from invoice_tracking.domain.models import ReminderRequest, SourceRef, Staff, Student
from invoice_tracking.notifications.templates import ReminderTemplates
from invoice_tracking.services.reminders import ReminderRenderer

NOV1 = date(2026, 11, 1)


def _student(sid: str, name: str, family: str, parent: str | None) -> Student:
    return Student(
        student_id=sid,
        display_name=name,
        family_id=family,
        family_name=parent,
        source=SourceRef(source=Source.TUTORBIRD_ZAPIER_TABLES, source_id=sid),
    )


STUDENTS = [
    _student("s1", "Alex Example", "fam-example", "Pat Example"),
    _student("s2", "Jamie Example", "fam-example", None),  # parent only on the sibling
    _student("s3", "Jordan Sample", "fam-sample", None),  # no parent name at all
]
TEMPLATES = ReminderTemplates.from_records(
    manager_email="manager@example.test",
    billing_month=BillingMonth.PREVIOUS,
    students=STUDENTS,
    staff=[Staff(staff_id="st-1", name="Morgan Teacher")],
)


def _invoice(
    subject: str, students: tuple[str, ...], missing: int = 1, **kw: object
) -> ReminderRequest:
    return ReminderRequest(
        kind=ReminderKind.INVOICE_NOT_SENT,
        subject_id=subject,
        due_on=NOV1,
        student_ids=students,
        missing=missing,
        **kw,  # type: ignore[arg-type]
    )


def test_templates_are_a_reminder_renderer() -> None:
    renderer: ReminderRenderer = TEMPLATES
    assert callable(renderer)


def test_invoice_reminder_names_family_siblings_and_shortfall() -> None:
    email = TEMPLATES([_invoice("fam-example", ("s1", "s2"))])
    assert email.to == "manager@example.test"
    assert email.subject == "Invoice tracker: 1 invoice overdue"
    assert (
        "- Pat Example (Alex Example, Jamie Example): 1 of 2 October invoices, due 1 Nov, not sent"
    ) in email.body_text


def test_invoice_reminder_for_one_student_names_the_student_and_family() -> None:
    email = TEMPLATES([_invoice("s1", ("s1",))])
    assert "- Pat Example (Alex Example): October invoice, due 1 Nov, not sent" in email.body_text


def test_a_sibling_without_a_parent_field_uses_the_households_parent() -> None:
    email = TEMPLATES([_invoice("s2", ("s2",))])
    assert "- Pat Example (Jamie Example): October invoice" in email.body_text


def test_no_parent_name_anywhere_shows_just_the_student() -> None:
    email = TEMPLATES([_invoice("s3", ("s3",))])
    assert "- Jordan Sample: October invoice, due 1 Nov, not sent" in email.body_text


def test_one_email_lists_every_reminder_and_counts_them() -> None:
    staff = ReminderRequest(
        kind=ReminderKind.STAFF_NOT_PAID, subject_id="st-1", due_on=date(2026, 11, 7)
    )
    email = TEMPLATES([_invoice("s1", ("s1",)), _invoice("fam-example", ("s1", "s2"), 2), staff])
    assert email.subject == "Invoice tracker: 3 invoices overdue, 1 staff payment overdue"
    assert "- Morgan Teacher: pay due 7 Nov, not recorded" in email.body_text
    assert email.body_text.count("\n- ") == 3


def test_repeat_reminder_says_which_round() -> None:
    email = TEMPLATES([_invoice("s1", ("s1",), round=2)])
    assert "not sent (2nd reminder)" in email.body_text


def test_body_has_no_dashboard_link_amounts_or_addresses() -> None:
    body = TEMPLATES([_invoice("s1", ("s1",))]).body_text
    assert "dashboard" not in body
    assert "http" not in body
    assert "$" not in body
    assert "@" not in body


def test_unknown_ids_are_shown_as_ids() -> None:
    email = TEMPLATES([_invoice("s9", ("s9",))])
    assert "- s9: October invoice" in email.body_text


def test_empty_run_has_no_email() -> None:
    with pytest.raises(ValueError, match="at least one"):
        TEMPLATES([])
