"""Domain models: the vocabulary every layer shares.

All models are immutable pydantic models (``frozen=True``) that reject unknown
fields, so bad data fails loudly at the boundary where it enters the system.

Money is stored as integer minor units (``amount_cents``) to avoid float rounding.

Personal data: ``Student.display_name``, ``Staff.name``, emails, amounts and any
``source_text`` are personal data. Never log these fields; log IDs instead
(``invoice_tracking.logging_config`` redacts them as a safety net).
"""

from __future__ import annotations

from datetime import date, datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from invoice_tracking.domain.enums import (
    Confidence,
    InvoiceMatchLevel,
    InvoiceStatus,
    ReminderKind,
    ReminderOutcome,
    ReviewDecision,
    Source,
    StaffPaymentStatus,
)


class DomainModel(BaseModel):
    """Base class: immutable, strict about unknown fields, whitespace-trimmed strings."""

    model_config = ConfigDict(frozen=True, extra="forbid", str_strip_whitespace=True)


class SourceRef(DomainModel):
    """Natural key of a record in its source system: makes ingestion idempotent."""

    source: Source
    source_id: str = Field(min_length=1)


# --------------------------------------------------------------------------- TutorBird data


class Student(DomainModel):
    """A student as known to TutorBird (from the Zapier students Table).

    Siblings usually share a ``family_id``, but TutorBird can split them across family
    accounts, so households are built from ``family_email`` and
    ``parent_contact_name`` too (docs/adr/0015).
    ``started_on`` / ``inactive_on`` come from the Table's "Date Started" / "Inactive
    Date" fields and decide which due dates the student counts toward (docs/adr/0013).
    """

    student_id: str = Field(min_length=1, description="TutorBird student ID")
    display_name: str = Field(min_length=1)
    family_id: str | None = Field(default=None, description="TutorBird family ID")
    family_name: str | None = None
    family_email: str | None = None
    parent_contact_name: str | None = Field(
        default=None,
        description="Parent Contact 1 first + last name; links households (docs/adr/0015)",
    )
    active: bool = True
    started_on: date | None = None
    inactive_on: date | None = None
    source: SourceRef

    def was_active_on(self, day: date) -> bool:
        """True if this student should be invoiced for a due date on ``day``.

        Decided Dec 2026: "Date Started" and "Inactive Date" are expected to stay blank,
        so **the Status decides**: with no dates, an Active student counts for every due
        date and an inactive one for none (never a false reminder).

        If a date is filled in, it is used: not yet started, or on/after the inactive
        date -> False.

        TODO(feature: status history): with no dates, past months are judged by
        *today's* Status (accepted for now). So:
        - a student who leaves has every past month dropped too, and a missed invoice
          from before they left is no longer flagged;
        - a new or returning student is expected for past months, before they started,
          which can raise false "not sent" findings (reminders only go out within
          ``lookback_days``, but that is still months).
        Fix: record each student's status at every sync (first seen Active, first seen
        inactive) and use those dates when TutorBird's are blank; until a student has
        history, count them only from the first sync that saw them.
        """
        if self.started_on is not None and day < self.started_on:
            return False
        if self.inactive_on is not None:
            return day < self.inactive_on
        return self.active


class Staff(DomainModel):
    """A staff member, from config/staff.yaml (TutorBird has no staff export)."""

    staff_id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    aliases: tuple[str, ...] = ()


class Invoice(DomainModel):
    """An invoice created in TutorBird, relayed via the Zapier invoices Table.

    TutorBird issues one invoice per student, but the Zapier Table only carries the
    family, so ``student_id`` is left None (no source names the student; invoices are
    not backfilled from TutorBird's CSV export).
    """

    invoice_id: str = Field(min_length=1, description="TutorBird invoice ID")
    family_id: str = Field(min_length=1, description="TutorBird family ID")
    student_id: str | None = Field(default=None, description="Not in the Zapier Table; None")
    invoice_number: str | None = None
    issued_on: date
    due_on: date | None = None
    amount_cents: int = Field(ge=0)
    currency: str = Field(pattern=r"^[A-Z]{3}$")
    void: bool = False
    source: SourceRef


# --------------------------------------------------------------------------- raw inputs


class RawEmail(DomainModel):
    """A sent email as returned by an EmailReader, before parsing.

    Headers and attachment filenames only: the body is never read (decided Dec 2026),
    so no message text is fetched or stored.
    """

    message_id: str = Field(min_length=1)
    thread_id: str | None = None
    sent_at: datetime
    to: tuple[str, ...] = ()
    subject: str = ""
    attachment_names: tuple[str, ...] = Field(
        default=(), description="Attachment filenames only; contents are never downloaded"
    )


class RawCalendarEvent(DomainModel):
    """A calendar event as returned by a CalendarSource, before parsing."""

    event_id: str = Field(min_length=1)
    calendar_name: str
    starts_at: datetime
    ends_at: datetime
    title: str = ""
    notes: str | None = None


class OutgoingEmail(DomainModel):
    """An email for an EmailSender to send (reminders go to the manager only)."""

    to: str = Field(min_length=3)
    subject: str = Field(min_length=1)
    body_text: str


# --------------------------------------------------------------------------- parsed records


class ParsedMatch(DomainModel):
    """Result of fuzzy-matching messy text to a known entity.

    Always carries the text it came from and the rule that fired, so every
    automatic decision can be audited and corrected in the review queue.
    """

    target_id: str | None = Field(
        default=None,
        description="Matched household ID (invoice evidence) / staff_id, or None if no match",
    )
    score: float = Field(ge=0.0, le=1.0)
    confidence: Confidence
    source_text: str
    rule_id: str = Field(min_length=1)

    @property
    def needs_review(self) -> bool:
        """True unless the match is confident enough to be accepted automatically."""
        return self.confidence is not Confidence.HIGH or self.target_id is None


class StudentInvoiceSent(DomainModel):
    """Evidence that one student's invoice for one billing month was sent (docs/adr/0014).

    Comes from one invoice attachment whose filename names the student and the month,
    e.g. ``"Invoice to Alex_October 2026.pdf"``. ``match.target_id`` is the student ID.
    This is the first-choice evidence; attachments that don't name a known student fall
    back to ``InvoiceSentEvent`` (family counting).
    """

    email_message_id: str = Field(min_length=1)
    attachment_name: str = Field(min_length=1, description="Personal data: names the student")
    sent_on: date
    billing_month: date = Field(description="First day of the month the invoice bills for")
    match: ParsedMatch

    @field_validator("billing_month")
    @classmethod
    def _first_of_month(cls, value: date) -> date:
        if value.day != 1:
            raise ValueError("billing_month must be the first day of a month")
        return value


class InvoiceSentEvent(DomainModel):
    """Family-level summary of one invoice email (docs/adr/0013, 0014).

    One per invoice email, alongside any ``StudentInvoiceSent`` items for its named
    attachments.

    - ``invoice_attachments``: all invoice attachments in the email.
    - ``unnamed_invoice_count``: those that did **not** name a known student, so
      reconciliation can only count them against the family (the fallback).
    - ``unnamed_by_month``: of those, the ones whose filename still gives a month
      (e.g. ``"Invoice to Taylor_October 2026.pdf"`` with no student Taylor), as
      ``(billing month, count)``. They count toward that month. The rest
      (``unnamed_without_month``) are shared across ``billing_months``.
    - ``billing_months``: months the email covers, from named attachments and the
      subject ("Invoice for August and September"); empty if unknown. Reconciliation
      checks ``invoice_attachments`` against active students x months.

    An invoice email with no invoice attachment at all has a LOW-confidence match, so it
    goes to review (forgot to attach?).
    """

    email_message_id: str = Field(min_length=1)
    sent_on: date
    invoice_attachments: int = Field(ge=0)
    unnamed_invoice_count: int = Field(ge=0)
    unnamed_by_month: tuple[tuple[date, int], ...] = ()
    billing_months: tuple[date, ...] = ()
    match: ParsedMatch

    @model_validator(mode="after")
    def _consistent(self) -> InvoiceSentEvent:
        if self.unnamed_invoice_count > self.invoice_attachments:
            raise ValueError("unnamed_invoice_count cannot exceed invoice_attachments")
        if any(m.day != 1 for m in self.billing_months):
            raise ValueError("billing_months must be first days of months")
        if list(self.billing_months) != sorted(set(self.billing_months)):
            raise ValueError("billing_months must be ascending and unique")
        months = [m for m, _ in self.unnamed_by_month]
        if months != sorted(set(months)) or any(n < 1 for _, n in self.unnamed_by_month):
            raise ValueError("unnamed_by_month must be ascending, unique, with counts >= 1")
        if not set(months) <= set(self.billing_months):
            raise ValueError("unnamed_by_month months must be in billing_months")
        if self.unnamed_without_month < 0:
            raise ValueError("unnamed_by_month cannot exceed unnamed_invoice_count")
        return self

    @property
    def unnamed_without_month(self) -> int:
        """Unnamed invoices whose filename gives no month either."""
        return self.unnamed_invoice_count - sum(n for _, n in self.unnamed_by_month)

    @property
    def months_unknown(self) -> bool:
        """Unnamed invoices with no month anywhere (filenames or subject): reconcile can
        only credit them by send date (rule 3c), so the sync puts them up for review."""
        return self.unnamed_without_month > 0 and not self.billing_months


class StaffPayment(DomainModel):
    """Evidence (from a calendar note) that a staff member was paid on a date."""

    calendar_event_id: str = Field(min_length=1)
    paid_on: date
    match: ParsedMatch


class ReviewItem(DomainModel):
    """A low-confidence match waiting for the manager's decision in the dashboard."""

    review_id: str = Field(min_length=1)
    source: SourceRef
    match: ParsedMatch
    decision: ReviewDecision = ReviewDecision.PENDING
    decided_target_id: str | None = None
    #: Same issue -> same key (e.g. the same unknown recipient address). Identical items
    #: are shown once, decided together, and an accepted / reassigned decision is
    #: remembered for future items with this key. None = a one-off incident.
    issue_key: str | None = None


# --------------------------------------------------------------------------- reconciliation


class InvoiceFinding(DomainModel):
    """Reconciliation result for one due date (docs/adr/0014).

    - ``level=STUDENT``: one student (``student_ids`` has exactly one ID), decided by
      attachments naming that student and billing month. ``expected`` is 1.
    - ``level=FAMILY``: fallback for the siblings left unresolved; ``expected`` = how many
      of them were due, ``found`` = unnamed invoice attachments in that date's window.
    """

    level: InvoiceMatchLevel
    family_id: str = Field(min_length=1, description="Household ID (docs/adr/0015)")
    scheduled_on: date
    student_ids: tuple[str, ...] = Field(min_length=1)
    expected: int = Field(ge=1)
    found: int = Field(ge=0)
    status: InvoiceStatus
    #: First send that counted: decides on time vs late.
    sent_on: date | None = None
    #: Latest send that counted (e.g. a follow-up email); shown on the dashboard.
    last_sent_on: date | None = None

    @model_validator(mode="after")
    def _student_level_is_one_student(self) -> InvoiceFinding:
        if self.level is InvoiceMatchLevel.STUDENT and len(self.student_ids) != 1:
            raise ValueError("a student-level finding must name exactly one student")
        return self

    @property
    def subject_id(self) -> str:
        """The student ID (student level) or family ID (family level)."""
        if self.level is InvoiceMatchLevel.STUDENT:
            return self.student_ids[0]
        return self.family_id

    @property
    def shortfall(self) -> int:
        """How many invoices are still missing (0 when complete or over-sent)."""
        return max(self.expected - self.found, 0)


class InvoiceEmailCheck(DomainModel):
    """Does one multi- or single-month invoice email carry every invoice it should?

    ``expected`` = for each month in ``billing_months``, the family's students who were
    active and due on the due date(s) billing that month, summed. With a constant set of
    active students that is *active students x months*: an email covering August and
    September for two siblings should carry 4 invoices.
    ``found`` = the email's invoice attachments. ``missing`` lists the
    ``(student_id, billing month)`` pairs no attachment in the email named (only
    knowable when the attachments are named).
    """

    email_message_id: str = Field(min_length=1)
    family_id: str = Field(min_length=1, description="Household ID (docs/adr/0015)")
    sent_on: date
    billing_months: tuple[date, ...] = Field(min_length=1)
    expected: int = Field(ge=0)
    found: int = Field(ge=0)
    missing: tuple[tuple[str, date], ...] = ()

    @property
    def complete(self) -> bool:
        return self.found >= self.expected and not self.missing

    @property
    def shortfall(self) -> int:
        return max(self.expected - self.found, len(self.missing), 0)


class StaffPaymentFinding(DomainModel):
    """Reconciliation result for one staff member's pay period."""

    staff_id: str
    period_start: date
    period_end: date
    due_on: date
    status: StaffPaymentStatus
    paid_on: date | None = None


# --------------------------------------------------------------------------- reminders


class ReminderRequest(DomainModel):
    """A reminder that reconciliation says is warranted, before dedupe and sending."""

    kind: ReminderKind
    subject_id: str = Field(
        min_length=1,
        description="InvoiceFinding.subject_id (student or family ID) for invoices; staff_id",
    )
    due_on: date
    #: Invoice reminders only: the students the reminder is about, and how many invoices
    #: are missing. Not part of the dedupe key.
    student_ids: tuple[str, ...] = ()
    missing: int | None = Field(default=None, ge=1)
    #: 1 = the first reminder; 2, 3, ... = repeats (``re_remind_after_days``).
    round: int = Field(default=1, ge=1)

    @property
    def base_key(self) -> str:
        """One per missed invoice / unpaid period, whatever the round."""
        return f"{self.kind.value}:{self.subject_id}:{self.due_on.isoformat()}"

    @property
    def dedupe_key(self) -> str:
        """Stable identity of this reminder: ``base_key`` for the first one, then
        ``base_key:r2``, ``:r3``... so each repeat can be sent exactly once too."""
        return self.base_key if self.round == 1 else f"{self.base_key}:r{self.round}"


class Reminder(DomainModel):
    """One reminder attempt. Every attempt is logged, including dry runs and skips."""

    dedupe_key: str = Field(min_length=1)
    kind: ReminderKind
    subject_id: str = Field(description="student, family or staff ID the reminder is about")
    due_on: date
    outcome: ReminderOutcome
    attempted_at: datetime
    message_id: str | None = None
