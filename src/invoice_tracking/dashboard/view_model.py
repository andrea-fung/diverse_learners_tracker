"""Dashboard view model: everything the page shows, as plain data.

``load_dashboard_data(repo)`` builds it from the store: saved findings (from the last
``reconcile``), students and staff (for names), pending review items and email checks.
Families are named by the parent, the same way as in the reminder email
(``notifications.templates.name_lookups``). ``placeholder_data`` returns fictional
rows, shown only while there is no database yet.
"""

from __future__ import annotations

from collections.abc import Callable, Container, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from enum import StrEnum
from typing import Any

from invoice_tracking.domain.enums import (
    BillingMonth,
    Confidence,
    FamilyPaymentStatus,
    InvoiceStatus,
)
from invoice_tracking.domain.households import HouseholdIndex, normalize_email
from invoice_tracking.domain.models import (
    InvoiceFinding,
    InvoiceSentEvent,
    RawEmail,
    ReviewItem,
    StaffBalance,
    StaffWeek,
    Student,
)
from invoice_tracking.notifications.templates import name_lookups
from invoice_tracking.parsers.email_parser import (
    NO_INVOICE_ATTACHMENT,
    RECIPIENT_NOT_ON_FILE,
    RECIPIENT_SEVERAL_FAMILIES,
    STUDENT_IN_OTHER_FAMILY,
)
from invoice_tracking.ports import Repository
from invoice_tracking.ports.repository import MONTHS_FROM_EMAIL
from invoice_tracking.services.reconciliation import billing_month_for

STATUS_LABELS: dict[InvoiceStatus, str] = {
    InvoiceStatus.DUE: "Due",
    InvoiceStatus.SENT_ON_TIME: "Sent on time",
    InvoiceStatus.SENT_LATE: "Sent late",
    InvoiceStatus.OVERDUE: "Overdue",
}


@dataclass(frozen=True, slots=True)
class InvoiceRow:
    """One due date: the students, the month of the invoice that is due, and status."""

    students_due: str
    invoice_month: str  # the month the invoice bills, e.g. "October 2026" (due 1 Nov)
    last_sent_on: date | None  # the latest send that counted (InvoiceFinding.last_sent_on)
    status: InvoiceStatus


class MatrixCell(StrEnum):
    """What one cell of the Invoices tab's matrix says (one student, one invoice month)."""

    PAID = "PAID"  # sent, and the family's invoices for that month are paid
    INVOICED = "INVOICED"  # sent, on time or late; not (fully) paid
    TODO = "TODO"  # not sent yet: due (grace period) or overdue


#: The matrix cell for each invoice status.
MATRIX_CELLS = {
    InvoiceStatus.SENT_ON_TIME: MatrixCell.INVOICED,
    InvoiceStatus.SENT_LATE: MatrixCell.INVOICED,
    InvoiceStatus.DUE: MatrixCell.TODO,
    InvoiceStatus.OVERDUE: MatrixCell.TODO,
}


@dataclass(frozen=True, slots=True)
class InvoiceMatrix:
    """The Invoices tab: one row per student (by name), one column per invoice month
    (the month billed, oldest first). A cell is ``None`` when that student had no
    invoice due for that month."""

    months: tuple[date, ...] = ()
    rows: tuple[tuple[str, tuple[MatrixCell | None, ...]], ...] = ()
    #: ``(row label, month)`` cells counted from deduced months whose question in the
    #: Review queue is still unanswered ("months unconfirmed").
    unconfirmed: frozenset[tuple[str, date]] = frozenset()

    @property
    def todo(self) -> int:
        """How many invoices still need to be sent: the matrix's TODO cells."""
        return sum(cell is MatrixCell.TODO for _, cells in self.rows for cell in cells)


def invoice_matrix(
    entries: Iterable[tuple[str, date, InvoiceStatus]],
    labels: Mapping[str, str],
    *,
    max_months: int | None = None,
    paid: Container[tuple[str, date]] = (),
    unconfirmed: Container[tuple[str, date]] = (),
) -> InvoiceMatrix:
    """Build the matrix from ``(student ID, invoice month, status)`` entries. A student
    with several due dates billing the same month (or in two findings) gets TODO if any
    of them isn't sent. A sent cell whose ``(student ID, month)`` is in ``paid`` is PAID.
    A shown cell whose ``(student ID, month)`` is in ``unconfirmed`` is flagged.
    Rows are sorted by ``labels[student ID]``. With ``max_months``, only the latest
    that-many months are shown (``dashboard.matrix_months``), and a student with nothing
    in them has no row."""
    cells: dict[str, dict[date, MatrixCell]] = {}
    for student_id, month, status in entries:
        cell = MATRIX_CELLS[status]
        if cell is MatrixCell.INVOICED and (student_id, month) in paid:
            cell = MatrixCell.PAID
        row = cells.setdefault(student_id, {})
        if row.get(month) is not MatrixCell.TODO:
            row[month] = cell
    months = tuple(sorted({m for row in cells.values() for m in row}))
    if max_months is not None:
        months = months[-max_months:]
    shown = [sid for sid in cells if any(m in cells[sid] for m in months)]
    order = sorted(shown, key=lambda sid: (labels.get(sid, sid).casefold(), sid))
    return InvoiceMatrix(
        months=months,
        rows=tuple(
            (labels.get(sid, sid), tuple(cells[sid].get(m) for m in months)) for sid in order
        ),
        unconfirmed=frozenset(
            (labels.get(sid, sid), m)
            for sid in order
            for m in months
            if m in cells[sid] and (sid, m) in unconfirmed
        ),
    )


def student_labels(
    student_ids: Iterable[str], names: Mapping[str, str], family_of: Callable[[str], str]
) -> dict[str, str]:
    """A unique row label per student: the name, or "name (family)" when two students
    share a name."""
    ids = sorted(set(student_ids))
    counts: dict[str, int] = {}
    for sid in ids:
        name = names.get(sid, sid)
        counts[name] = counts.get(name, 0) + 1
    return {
        sid: names.get(sid, sid)
        if counts[names.get(sid, sid)] == 1
        else f"{names.get(sid, sid)} ({family_of(sid)})"
        for sid in ids
    }


@dataclass(frozen=True, slots=True)
class StaffCell:
    """One staff member's week: what the lessons are worth, and whether all are paid.
    ``detail`` is the hover text (hours, and what's unpaid)."""

    text: str
    paid: bool
    detail: str


@dataclass(frozen=True, slots=True)
class StaffMatrix:
    """The Staff pay tab: one row per staff member (by name), one column per week
    (its Monday, oldest first) from the first week anyone taught to the current week.
    A cell is None when they taught nothing that week."""

    weeks: tuple[date, ...] = ()
    rows: tuple[tuple[str, tuple[StaffCell | None, ...]], ...] = ()


def money(cents: int | None) -> str:
    """``123456`` -> ``"$1,234.56"``; None -> ``"wage not set"``."""
    return "wage not set" if cents is None else f"${cents / 100:,.2f}"


def staff_cell(week: StaffWeek) -> StaffCell:
    hours = f"{week.minutes / 60:.2f} h"
    if week.owed_cents is None:
        return StaffCell(hours, paid=False, detail=f"{hours}, wage not set")
    if week.paid:
        detail = f"{hours}, paid"
    elif week.unpaid_cents < week.owed_cents:
        detail = f"{hours}, {money(week.unpaid_cents)} still unpaid"
    else:
        detail = f"{hours}, unpaid"
    return StaffCell(money(week.owed_cents), paid=week.paid, detail=detail)


def staff_matrix(
    balances: Sequence[StaffBalance],
    names: Mapping[str, str],
    today: date,
    *,
    max_weeks: int | None = None,
) -> StaffMatrix:
    """Staff down (by name), weeks across: every Monday from the first week anyone
    taught to the week holding ``today``. With ``max_weeks`` (``dashboard.staff_weeks``),
    only the latest that-many weeks, and a staff member with no lessons in them has no
    row."""
    taught = [b for b in balances if b.weeks]
    if not taught:
        return StaffMatrix()
    first = min(w.week_start for b in taught for w in b.weeks)
    last = max(today - timedelta(days=today.weekday()), first)
    weeks = tuple(first + timedelta(weeks=n) for n in range((last - first).days // 7 + 1))
    if max_weeks is not None:
        weeks = weeks[-max_weeks:]
    rows = []
    for b in sorted(taught, key=lambda b: names.get(b.staff_id, b.staff_id).casefold()):
        by_week = {w.week_start: staff_cell(w) for w in b.weeks}
        if not any(w in by_week for w in weeks):
            continue
        rows.append((names.get(b.staff_id, b.staff_id), tuple(by_week.get(w) for w in weeks)))
    return StaffMatrix(weeks=weeks, rows=tuple(rows))


@dataclass(frozen=True, slots=True)
class EmailPreview:
    """The email a review item is about: recipients, subject, sent time and attachment
    filenames only (never the body or attachment contents)."""

    sent_at: datetime
    to: str
    subject: str
    attachments: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class ReviewRow:
    """One issue to decide. Identical pending items (same ``issue_key``) are one row;
    ``count`` says how many, and deciding ``review_id`` decides them all."""

    review_id: str
    kind: str
    source_text: str
    proposed: str | None
    confidence: Confidence
    proposed_id: str | None = None  # the suggested student / household / staff ID
    count: int = 1
    #: The email(s) behind this item, oldest first; empty for calendar items or emails
    #: whose headers aren't stored (read before Dec 2026, or outside the re-read window).
    emails: tuple[EmailPreview, ...] = ()
    #: Recipient flows ("Recipient not on file", "Sent to several families"): the
    #: addresses in To, each with its household and parent if it's a family email on
    #: file, and the "which student?" items from the same emails (settled together).
    addresses: tuple[AddressOption, ...] = ()
    students: tuple[LinkedStudentRow, ...] = ()
    #: "Student from another family": the family the email went to, and its active
    #: students (credited for the month if the attachment wasn't a mistake).
    recipient_family: str | None = None
    recipient_students: tuple[str, ...] = ()
    #: "Months guessed from send date": the email, the 4 months up to its send month
    #: (oldest first) to tick from, and the month the tracker guessed (pre-ticked).
    email_message_id: str | None = None
    month_options: tuple[date, ...] = ()
    guessed_month: date | None = None
    #: "No invoice attached": the months the email names (subject), if any.
    known_months: tuple[date, ...] = ()
    #: "Months taken from the email": the months the tracker used (pre-ticked).
    deduced_months: tuple[date, ...] = ()
    #: "Which staff member taught this?": when the lesson started and how long it was
    #: (``source_text`` is the lesson's title).
    lesson_starts_at: datetime | None = None
    lesson_minutes: int | None = None
    #: "Staff payment" and the payer kinds: the deposit date (``source_text`` is the
    #: email subject).
    payment_on: date | None = None
    #: "Payer not on file" / "Payer matches several families": who sent it, how much
    #: (cents), and for several families the households their name matched.
    payer_name: str | None = None
    payment_cents: int | None = None
    payer_candidates: tuple[str, ...] = ()
    #: "Cash/cheque payment": the invoice month, and when its invoice was first sent
    #: (``proposed_id`` is the household, ``source_text`` its students).
    invoice_month: date | None = None
    invoice_sent_on: date | None = None


@dataclass(frozen=True, slots=True)
class AddressOption:
    address: str
    household_id: str | None  # None: not a family email on file
    parent: str | None


@dataclass(frozen=True, slots=True)
class LinkedStudentRow:
    """A "which student?" item from the same email, shown inside the recipient card."""

    review_id: str
    student: str
    household_id: str | None
    student_id: str | None = None


@dataclass(frozen=True, slots=True)
class ParentOption:
    """One entry of the "which parent?" drop-down."""

    household_id: str
    label: str  # the parent's full name, with the students to tell families apart


@dataclass(frozen=True, slots=True)
class StudentOption:
    """One entry of the "which student?" drop-down."""

    student_id: str
    label: str  # the student's name, with the parent to tell namesakes apart


@dataclass(frozen=True, slots=True)
class StaffOption:
    """One entry of the "which staff member taught this?" drop-down."""

    staff_id: str
    label: str


@dataclass(frozen=True, slots=True)
class EmailCheckRow:
    """An invoice email that was short and whose gap is still open (rule 5), until the
    manager marks it "Resolved"."""

    email_message_id: str
    family: str
    sent_on: date
    months: str  # e.g. "August, September"
    invoices: str  # "found/expected"
    missing: str  # e.g. "Jamie Example (October)", or "" when unknown


@dataclass(frozen=True, slots=True)
class SummaryTiles:
    invoices_past_due: int
    invoices_overdue: int
    #: Staff pay still owed, in total, and how many staff it's owed to.
    staff_owed_cents: int
    staff_owed_to: int
    review_pending: int
    last_sync_at: datetime | None


@dataclass(frozen=True, slots=True)
class DashboardData:
    summary: SummaryTiles
    invoices: Sequence[InvoiceRow] = field(default_factory=tuple)
    invoice_matrix: InvoiceMatrix = field(default_factory=InvoiceMatrix)
    staff: StaffMatrix = field(default_factory=StaffMatrix)
    review: Sequence[ReviewRow] = field(default_factory=tuple)
    short_emails: Sequence[EmailCheckRow] = field(default_factory=tuple)
    parents: Sequence[ParentOption] = field(default_factory=tuple)
    students: Sequence[StudentOption] = field(default_factory=tuple)
    staff_options: Sequence[StaffOption] = field(default_factory=tuple)
    is_placeholder: bool = False


def summarize(
    invoices: Sequence[InvoiceRow],
    staff: Sequence[StaffBalance],
    review: Sequence[ReviewRow],
    last_sync_at: datetime | None,
) -> SummaryTiles:
    """Count rows into the summary tiles. "Past due" counts every invoice row except
    DUE (still in its grace period). Staff: the unpaid lessons of everyone owed."""
    return SummaryTiles(
        invoices_past_due=sum(r.status is not InvoiceStatus.DUE for r in invoices),
        invoices_overdue=sum(r.status is InvoiceStatus.OVERDUE for r in invoices),
        staff_owed_cents=sum(b.unpaid_cents for b in staff),
        staff_owed_to=sum(b.unpaid_cents > 0 for b in staff),
        review_pending=len(review),
        last_sync_at=last_sync_at,
    )


#: Order of the Invoices tab: what needs action first.
#: Only these appear in the Invoices table (what still needs sending), in this order.
_INVOICE_TABLE_STATUSES = {InvoiceStatus.OVERDUE: 0, InvoiceStatus.DUE: 1}

#: The review label of a lesson whose teacher isn't known (docs/PAYMENTS.md section 5.3).
LESSON_KIND = "Which staff member taught this?"
#: The review labels of a family e-transfer whose family isn't known (section 6.2).
PAYER_NOT_ON_FILE_KIND = "Payer not on file"
PAYER_SEVERAL_KIND = "Payer matches several families"
#: A family with no parent's name in TutorBird.
PARENT_NAME_KIND = "Parent name missing"
#: Two family emails that differ by a letter or two (docs/adr/0015).
EMAIL_TYPO_KIND = "Family email may be mistyped"
#: Invoices naming no month, credited to the months in the subject or other filenames.
MONTHS_FROM_EMAIL_KIND = "Months taken from the email"
#: Has a cash/cheque family paid this month's invoice? (docs/PAYMENTS.md section 8)
CASH_PAYMENT_KIND = "Cash/cheque payment"
#: The same question for a family since taken off the cash/cheque list: the month was
#: sent while it paid by cash or cheque (reconcile keeps these items open).
FORMER_CASH_PAYMENT_KIND = "Former cash/cheque family"
#: Added to the Invoices matrix row of a student whose family pays by cash or cheque.
CASH_MARK = " (cash/cheque)"

#: Review kinds whose ``source_id`` doesn't name an email after the first ":".
_NOT_EMAIL_KINDS = frozenset(
    {"staff_payment", "family_payment", "lesson", "parent_name", "cash_payment", "email_typo"}
)

#: Review item labels, by the kind of row it is about and the rule that sent it to review.
_REVIEW_KINDS = {
    ("student_invoice", "student_in_other_family"): "Student from another family",
    ("student_invoice", None): "Which student?",
    ("invoice_email", "recipient_not_on_file"): "Recipient not on file",
    ("invoice_email", "recipient_several_families"): "Sent to several families",
    ("invoice_email", "no_invoice_attachment"): "No invoice attached",
    ("invoice_email", None): "Invoice email",
    ("invoice_months", MONTHS_FROM_EMAIL): MONTHS_FROM_EMAIL_KIND,
    ("invoice_months", None): "Months guessed from send date",
    ("email_typo", None): EMAIL_TYPO_KIND,
    ("staff_payment", None): "Staff payment",
    ("lesson", None): LESSON_KIND,
    ("family_payment", "payer_several_families"): PAYER_SEVERAL_KIND,
    ("family_payment", None): PAYER_NOT_ON_FILE_KIND,
    ("parent_name", None): PARENT_NAME_KIND,
    ("cash_payment", None): CASH_PAYMENT_KIND,
}


def family_labels(students: Sequence[Student]) -> dict[str, str]:
    """Household ID -> "Parent (Student, Student)", the label of the which-family
    drop-downs. The parent is the Invoices tab's (``name_lookups``); with none, the
    students' names stand in."""
    _, parent_names = name_lookups(students)
    labels: dict[str, str] = {}
    for household, members in HouseholdIndex.build(students).group(students).items():
        names = ", ".join(s.display_name for s in members)
        parent = parent_names.get(household) or next(
            (parent_names[s.student_id] for s in members if s.student_id in parent_names), None
        )
        labels[household] = f"{parent or names} ({names})"
    return labels


def family_choices(
    students: Sequence[Student], exclude: Container[str] = (), *, active_only: bool = True
) -> tuple[ParentOption, ...]:
    """The families to pick from, by label (docs/OPERATIONS_TAB.md section 4.2): each
    household (``HouseholdIndex``, ADR 0015) as its ID and ``family_labels`` label,
    leaving out ``exclude`` (household IDs) and, with ``active_only``, households with
    no active student."""
    labels = family_labels(students)
    active = {
        household
        for household, members in HouseholdIndex.build(students).group(students).items()
        if any(s.active for s in members)
    }
    return tuple(
        sorted(
            (
                ParentOption(household_id=h, label=label)
                for h, label in labels.items()
                if h not in exclude and (h in active or not active_only)
            ),
            key=lambda p: p.label.casefold(),
        )
    )


def load_dashboard_data(
    repository: Repository,
    *,
    billing_month: BillingMonth = BillingMonth.PREVIOUS,
    matrix_months: int | None = None,
    first_month: date | None = None,
    staff_weeks: int | None = None,
    today: date | None = None,
    cash_families: Sequence[str] = (),
) -> DashboardData:
    """Build the view model from findings, students, staff, email checks, review items
    Reads only; nothing is recomputed here (that is ``reconcile``).
    ``billing_month`` (``invoices.billing_month`` in rules.yaml) turns a due date into
    the month of the invoice that is due. ``matrix_months`` (``dashboard.matrix_months``)
    limits the Invoices matrix to the latest that-many months. ``first_month``
    (``dashboard.first_month``) hides invoice months before it everywhere on the
    dashboard: matrix, table and tiles. ``cash_families`` (``payment_method.yaml``):
    TutorBird family IDs of the families who pay by cash or cheque."""
    students = repository.list_students()
    index = HouseholdIndex.build(students)
    households = index.group(students) if students else {}
    cash_households = {h for f in cash_families if (h := index.household_for_family(f)) is not None}
    cash_marks = repository.list_cash_payments()
    student_names, parent_names = name_lookups(students)
    staff_names = {s.staff_id: s.name for s in repository.list_staff()}

    def family(household: str, student_ids: Sequence[str] = ()) -> str:
        parent = parent_names.get(household) or next(
            (parent_names[s] for s in student_ids if s in parent_names), None
        )
        return parent or ", ".join(student_names.get(s, s) for s in student_ids) or household

    def students_text(ids: Sequence[str]) -> str:
        return ", ".join(student_names.get(s, s) for s in ids)

    findings = repository.list_invoice_findings()
    first_sent: dict[tuple[str, date], date] = {}
    for f in findings:
        if f.sent_on is not None:
            key = (f.family_id, billing_month_for(f.scheduled_on, billing_month))
            first_sent[key] = min(first_sent.get(key, f.sent_on), f.sent_on)
    if first_month is not None:
        floor = first_month.replace(day=1)
        findings = [
            f for f in findings if billing_month_for(f.scheduled_on, billing_month) >= floor
        ]

    def invoice_row(f: InvoiceFinding) -> InvoiceRow:
        return InvoiceRow(
            students_due=students_text(f.student_ids),
            invoice_month=f"{billing_month_for(f.scheduled_on, billing_month):%B %Y}",
            last_sent_on=f.last_sent_on,
            status=f.status,
        )

    all_invoice_rows = tuple(invoice_row(f) for f in findings)  # for the summary tiles
    # The Invoices tab: every student x invoice month, sent or not.
    family_of_student = {sid: f.family_id for f in findings for sid in f.student_ids}
    students_of_household: dict[str, list[str]] = {}
    for sid, household in family_of_student.items():
        students_of_household.setdefault(household, []).append(sid)
    labels = student_labels(
        family_of_student,
        student_names,
        lambda sid: family(family_of_student[sid], [sid]),
    )
    for sid, household in family_of_student.items():
        if household in cash_households:
            labels[sid] += CASH_MARK
    all_events = repository.list_invoice_sent_events(accepted_only=False)
    event_of = {e.email_message_id: e for e in all_events}
    review_items = repository.list_review_items()  # pending only
    unconfirmed = {
        (sid, month)
        for item in review_items
        if item.source.source_id.startswith("invoice_months:") and item.match.target_id
        for month in _unconfirmed_months(
            item, event_of.get(item.source.source_id.split(":")[1]), billing_month
        )
        for sid in students_of_household.get(item.match.target_id, ())
    }
    paid_months = {
        (f.family_id, f.billing_month)
        for f in repository.list_family_payment_findings()
        if f.status is FamilyPaymentStatus.PAID
    } | {(p.household_id, p.billing_month) for p in cash_marks}
    matrix = invoice_matrix(
        (
            (sid, billing_month_for(f.scheduled_on, billing_month), f.status)
            for f in findings
            for sid in f.student_ids
        ),
        labels,
        max_months=matrix_months,
        unconfirmed=unconfirmed,
        paid={
            (sid, month)
            for household, month in paid_months
            for sid in students_of_household.get(household, ())
        },
    )
    # The table: only what still needs sending (Overdue, Due), sorted by status, then
    # student name, then invoice month (oldest first).
    invoices = tuple(
        invoice_row(f)
        for f in sorted(
            (f for f in findings if f.status in _INVOICE_TABLE_STATUSES),
            key=lambda f: (
                _INVOICE_TABLE_STATUSES[f.status],
                students_text(f.student_ids).casefold(),
                f.scheduled_on,
            ),
        )
    )
    balances = repository.list_staff_balances()
    staff = staff_matrix(balances, staff_names, today or date.today(), max_weeks=staff_weeks)

    def proposed(kind: str, target: str | None) -> str | None:
        if target is None:
            return None
        if kind == "student_invoice":
            return student_names.get(target, target)
        if kind == "staff_payment":
            return staff_names.get(target, target)
        if kind in ("parent_name", "email_typo"):
            return None  # nothing to suggest
        return family(target, [s.student_id for s in households.get(target, ())])

    review = []
    pending = sorted(review_items, key=lambda i: i.review_id)
    groups: dict[str, list[str]] = {}
    message_of: dict[str, str] = {}
    for item in pending:
        groups.setdefault(item.issue_key or item.review_id, []).append(item.review_id)
        kind, _, rest = item.source.source_id.partition(":")
        if kind not in _NOT_EMAIL_KINDS and rest:
            message_of[item.review_id] = rest.split(":", 1)[0]
    stored = repository.get_sent_emails(message_of.values())
    payment_of = (
        {p.email_message_id: p for p in repository.list_staff_payments(accepted_only=False)}
        if any(i.source.source_id.startswith("staff_payment:") for i in pending)
        else {}
    )
    family_payment_of = (
        {p.email_message_id: p for p in repository.list_family_payments(accepted_only=False)}
        if any(i.source.source_id.startswith("family_payment:") for i in pending)
        else {}
    )
    lesson_of = (
        {x.event_id: x for x in repository.list_lessons(accepted_only=False)}
        if any(i.source.source_id.startswith("lesson:") for i in pending)
        else {}
    )
    household_of_message = {
        e.email_message_id: e.match.target_id for e in all_events if e.match.target_id
    }
    sent_on_of_message = {e.email_message_id: e.sent_on for e in all_events}
    months_of_message = {e.email_message_id: e.billing_months for e in all_events}
    active_members = {
        h: tuple(s.student_id for s in members if s.active)
        for h, members in (index.group(students) if students else {}).items()
    }
    # "which student?" items from emails that are also under a recipient review are
    # settled inside that card, not shown on their own.
    recipient_rules = {RECIPIENT_NOT_ON_FILE, RECIPIENT_SEVERAL_FAMILIES}
    recipient_messages = {
        message_of[i.review_id]
        for i in pending
        if i.source.source_id.startswith("invoice_email:") and i.match.rule_id in recipient_rules
    }
    linked_by_message: dict[str, list[LinkedStudentRow]] = {}
    for item in pending:
        if (
            item.source.source_id.startswith("student_invoice:")
            and message_of.get(item.review_id) in recipient_messages
        ):
            target = item.match.target_id
            linked_by_message.setdefault(message_of[item.review_id], []).append(
                LinkedStudentRow(
                    review_id=item.review_id,
                    student=student_names.get(target or "", target or "?"),
                    household_id=index.by_student.get(target or ""),
                    student_id=target,
                )
            )
    linked_ids = {s.review_id for rows in linked_by_message.values() for s in rows}
    for item in pending:
        group = groups[item.issue_key or item.review_id]
        if group[0] != item.review_id or item.review_id in linked_ids:
            continue  # an identical issue already has its row, or it's in a recipient card
        kind, _, rest = item.source.source_id.partition(":")
        label = _REVIEW_KINDS.get((kind, item.match.rule_id)) or _REVIEW_KINDS.get(
            (kind, None), "Review"
        )
        if kind == "cash_payment" and item.match.target_id not in cash_households:
            label = FORMER_CASH_PAYMENT_KIND
        lesson = lesson_of.get(rest) if kind == "lesson" else None
        payment = payment_of.get(rest) if kind == "staff_payment" else None
        family_payment = family_payment_of.get(rest) if kind == "family_payment" else None
        cash_month = (
            date.fromisoformat(rest.rsplit(":", 1)[1] + "-01") if kind == "cash_payment" else None
        )
        review.append(
            ReviewRow(
                review_id=item.review_id,
                kind=label,
                source_text=item.match.source_text,
                proposed=proposed(kind, item.match.target_id),
                proposed_id=item.match.target_id,
                confidence=item.match.confidence,
                count=len(group),
                lesson_starts_at=lesson.starts_at if lesson else None,
                lesson_minutes=lesson.minutes if lesson else None,
                payment_on=(
                    payment.paid_on
                    if payment
                    else family_payment.paid_on
                    if family_payment
                    else None
                ),
                payer_name=family_payment.payer_name if family_payment else None,
                payment_cents=family_payment.amount_cents if family_payment else None,
                payer_candidates=family_payment.candidates if family_payment else (),
                invoice_month=cash_month,
                invoice_sent_on=(
                    first_sent.get((item.match.target_id or "", cash_month)) if cash_month else None
                ),
                emails=_previews(
                    stored[message_of[rid]] for rid in group if message_of.get(rid) in stored
                ),
                addresses=(
                    _address_options(item.match.source_text, index, family)
                    if (item.match.rule_id in recipient_rules and kind == "invoice_email")
                    or kind == "email_typo"
                    else ()
                ),
                students=tuple(
                    s for rid in group for s in linked_by_message.get(message_of.get(rid, ""), [])
                ),
                **_recipient_family(
                    item.match.rule_id,
                    household_of_message.get(message_of.get(item.review_id, "")),
                    active_members,
                    family,
                ),
                **(
                    {
                        **_month_choices(
                            message_of[item.review_id],
                            sent_on_of_message.get(message_of[item.review_id]),
                            billing_month,
                        ),
                        "known_months": months_of_message.get(message_of[item.review_id], ()),
                    }
                    if item.match.rule_id == NO_INVOICE_ATTACHMENT and item.review_id in message_of
                    else {}
                ),
                **(
                    _month_choices(
                        message_of[item.review_id],
                        sent_on_of_message.get(message_of[item.review_id]),
                        billing_month,
                        months_of_message.get(message_of[item.review_id], ())
                        if item.match.rule_id == MONTHS_FROM_EMAIL
                        else (),
                    )
                    if kind == "invoice_months" and item.review_id in message_of
                    else {}
                ),
            )
        )

    resolved = repository.list_resolved_email_checks()
    short_emails = tuple(
        EmailCheckRow(
            email_message_id=c.email_message_id,
            family=family(c.family_id),
            sent_on=c.sent_on,
            months=", ".join(f"{m:%B}" for m in c.billing_months),
            invoices=f"{c.found}/{c.expected}",
            missing=", ".join(f"{student_names.get(s, s)} ({m:%B})" for s, m in c.missing),
        )
        for c in sorted(repository.list_invoice_email_checks(), key=lambda c: c.sent_on)
        if not c.complete and c.email_message_id not in resolved
    )

    review_rows = tuple(review)
    parents = family_choices(students, active_only=False)
    student_options = tuple(
        sorted(
            (
                StudentOption(
                    student_id=s.student_id,
                    label=s.display_name
                    + (f" ({parent_names[s.student_id]})" if s.student_id in parent_names else ""),
                )
                for s in students
                if s.active
            ),
            key=lambda o: o.label.casefold(),
        )
    )
    return DashboardData(
        summary=summarize(all_invoice_rows, balances, review_rows, repository.get_last_sync_at()),
        invoices=invoices,
        invoice_matrix=matrix,
        staff=staff,
        review=review_rows,
        short_emails=short_emails,
        parents=parents,
        students=student_options,
        staff_options=tuple(
            sorted(
                (StaffOption(staff_id=sid, label=name) for sid, name in staff_names.items()),
                key=lambda o: o.label.casefold(),
            )
        ),
    )


def _recipient_family(
    rule_id: str,
    household: str | None,
    active_members: Mapping[str, tuple[str, ...]],
    family: Callable[[str], str],
) -> dict[str, Any]:
    """For "Student from another family" and "No invoice attached": the family the
    email went to and its active students; nothing for other kinds."""
    if rule_id not in (STUDENT_IN_OTHER_FAMILY, NO_INVOICE_ATTACHMENT) or household is None:
        return {}
    return {
        "recipient_family": family(household),
        "recipient_students": active_members.get(household, ()),
    }


def _month_choices(
    message_id: str,
    sent_on: date | None,
    billing_month: BillingMonth,
    deduced: Sequence[date] = (),
) -> dict[str, Any]:
    """The months to tick for a months question: the 4 months up to the send month,
    oldest first, and what to pre-tick. "Months guessed from send date": the tracker's
    guess (the month billed by the due date whose window the email fell in, for
    invoices due on the 1st). "Months taken from the email": the ``deduced`` months it
    used (added to the options if older)."""
    if deduced:
        months = set(_month_choices(message_id, sent_on, billing_month).get("month_options", ()))
        return {
            "email_message_id": message_id,
            "month_options": tuple(sorted(months | set(deduced))),
            "deduced_months": tuple(deduced),
        }
    if sent_on is None:
        return {"email_message_id": message_id}
    send_month = sent_on.replace(day=1)
    options = []
    month = send_month
    for _ in range(4):
        options.append(month)
        month = (month - timedelta(days=1)).replace(day=1)
    due = (sent_on + timedelta(days=2)).replace(day=1)  # early_days: sent up to 2 days early
    return {
        "email_message_id": message_id,
        "month_options": tuple(reversed(options)),
        "guessed_month": billing_month_for(due, billing_month),
    }


def _unconfirmed_months(
    item: ReviewItem, event: InvoiceSentEvent | None, billing_month: BillingMonth
) -> tuple[date, ...]:
    """The months a pending months question's email was counted toward: the months it
    took from the email (rule 3b), or the month guessed from its send date (3c)."""
    if event is None:
        return ()
    if item.match.rule_id == MONTHS_FROM_EMAIL:
        return event.billing_months
    guess = _month_choices(event.email_message_id, event.sent_on, billing_month)
    return (guess["guessed_month"],)


def _address_options(
    source_text: str, index: HouseholdIndex, family: Callable[[str], str]
) -> tuple[AddressOption, ...]:
    """The recipient addresses of a recipient review, each with its household (if it
    is a family email on file)."""
    options = []
    for raw in source_text.split(","):
        address = normalize_email(raw)
        if address is None:
            continue
        household = index.household_for_email(address)
        options.append(
            AddressOption(
                address=address,
                household_id=household,
                parent=family(household) if household else None,
            )
        )
    return tuple(options)


def _previews(emails: Iterable[RawEmail]) -> tuple[EmailPreview, ...]:
    unique = {e.message_id: e for e in emails}.values()
    return tuple(
        EmailPreview(
            sent_at=e.sent_at,
            to=", ".join(e.to),
            subject=e.subject,
            attachments=e.attachment_names,
        )
        for e in sorted(unique, key=lambda e: e.sent_at)
    )


def placeholder_data(today: date) -> DashboardData:
    """Fictional sample rows for previewing the layout. Contains no real data."""
    d = today
    invoices = (
        InvoiceRow("Alex, Jamie", "September 2026", d - timedelta(days=12),
                   InvoiceStatus.SENT_ON_TIME),
        InvoiceRow("Jordan", "September 2026", d - timedelta(days=3), InvoiceStatus.SENT_LATE),
        InvoiceRow("Alex, Jamie", "October 2026", d - timedelta(days=4), InvoiceStatus.OVERDUE),
        InvoiceRow("Alex, Jamie", "November 2026", None, InvoiceStatus.DUE),
    )  # fmt: skip

    def week(monday: date, minutes: int, owed: int | None, unpaid: int = 0) -> StaffWeek:
        return StaffWeek(week_start=monday, minutes=minutes, owed_cents=owed, unpaid_cents=unpaid)

    nov2, nov9, nov16 = date(2026, 11, 2), date(2026, 11, 9), date(2026, 11, 16)
    balances = (
        StaffBalance(
            staff_id="Casey Tutor",
            weeks=(week(nov2, 240, 12000), week(nov9, 240, 12000), week(nov16, 240, 12000)),
        ),
        StaffBalance(
            staff_id="Morgan Teacher",
            weeks=(week(nov2, 180, 9000), week(nov9, 120, 6000, 3000)),
        ),
        StaffBalance(staff_id="Sam Instructor", weeks=(week(nov16, 180, None),)),
    )
    staff = staff_matrix(balances, {}, nov16)
    review = (
        ReviewRow(
            "rv-1",
            LESSON_KIND,
            "Alex Example (Lesson with Robin New)",
            None,
            Confidence.LOW,
            lesson_starts_at=datetime(2026, 11, 3, 21, 0, tzinfo=UTC),
            lesson_minutes=60,
        ),
        ReviewRow(
            "rv-2", "Invoice sent", "Invoices for November", "Example Family", Confidence.LOW
        ),
    )
    last_sync = datetime.now(UTC) - timedelta(hours=3)
    return DashboardData(
        summary=summarize(invoices, balances, review, last_sync),
        invoices=invoices,
        invoice_matrix=invoice_matrix(
            (
                ("alex", date(2026, 8, 1), InvoiceStatus.SENT_ON_TIME),
                ("alex", date(2026, 9, 1), InvoiceStatus.SENT_ON_TIME),
                ("alex", date(2026, 10, 1), InvoiceStatus.OVERDUE),
                ("alex", date(2026, 11, 1), InvoiceStatus.DUE),
                ("jamie", date(2026, 9, 1), InvoiceStatus.SENT_ON_TIME),
                ("jamie", date(2026, 10, 1), InvoiceStatus.OVERDUE),
                ("jamie", date(2026, 11, 1), InvoiceStatus.DUE),
                ("jordan", date(2026, 8, 1), InvoiceStatus.SENT_LATE),
                ("jordan", date(2026, 9, 1), InvoiceStatus.SENT_LATE),
                ("jordan", date(2026, 10, 1), InvoiceStatus.SENT_ON_TIME),
            ),
            {"alex": "Alex", "jamie": "Jamie", "jordan": "Jordan"},
        ),
        staff=staff,
        review=review,
        is_placeholder=True,
    )
