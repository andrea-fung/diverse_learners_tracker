"""Reminder email template: one summary email per run (decided Dec 2026).

Reminders go only to the manager's own address (``INVOICE_TRACKING_MANAGER_EMAIL``).
They may name the parent, the students and the staff member, since the manager needs
that to act, but include nothing else personal (no amounts, no contact details).

Families are named by the **parent's name** (decided Dec 2026): the TutorBird "Parent"
field, else Parent Contact 1's name; that is who the invoice email goes to.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from datetime import date

from invoice_tracking.domain.enums import BillingMonth, ReminderKind
from invoice_tracking.domain.households import HouseholdIndex
from invoice_tracking.domain.models import OutgoingEmail, ReminderRequest, Staff, Student
from invoice_tracking.services.reconciliation import billing_month_for

_ORDINALS = {2: "2nd", 3: "3rd"}


class ReminderTemplates:
    """Renders a run's ``ReminderRequest`` list -> one ``OutgoingEmail``.

    Usable as a ``ReminderRenderer``. Inputs: the manager's address, the
    ``billing_month`` setting (due 1 Nov -> the October invoice) and name lookups:
    ``student_names`` (student ID -> name), ``parent_names`` (student ID or household
    ID -> parent's name) and ``staff_names``. Unknown IDs are shown as the ID.

    Output, e.g.::

        Subject: Invoice tracker: 2 invoices overdue
        - Pat Example (Alex Example): October invoice, due 1 Nov, not sent
        - Sam Sample (Jordan Sample, Riley Sample): 1 of 2 October invoices, due 1 Nov,
          not sent
    """

    def __init__(
        self,
        *,
        manager_email: str,
        billing_month: BillingMonth,
        student_names: Mapping[str, str],
        parent_names: Mapping[str, str],
        staff_names: Mapping[str, str] | None = None,
    ) -> None:
        self._to = manager_email
        self._billing_month = billing_month
        self._students = student_names
        self._parents = parent_names
        self._staff = staff_names or {}

    @classmethod
    def from_records(
        cls,
        *,
        manager_email: str,
        billing_month: BillingMonth,
        students: Sequence[Student],
        staff: Iterable[Staff] = (),
    ) -> ReminderTemplates:
        """Build the lookups from stored students (grouped into households) and staff."""
        student_names, parent_names = name_lookups(students)
        return cls(
            manager_email=manager_email,
            billing_month=billing_month,
            student_names=student_names,
            parent_names=parent_names,
            staff_names={s.staff_id: s.name for s in staff},
        )

    def __call__(self, requests: Sequence[ReminderRequest]) -> OutgoingEmail:
        if not requests:
            raise ValueError("a reminder email needs at least one reminder")
        invoices = [r for r in requests if r.kind is ReminderKind.INVOICE_NOT_SENT]
        staff = [r for r in requests if r.kind is ReminderKind.STAFF_NOT_PAID]
        missing = sum(r.missing or 1 for r in invoices)
        parts = []
        if invoices:
            parts.append(f"{missing} invoice{'s' if missing != 1 else ''} overdue")
        if staff:
            parts.append(f"{len(staff)} staff payment{'s' if len(staff) != 1 else ''} overdue")
        lines = ["These are past their due date and grace period:", ""]
        lines += [f"- {self._invoice_line(r)}" for r in invoices]
        if invoices and staff:
            lines.append("")
        lines += [f"- {self._staff_line(r)}" for r in staff]
        lines += [
            "",
            "Sent by invoice-tracking. You get each reminder once; nothing here is sent "
            "to families.",
        ]
        return OutgoingEmail(
            to=self._to,
            subject="Invoice tracker: " + ", ".join(parts),
            body_text="\n".join(lines),
        )

    def _invoice_line(self, request: ReminderRequest) -> str:
        month = billing_month_for(request.due_on, self._billing_month).strftime("%B")
        students = request.student_ids or (request.subject_id,)
        names = ", ".join(self._students.get(s, s) for s in students)
        parent = self._parents.get(request.subject_id) or self._parents.get(students[0])
        who = f"{parent} ({names})" if parent else names
        if len(students) > 1:  # family level: some sent, but not whose
            what = f"{request.missing or len(students)} of {len(students)} {month} invoices"
        else:
            what = f"{month} invoice"
        return f"{who}: {what}, due {_day(request.due_on)}, not sent{_repeat(request)}"

    def _staff_line(self, request: ReminderRequest) -> str:
        name = self._staff.get(request.subject_id, request.subject_id)
        return f"{name}: pay due {_day(request.due_on)}, not recorded{_repeat(request)}"


def name_lookups(students: Sequence[Student]) -> tuple[dict[str, str], dict[str, str]]:
    """``(student ID -> name, student or household ID -> parent's name)``.

    The parent is the "Parent" field, else Parent Contact 1; a sibling without one uses
    the household's. Shared by the reminder email and the dashboard so both name
    families the same way.
    """
    parent_names: dict[str, str] = {}
    for household, members in HouseholdIndex.build(students).group(students).items():
        parents = [p for s in members if (p := _parent(s))]
        for student in members:
            own = _parent(student) or (parents[0] if parents else None)
            if own:
                parent_names[student.student_id] = own
        if parents:
            parent_names[household] = parents[0]
    return {s.student_id: s.display_name for s in students}, parent_names


def _parent(student: Student) -> str | None:
    return student.family_name or student.parent_contact_name


def _day(day: date) -> str:
    return f"{day.day} {day:%b}"


def _repeat(request: ReminderRequest) -> str:
    if request.round == 1:
        return ""
    return f" ({_ORDINALS.get(request.round, f'{request.round}th')} reminder)"
