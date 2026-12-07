"""Dashboard view model: everything the page shows, as plain data.

``load_dashboard_data(repo)`` builds it from the store: saved findings (from the last
``reconcile``), students and staff (for names), pending review items and email checks.
Families are named by the parent, the same way as in the reminder email
(``notifications.templates.name_lookups``). ``placeholder_data`` returns fictional
rows, shown only while there is no database yet.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Any

from invoice_tracking.domain.enums import (
    BillingMonth,
    Confidence,
    InvoiceStatus,
    StaffPaymentStatus,
)
from invoice_tracking.domain.households import HouseholdIndex, normalize_email
from invoice_tracking.domain.models import InvoiceFinding, RawEmail
from invoice_tracking.notifications.templates import name_lookups
from invoice_tracking.parsers.email_parser import (
    NO_INVOICE_ATTACHMENT,
    RECIPIENT_NOT_ON_FILE,
    RECIPIENT_SEVERAL_FAMILIES,
    STUDENT_IN_OTHER_FAMILY,
)
from invoice_tracking.ports import Repository
from invoice_tracking.services.reconciliation import billing_month_for

STATUS_LABELS: dict[InvoiceStatus | StaffPaymentStatus, str] = {
    InvoiceStatus.DUE: "Due",
    InvoiceStatus.SENT_ON_TIME: "Sent on time",
    InvoiceStatus.SENT_LATE: "Sent late",
    InvoiceStatus.OVERDUE: "Overdue",
    StaffPaymentStatus.NOT_YET_DUE: "Not yet due",
    StaffPaymentStatus.PAID_ON_TIME: "Paid on time",
    StaffPaymentStatus.PAID_LATE: "Paid late",
    StaffPaymentStatus.OVERDUE: "Overdue",
}


@dataclass(frozen=True, slots=True)
class InvoiceRow:
    """One due date: the students, the month of the invoice that is due, and status."""

    students_due: str
    invoice_month: str  # the month the invoice bills, e.g. "October 2026" (due 1 Nov)
    last_sent_on: date | None  # the latest send that counted (InvoiceFinding.last_sent_on)
    status: InvoiceStatus


@dataclass(frozen=True, slots=True)
class StaffRow:
    staff: str
    period: str
    due_on: date
    paid_on: date | None
    note: str | None
    confidence: Confidence | None
    status: StaffPaymentStatus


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
    staff_due: int
    staff_paid: int
    staff_overdue: int
    review_pending: int
    last_sync_at: datetime | None


@dataclass(frozen=True, slots=True)
class DashboardData:
    summary: SummaryTiles
    invoices: Sequence[InvoiceRow] = field(default_factory=tuple)
    staff: Sequence[StaffRow] = field(default_factory=tuple)
    review: Sequence[ReviewRow] = field(default_factory=tuple)
    short_emails: Sequence[EmailCheckRow] = field(default_factory=tuple)
    parents: Sequence[ParentOption] = field(default_factory=tuple)
    students: Sequence[StudentOption] = field(default_factory=tuple)
    is_placeholder: bool = False


def summarize(
    invoices: Sequence[InvoiceRow],
    staff: Sequence[StaffRow],
    review: Sequence[ReviewRow],
    last_sync_at: datetime | None,
) -> SummaryTiles:
    """Count rows into the summary tiles. "Past due" counts every invoice row except
    DUE (still in its grace period), and every staff row that is not NOT_YET_DUE."""
    paid = {StaffPaymentStatus.PAID_ON_TIME, StaffPaymentStatus.PAID_LATE}
    return SummaryTiles(
        invoices_past_due=sum(r.status is not InvoiceStatus.DUE for r in invoices),
        invoices_overdue=sum(r.status is InvoiceStatus.OVERDUE for r in invoices),
        staff_due=sum(r.status is not StaffPaymentStatus.NOT_YET_DUE for r in staff),
        staff_paid=sum(r.status in paid for r in staff),
        staff_overdue=sum(r.status is StaffPaymentStatus.OVERDUE for r in staff),
        review_pending=len(review),
        last_sync_at=last_sync_at,
    )


#: Order of the Invoices tab: what needs action first.
#: Only these appear in the Invoices table (what still needs sending), in this order.
_INVOICE_TABLE_STATUSES = {InvoiceStatus.OVERDUE: 0, InvoiceStatus.DUE: 1}

#: Review item labels, by the kind of row it is about and the rule that sent it to review.
_REVIEW_KINDS = {
    ("student_invoice", "student_in_other_family"): "Student from another family",
    ("student_invoice", None): "Which student?",
    ("invoice_email", "recipient_not_on_file"): "Recipient not on file",
    ("invoice_email", "recipient_several_families"): "Sent to several families",
    ("invoice_email", "no_invoice_attachment"): "No invoice attached",
    ("invoice_email", None): "Invoice email",
    ("invoice_months", None): "Months guessed from send date",
    ("staff_payment", None): "Staff payment",
}


def load_dashboard_data(
    repository: Repository,
    *,
    billing_month: BillingMonth = BillingMonth.PREVIOUS,
) -> DashboardData:
    """Build the view model from findings, students, staff, email checks, review items
    Reads only; nothing is recomputed here (that is ``reconcile``).
    ``billing_month`` (``invoices.billing_month`` in rules.yaml) turns a due date into
    the month of the invoice that is due."""
    students = repository.list_students()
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

    def invoice_row(f: InvoiceFinding) -> InvoiceRow:
        return InvoiceRow(
            students_due=students_text(f.student_ids),
            invoice_month=f"{billing_month_for(f.scheduled_on, billing_month):%B %Y}",
            last_sent_on=f.last_sent_on,
            status=f.status,
        )

    all_invoice_rows = tuple(invoice_row(f) for f in findings)  # for the summary tiles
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
    staff_findings = repository.list_staff_payment_findings()
    staff = tuple(
        StaffRow(
            staff=staff_names.get(s.staff_id, s.staff_id),
            period=f"{s.period_start:%B %Y}",
            due_on=s.due_on,
            paid_on=s.paid_on,
            note=None,
            confidence=None,
            status=s.status,
        )
        for s in staff_findings
    )

    def proposed(kind: str, target: str | None) -> str | None:
        if target is None:
            return None
        if kind == "student_invoice":
            return student_names.get(target, target)
        if kind == "staff_payment":
            return staff_names.get(target, target)
        return family(target)

    review = []
    pending = sorted(repository.list_review_items(), key=lambda i: i.review_id)  # pending only
    groups: dict[str, list[str]] = {}
    message_of: dict[str, str] = {}
    for item in pending:
        groups.setdefault(item.issue_key or item.review_id, []).append(item.review_id)
        kind, _, rest = item.source.source_id.partition(":")
        if kind != "staff_payment" and rest:
            message_of[item.review_id] = rest.split(":", 1)[0]
    stored = repository.get_sent_emails(message_of.values())
    index = HouseholdIndex.build(students)
    all_events = repository.list_invoice_sent_events(accepted_only=False)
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
        kind = item.source.source_id.split(":", 1)[0]
        label = _REVIEW_KINDS.get((kind, item.match.rule_id)) or _REVIEW_KINDS.get(
            (kind, None), "Review"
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
                emails=_previews(
                    stored[message_of[rid]] for rid in group if message_of.get(rid) in stored
                ),
                addresses=(
                    _address_options(item.match.source_text, index, family)
                    if item.match.rule_id in recipient_rules and kind == "invoice_email"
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
    households = index.group(students) if students else {}
    parents = tuple(
        sorted(
            (
                ParentOption(
                    household_id=h,
                    label=f"{family(h, [s.student_id for s in members])} "
                    f"({', '.join(s.display_name for s in members)})",
                )
                for h, members in households.items()
            ),
            key=lambda p: p.label.casefold(),
        )
    )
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
        summary=summarize(all_invoice_rows, staff, review_rows, repository.get_last_sync_at()),
        invoices=invoices,
        staff=staff,
        review=review_rows,
        short_emails=short_emails,
        parents=parents,
        students=student_options,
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
    message_id: str, sent_on: date | None, billing_month: BillingMonth
) -> dict[str, Any]:
    """The months to tick for a "months guessed" item: the 4 months up to the send
    month, oldest first, and the tracker's guess (the month billed by the due date whose
    window the email fell in, for invoices due on the 1st)."""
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
    staff = (
        StaffRow(
            "Casey Tutor", "October", d - timedelta(days=5), d - timedelta(days=8),
            "paid Casey", Confidence.HIGH, StaffPaymentStatus.PAID_ON_TIME,
        ),
        StaffRow(
            "Morgan Teacher", "October", d - timedelta(days=5), None,
            None, None, StaffPaymentStatus.OVERDUE,
        ),
        StaffRow(
            "Sam Instructor", "November", d + timedelta(days=25), None,
            None, None, StaffPaymentStatus.NOT_YET_DUE,
        ),
    )  # fmt: skip
    review = (
        ReviewRow("rv-1", "Staff payment", "staff member paid", None, Confidence.LOW),
        ReviewRow(
            "rv-2", "Invoice sent", "Invoices for November", "Example Family", Confidence.LOW
        ),
    )
    last_sync = datetime.now(UTC) - timedelta(hours=3)
    return DashboardData(
        summary=summarize(invoices, staff, review, last_sync),
        invoices=invoices,
        staff=staff,
        review=review,
        is_placeholder=True,
    )
