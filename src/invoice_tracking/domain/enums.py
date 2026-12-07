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


class StaffPaymentStatus(StrEnum):
    """Status of one staff member's pay for one pay period."""

    NOT_YET_DUE = "not_yet_due"
    PAID_ON_TIME = "paid_on_time"
    PAID_LATE = "paid_late"
    OVERDUE = "overdue"


class PayPeriodKind(StrEnum):
    """How often staff are paid."""

    MONTHLY = "monthly"  # 1st to last day of the month
    SEMI_MONTHLY = "semi-monthly"  # 1st-15th and 16th to last day of the month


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
    STAFF_NOT_PAID = "staff_not_paid"


class ReminderOutcome(StrEnum):
    """What happened to a reminder attempt. Every attempt is logged."""

    DRY_RUN = "dry_run"
    SENT = "sent"
    FAILED = "failed"
    SKIPPED_DUPLICATE = "skipped_duplicate"
