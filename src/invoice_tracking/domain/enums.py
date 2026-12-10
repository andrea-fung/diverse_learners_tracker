"""Enumerations shared across layers."""

from __future__ import annotations

from enum import StrEnum


class Source(StrEnum):
    """Where a record came from. Part of every record's natural key."""

    TUTORBIRD_ZAPIER_TABLES = "tutorbird_zapier_tables"
    TUTORBIRD_SHEETS = "tutorbird_sheets"
    TUTORBIRD_MCP = "tutorbird_mcp"
    GMAIL = "gmail"
    CALENDAR = "calendar"
    CONFIG = "config"
    MANUAL_REVIEW = "manual_review"


class Confidence(StrEnum):
    """Bucketed confidence of a fuzzy match (thresholds in config/matching_rules.yaml)."""

    HIGH = "high"  # auto-accepted
    MEDIUM = "medium"  # stored but needs review
    LOW = "low"  # not accepted, needs review


class InvoiceStatus(StrEnum):
    """Status of one scheduled invoice send."""

    #: Not sent yet, but still within the grace period (``reminder_delay_days``) after
    #: the due date: no reminder yet. Was "not yet due" before Dec 2026.
    DUE = "due"
    SENT_ON_TIME = "sent_on_time"
    SENT_LATE = "sent_late"
    OVERDUE = "overdue"


class InvoiceMatchLevel(StrEnum):
    """How an invoice finding was decided (docs/adr/0014)."""

    STUDENT = "student"  # an attachment named this student and billing month
    FAMILY = "family"  # fallback: unnamed attachments counted against the family


class BillingMonth(StrEnum):
    """Which month an invoice due on a given date bills for."""

    PREVIOUS = "previous"  # due Nov 1 -> the October invoice
    SAME = "same"  # due Nov 1 -> the November invoice


class FamilyPaymentStatus(StrEnum):
    """Whether a family's invoices for one billing month are paid (PAYMENTS.md 6.3)."""

    PAID = "paid"
    PARTLY_PAID = "partly_paid"
    UNPAID = "unpaid"


class LessonStatus(StrEnum):
    """What the tracker can tell about one lesson from the calendar
    (docs/PAYMENTS.md section 5.3)."""

    #: One staff member taught it: counts toward their pay.
    STAFF = "staff"
    #: The owner taught it: not paid through the tracker.
    OWNER = "owner"
    #: The title names nobody in ``staff.yaml`` (or several): "Which staff member
    #: taught this?".
    STAFF_UNKNOWN = "staff_unknown"
    #: The title names no teacher (the old ``(Lesson)`` format): same question.
    NO_STAFF = "no_staff"
    #: Marked ``(Absent)``: not counted toward pay (decision pending, 9 Dec 2026).
    ABSENT = "absent"

    @property
    def needs_review(self) -> bool:
        return self in (LessonStatus.STAFF_UNKNOWN, LessonStatus.NO_STAFF)


class ReviewDecision(StrEnum):
    """Manager's decision on a low-confidence match."""

    PENDING = "pending"
    ACCEPTED = "accepted"
    REJECTED = "rejected"
    REASSIGNED = "reassigned"
    #: Closed by the sync, not the manager: the row it was about became confident or
    #: was replaced, so there is nothing left to decide. Reopens if the row becomes
    #: uncertain again.
    SUPERSEDED = "superseded"


class ReminderKind(StrEnum):
    """Kinds of reminder emails."""

    INVOICE_NOT_SENT = "invoice_not_sent"
    #: No longer raised (staff pay is a balance, 10 Dec 2026); kept for logged reminders.
    STAFF_NOT_PAID = "staff_not_paid"


class ReminderOutcome(StrEnum):
    """What happened to a reminder attempt. Every attempt is logged."""

    DRY_RUN = "dry_run"
    SENT = "sent"
    FAILED = "failed"
    SKIPPED_DUPLICATE = "skipped_duplicate"
