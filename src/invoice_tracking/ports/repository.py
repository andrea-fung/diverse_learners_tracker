"""Port for the single source of truth (docs/adr/0003).

Every connector's output is written through ``Repository`` and every reader
(reconciliation, reminders, dashboard) reads through it. The production
implementation is ``storage.sqlite_repository.SqliteRepository``; tests use
``tests.fakes.InMemoryRepository``.

Idempotency contract: every ``upsert_*`` keys records by their natural key
(``SourceRef`` or domain ID). Writing the same record twice leaves the store
unchanged and is reported as ``unchanged``.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Protocol, runtime_checkable

from invoice_tracking.domain.enums import Confidence, ReviewDecision, Source
from invoice_tracking.domain.models import (
    Invoice,
    InvoiceEmailCheck,
    InvoiceFinding,
    InvoiceSentEvent,
    ParsedMatch,
    RawEmail,
    Reminder,
    ReviewItem,
    SourceRef,
    Staff,
    StaffPayment,
    StaffPaymentFinding,
    Student,
    StudentInvoiceSent,
)

# --------------------------------------------------------------------------- evidence keys
# Each evidence row has a stable key. A review item about that row has
# ``source = review_ref_*(row)``, which is how ``accepted_only`` reads find the
# manager's decision. The sync builds review items with these same helpers.


def student_invoice_key(event: StudentInvoiceSent) -> str:
    """``<message id>:<attachment name>``: one row per named invoice attachment."""
    return f"{event.email_message_id}:{event.attachment_name}"


def invoice_email_key(event: InvoiceSentEvent) -> str:
    """``<message id>:<household | unmatched>``: one summary row per invoice email."""
    return f"{event.email_message_id}:{event.match.target_id or 'unmatched'}"


def staff_payment_key(payment: StaffPayment) -> str:
    """``<calendar event id>:<staff id | unmatched>``."""
    return f"{payment.calendar_event_id}:{payment.match.target_id or 'unmatched'}"


def review_ref_student_invoice(event: StudentInvoiceSent) -> SourceRef:
    return SourceRef(source=Source.GMAIL, source_id=f"student_invoice:{student_invoice_key(event)}")


def review_ref_invoice_email(event: InvoiceSentEvent) -> SourceRef:
    return SourceRef(source=Source.GMAIL, source_id=f"invoice_email:{invoice_email_key(event)}")


def review_ref_invoice_months(event: InvoiceSentEvent) -> SourceRef:
    """Review of an email whose invoices name no month at all (rule 3c). Separate from
    ``review_ref_invoice_email``: confirming the months doesn't decide whether the email
    counts (it is counted by send date meanwhile)."""
    return SourceRef(source=Source.GMAIL, source_id=f"invoice_months:{invoice_email_key(event)}")


def review_ref_staff_payment(payment: StaffPayment) -> SourceRef:
    return SourceRef(
        source=Source.CALENDAR, source_id=f"staff_payment:{staff_payment_key(payment)}"
    )


#: Prefixes of review items that point at an evidence row (``review_ref_*``). Only
#: these are closed automatically when their row changes.
EVIDENCE_REVIEW_PREFIXES = (
    "student_invoice:",
    "invoice_email:",
    "staff_payment:",
    "invoice_months:",
)

#: Rule ID of the "months guessed from the send date" review item (rule 3c).
MONTHS_FROM_SEND_DATE = "months_from_send_date"


#: Separates households in a decided target that counts for several families ("sent to
#: several families", answered "yes, it was meant for all of them").
MULTI_TARGET_SEP = "|"


def split_targets(match: ParsedMatch) -> list[ParsedMatch]:
    """A match whose target names several households, as one match per household."""
    if match.target_id is None or MULTI_TARGET_SEP not in match.target_id:
        return [match]
    return [
        match.model_copy(update={"target_id": target})
        for target in match.target_id.split(MULTI_TARGET_SEP)
        if target
    ]


def apply_review_decision(
    match: ParsedMatch, decision: ReviewDecision | None, decided_target_id: str | None
) -> ParsedMatch | None:
    """The match as ``accepted_only`` reads see it, or None if it doesn't count.

    - no review needed (HIGH with a target) -> unchanged;
    - ACCEPTED (and the match has a target) -> counts, as HIGH;
    - REASSIGNED -> counts for ``decided_target_id``, as HIGH;
    - PENDING, REJECTED or no review item -> doesn't count.
    """
    if not match.needs_review:
        return match
    if decision is ReviewDecision.ACCEPTED and match.target_id is not None:
        return match.model_copy(update={"confidence": Confidence.HIGH})
    if decision is ReviewDecision.REASSIGNED and decided_target_id:
        return match.model_copy(
            update={"target_id": decided_target_id, "confidence": Confidence.HIGH}
        )
    return None


@dataclass(frozen=True, slots=True)
class UpsertResult:
    """Counts from one upsert call. Re-running the same sync should give all ``unchanged``."""

    inserted: int = 0
    updated: int = 0
    unchanged: int = 0

    def __add__(self, other: UpsertResult) -> UpsertResult:
        return UpsertResult(
            inserted=self.inserted + other.inserted,
            updated=self.updated + other.updated,
            unchanged=self.unchanged + other.unchanged,
        )

    @property
    def total(self) -> int:
        return self.inserted + self.updated + self.unchanged


@runtime_checkable
class Repository(Protocol):
    """Read/write access to the local store."""

    # ---- ingestion (idempotent) ------------------------------------------------
    def upsert_students(self, students: Iterable[Student]) -> UpsertResult: ...
    def upsert_staff(self, staff: Iterable[Staff]) -> UpsertResult: ...
    def upsert_invoices(self, invoices: Iterable[Invoice]) -> UpsertResult: ...
    def upsert_student_invoices_sent(
        self, events: Iterable[StudentInvoiceSent]
    ) -> UpsertResult: ...
    def upsert_invoice_sent_events(self, events: Iterable[InvoiceSentEvent]) -> UpsertResult:
        """Also drops older summary rows of the same emails under another key (an email
        re-parsed after its household became known), so one email has one summary."""
        ...

    def upsert_staff_payments(self, payments: Iterable[StaffPayment]) -> UpsertResult: ...
    def add_review_items(self, items: Iterable[ReviewItem]) -> UpsertResult:
        """Insert new review items; never reset a decision. A SUPERSEDED item offered
        again is reopened as PENDING with the new match (counted as ``updated``)."""
        ...

    def remove_email_evidence(self, message_ids: Iterable[str]) -> int:
        """Delete the per-student and summary rows (and stored headers) of these emails
        (re-read emails that no longer parse as invoice emails). Returns how many
        evidence rows were removed."""
        ...

    def upsert_sent_emails(self, emails: Iterable[RawEmail]) -> UpsertResult:
        """Store the headers (recipients, subject, sent time, attachment filenames) of
        emails that need review, to show next to their review items. Never the body or
        attachment contents."""
        ...

    def forget_sent_emails(self, message_ids: Iterable[str]) -> None:
        """Delete stored headers of these emails (they no longer need review)."""
        ...

    def get_sent_emails(self, message_ids: Iterable[str]) -> dict[str, RawEmail]:
        """The stored headers of these emails, by message ID (missing ones left out)."""
        ...

    def list_address_notes(self) -> list[tuple[str, str]]:
        """``(household_id, address)`` noted in review to add in TutorBird, oldest first."""
        ...

    def list_resolved_email_checks(self) -> set[str]:
        """Message IDs of short emails the manager marked "Resolved"."""
        ...

    def supersede_review_items(self, review_ids: Iterable[str]) -> int:
        """Close these review items as SUPERSEDED, if still PENDING. Returns how many
        were closed. Decided items are never changed."""
        ...

    # ---- reads -----------------------------------------------------------------
    def list_students(self) -> Sequence[Student]: ...
    def list_staff(self) -> Sequence[Staff]: ...
    def list_invoices(self, since: date | None = None) -> Sequence[Invoice]: ...

    def list_student_invoices_sent(
        self, since: date | None = None, *, accepted_only: bool = True
    ) -> Sequence[StudentInvoiceSent]:
        """Per-student evidence (docs/adr/0014); ``since`` filters on ``sent_on``.
        ``accepted_only``: see ``apply_review_decision``."""
        ...

    def list_invoice_sent_events(
        self, since: date | None = None, *, accepted_only: bool = True
    ) -> Sequence[InvoiceSentEvent]:
        """``accepted_only``: HIGH-confidence matches plus matches accepted (or
        reassigned) in review, with the decided target (``apply_review_decision``)."""
        ...

    def list_staff_payments(
        self, since: date | None = None, *, accepted_only: bool = True
    ) -> Sequence[StaffPayment]: ...

    def list_review_items(
        self, decision: ReviewDecision | None = ReviewDecision.PENDING
    ) -> Sequence[ReviewItem]: ...

    # ---- reconciliation output -------------------------------------------------
    def replace_findings(
        self,
        invoice_findings: Iterable[InvoiceFinding],
        staff_findings: Iterable[StaffPaymentFinding],
        email_checks: Iterable[InvoiceEmailCheck] = (),
    ) -> None:
        """Atomically replace the current findings (and email checks) with a fresh
        reconcile result."""
        ...

    def list_invoice_findings(self) -> Sequence[InvoiceFinding]: ...
    def list_invoice_email_checks(self) -> Sequence[InvoiceEmailCheck]: ...
    def list_staff_payment_findings(self) -> Sequence[StaffPaymentFinding]: ...

    # ---- reminders -------------------------------------------------------------
    def last_sent_reminder(self, dedupe_key: str) -> Reminder | None:
        """Most recent reminder with outcome SENT for this key (dry runs don't count)."""
        ...

    def log_reminder(self, reminder: Reminder) -> None:
        """Append one reminder attempt to the log (append-only)."""
        ...

    def list_reminders(self, limit: int = 100) -> Sequence[Reminder]: ...

    # ---- metadata --------------------------------------------------------------
    def get_last_sync_at(self) -> datetime | None: ...
    def set_last_sync_at(self, when: datetime) -> None: ...


@runtime_checkable
class ReviewDecisions(Protocol):
    """The only write the dashboard is allowed: recording a review decision."""

    def decide(
        self,
        review_id: str,
        decision: ReviewDecision,
        target_id: str | None = None,
        *,
        remember: bool = True,
    ) -> None:
        """Record the manager's decision. ``target_id`` is required for REASSIGNED;
        SUPERSEDED is set only by the sync and is refused here. The decision applies to
        every pending item with the same ``issue_key``. With ``remember`` (default) an
        ACCEPTED / REASSIGNED decision is also used for future items with that key; pass
        False when the issue itself was wrong (e.g. a mistyped address)."""
        ...

    def add_address_note(self, household_id: str, address: str) -> None:
        """Note an address the manager confirmed or corrected, to add in TutorBird."""
        ...

    def resolve_email_check(self, email_message_id: str) -> None:
        """Mark a short email "Resolved": it leaves the incomplete-emails list for good."""
        ...

    def count_invoices_as_sent(self, email_message_id: str, invoices: int) -> None:
        """An email with nothing attached whose invoices were sent another way (in the
        text, a link): count it as ``invoices`` unnamed invoices. Stored with the month
        corrections, so a re-sync can't overwrite it. Raises ``ValueError`` if < 1."""
        ...

    def correct_invoice_months(self, email_message_id: str, months: Sequence[date]) -> None:
        """The months an email's month-less invoices cover, ticked by the manager
        ("months guessed from send date", decided Dec 2026). Stored apart from the
        parsed email, so a re-sync can't overwrite it, and applied when reading:
        ``list_invoice_sent_events`` returns them as the email's ``billing_months``, and
        reconcile spreads the invoices over them (rule 3b). Raises ``ValueError`` for no
        months or a date that isn't the first of a month."""
        ...
