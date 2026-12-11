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
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from invoice_tracking.domain.enums import (
    Confidence,
    FamilyPaymentStatus,
    InvoiceMatchLevel,
    InvoiceStatus,
    LessonStatus,
    ReminderKind,
    ReminderOutcome,
    ReviewDecision,
    Source,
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
    """A staff member, from config/staff.yaml (TutorBird has no staff export).

    ``hourly_wage`` is for the planned staff payment checks (docs/PAYMENTS.md section
    5.3): what a staff member is owed for a pay period is the hours of the lessons whose
    calendar title names them (``name`` or an alias) times their wage. The wage stays in
    the config file only: the database keeps the ID, name and aliases.
    """

    staff_id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    aliases: tuple[str, ...] = ()
    #: Pay per hour taught, in the business currency (``rules.yaml`` ``currency``).
    hourly_wage: Decimal | None = Field(default=None, ge=0, max_digits=8, decimal_places=2)
    #: Other names the bank's confirmation may use for them (e.g. a legal name); their
    #: ``name`` always counts (docs/PAYMENTS.md section 5.1). Config only.
    payee_names: tuple[str, ...] = ()
    #: No longer works here (docs/OPERATIONS_TAB.md section 3.3). Kept in the roster so
    #: their past lessons and payments still match them; the Operations tab only hides
    #: them under "Show former staff". Config only.
    has_left: bool = False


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
    #: The first day of the period it bills ("Start date"): its billing month.
    period_start: date | None = None
    amount_cents: int = Field(ge=0)
    currency: str = Field(pattern=r"^[A-Z]{3}$")
    void: bool = False
    source: SourceRef


# --------------------------------------------------------------------------- raw inputs


class RawEmail(DomainModel):
    """An email as returned by an EmailReader, before parsing.

    Headers and attachment filenames only: the body is never read (decided Dec 2026),
    so no message text is fetched or stored.

    Sent invoice emails fill ``to`` and ``subject``. Received payment emails
    (``EmailReader.list_payment_emails``, docs/PAYMENTS.md section 3.2) also fill the
    sender fields and Interac's two headers; for them ``sent_at`` is when the email
    arrived (the deposit date). Sender names and addresses are personal: never log them.
    """

    message_id: str = Field(min_length=1)
    thread_id: str | None = None
    sent_at: datetime
    to: tuple[str, ...] = ()
    subject: str = ""
    attachment_names: tuple[str, ...] = Field(
        default=(), description="Attachment filenames only; contents are never downloaded"
    )
    sender_name: str = Field(default="", description="From display name (payment emails only)")
    sender_address: str = Field(default="", description="From address (payment emails only)")
    reply_to: tuple[str, ...] = Field(
        default=(), description="Reply-To addresses (payment emails only)"
    )
    payment_key: str | None = Field(
        default=None, description="Interac X-PaymentKey: one per transfer (payment emails only)"
    )
    message_type: str | None = Field(
        default=None, description="Interac X-MessageType, a cross-check only (payment emails)"
    )


class RawCalendarEvent(DomainModel):
    """A calendar event as returned by a CalendarSource, before parsing."""

    event_id: str = Field(min_length=1)
    calendar_name: str
    starts_at: datetime
    ends_at: datetime
    title: str = ""
    notes: str | None = None
    all_day: bool = False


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


#: ``LessonRecord.match.target_id`` for a lesson the owner taught.
OWNER_TARGET = "owner"


class LessonRecord(DomainModel):
    """A lesson from the TutorBird calendar, as stored (docs/PAYMENTS.md section 5.3).

    ``match.target_id`` is the staff ID of who taught it, ``OWNER_TARGET`` for the owner,
    or None while unknown. ``match.source_text`` is the teacher's name from the title;
    for a lesson that needs review it's the whole title instead, so the manager can tell
    which lesson it is (it names the student: personal data, never logged).
    """

    event_id: str = Field(min_length=1)
    starts_at: datetime
    minutes: int = Field(ge=0)
    status: LessonStatus
    group: bool = False
    match: ParsedMatch
    #: The students taught: the title's name, or for a group the names in the notes
    #: (personal data). Used to find the lesson's attendance.
    students: tuple[str, ...] = ()

    @property
    def needs_review(self) -> bool:
        return self.status.needs_review

    @property
    def counts_toward_pay(self) -> bool:
        """Taught by a staff member (absent and owner lessons don't count)."""
        return self.status is LessonStatus.STAFF and self.match.target_id is not None


class StaffPayment(DomainModel):
    """A bank confirmation that a staff member was paid (docs/PAYMENTS.md section 5).

    From a Beem "Your $X transfer to NAME has been successfully deposited" email.
    ``paid_on`` is the deposit date (the email's local date). ``match.target_id`` is the
    staff ID; ``match.source_text`` is the email subject (names the staff member).
    ``payment_key`` is Interac's X-PaymentKey (one per transfer), if present.
    """

    email_message_id: str = Field(min_length=1)
    payment_key: str | None = None
    paid_on: date
    amount_cents: int = Field(ge=0)
    match: ParsedMatch


#: ``FamilyPayment.match.target_id`` decided in review as "not a family payment".
NOT_A_FAMILY_TARGET = "not_a_family"


class FamilyPayment(DomainModel):
    """An Interac e-transfer a family sent (docs/PAYMENTS.md section 6).

    From a "You've received $X from NAME and it has been automatically deposited" or a
    "NAME sent you $X. Claim your deposit" email. ``paid_on`` is the email's local date.
    ``payer_name`` is the From display name (personal data, never logged).
    ``match.target_id`` is the household ID (docs/adr/0015), or None while unknown;
    ``match.source_text`` is the email subject. ``candidates`` are the households the
    payer's name matched when it matched several (the review drop-down lists only those).
    """

    email_message_id: str = Field(min_length=1)
    payment_key: str | None = None
    paid_on: date
    amount_cents: int = Field(ge=0)
    payer_name: str = ""
    candidates: tuple[str, ...] = ()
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


class UnsentNote(DomainModel):
    """A note from the Operations tab's notepad not sent to the developer yet
    (docs/OPERATIONS_TAB.md section 5.4). Kept only until Gmail accepts it."""

    note_id: str = Field(min_length=1)
    written_at: datetime
    text: str = Field(min_length=1)
    #: Why the last attempt failed, in plain words; None before the first attempt ends.
    last_error: str | None = None


class CashPayment(DomainModel):
    """A cash/cheque family's month marked **Paid** in the Review queue
    (docs/PAYMENTS.md section 8): paid in full, with no amount and no method."""

    household_id: str = Field(min_length=1)
    billing_month: date
    #: The day the manager clicked **Paid**.
    marked_on: date

    @field_validator("billing_month")
    @classmethod
    def _first_of_month(cls, value: date) -> date:
        if value.day != 1:
            raise ValueError("billing_month must be the first of a month")
        return value


class FamilyPaymentFinding(DomainModel):
    """Whether one household's TutorBird invoices for one billing month are paid
    (docs/PAYMENTS.md section 6.3). Payments pay invoices oldest month first, by
    amount; ``credit_cents`` (on the newest month) is what's left over."""

    family_id: str = Field(min_length=1, description="Household ID (docs/adr/0015)")
    billing_month: date
    invoices: int = Field(ge=1)
    invoiced_cents: int = Field(ge=0)
    paid_cents: int = Field(ge=0)
    credit_cents: int = Field(default=0, ge=0)
    status: FamilyPaymentStatus
    paid_dates: tuple[date, ...] = ()


class StaffWeek(DomainModel):
    """One staff member's lessons in one week (Monday to Sunday): what they're worth
    (None without a wage) and how much of that is still unpaid."""

    week_start: date  # a Monday
    minutes: int = Field(ge=0)
    owed_cents: int | None = Field(default=None, ge=0)
    unpaid_cents: int = Field(default=0, ge=0)

    @property
    def paid(self) -> bool:
        """Every lesson that week is paid (unknown without a wage: not paid)."""
        return self.owed_cents is not None and self.unpaid_cents == 0


class StaffBalance(DomainModel):
    """One staff member's pay, as a running balance (docs/PAYMENTS.md section 5;
    decided 10 Dec 2026, replacing pay periods).

    Every lesson they taught adds what it's worth (minutes x hourly wage); every payment
    to them pays off the oldest unpaid lessons first. ``owed_cents``: all their lessons
    (None when no wage is set). ``paid_cents``: all payments to them. ``weeks``: the
    weeks they taught, oldest first, each with what's still unpaid.
    """

    staff_id: str
    minutes: int = Field(default=0, ge=0)
    owed_cents: int | None = Field(default=None, ge=0)
    paid_cents: int = Field(default=0, ge=0)
    last_paid_on: date | None = None
    weeks: tuple[StaffWeek, ...] = ()

    @property
    def unpaid_cents(self) -> int:
        """What the lessons still unpaid are worth."""
        return sum(w.unpaid_cents for w in self.weeks)

    @property
    def balance_cents(self) -> int | None:
        """Still owed (positive) or paid ahead (negative, credit); None without a wage."""
        return None if self.owed_cents is None else self.owed_cents - self.paid_cents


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


class Attendance(DomainModel):
    """One student's attendance at one lesson, from TutorBird's attendance Zap
    (Zapier Table ``Tutorbird_attendance``).

    ``event_on`` is the lesson date as written; ``event_at`` the time too, when the
    value had one with a timezone. ``attendance`` is TutorBird's text, e.g.
    "Present", "Absent", "Absent, notice given" or "Unrecorded".
    """

    event_id: str | None = Field(default=None, description="TutorBird's lesson ID (evt_...)")
    student_id: str = Field(min_length=1)
    family_id: str | None = None
    event_on: date
    event_at: datetime | None = None
    attendance: str = ""

    @property
    def key(self) -> str:
        """One row per student and lesson (the latest record wins)."""
        return f"{self.event_id or self.event_on.isoformat()}:{self.student_id}"

    @property
    def notice_given(self) -> bool:
        """Absent with notice: the lesson isn't billable (decided 9 Dec 2026)."""
        words = " ".join(
            "".join(c if c.isalnum() else " " for c in self.attendance.lower()).split()
        )
        return "absent notice given" in words

    @property
    def lesson_days(self) -> frozenset[date]:
        """The dates the lesson may be on: as written, and in local time (they differ
        when a UTC time crosses midnight)."""
        days = {self.event_on}
        if self.event_at is not None and self.event_at.tzinfo is not None:
            days.add(self.event_at.astimezone().date())
        return frozenset(days)
