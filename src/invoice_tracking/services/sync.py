"""Sync: pull every source into the store. Safe to re-run (idempotent upserts).

Order of a sync run:
1. staff roster (config) -> ``upsert_staff``
2. TutorBird students and invoices -> ``upsert_*`` (family payments are not tracked)

   TODO(task: tutorbird): after students, run ``near_duplicate_emails`` over every
   ``family_email`` and add a review item per pair ("these two family emails look like
   the same address mistyped; siblings with them are treated as separate families").
   A typo silently splits a household (docs/adr/0015). Needs a review kind that isn't
   a ``ParsedMatch``, and the item must name the students or households, never log the
   addresses. The manager fixes the address in TutorBird (and the Zapier Table); the
   item clears on the next sync once the pair no longer appears.
3. sent emails since the last sync (minus an overlap window) -> ``EmailInvoiceParser``
   -> confident matches ``upsert_student_invoices_sent`` (attachments naming a student)
   and ``upsert_invoice_sent_events`` (family fallback), the rest ``add_review_items``.
   Store *every* parsed row (confident or not), and give each review item
   ``source = review_ref_*(row)`` from ``ports.repository``: that is how reads find the
   manager's decision (accepted / reassigned rows count, the rest don't). An invoice
   email whose unnamed invoices name no month at all also gets a "months guessed from
   the send date" review item (``review_ref_invoice_months``, rule 3c); it doesn't stop
   the email from counting.
4. calendar events in the same window -> ``CalendarPaymentParser`` -> same split.
   **Skipped** (not failed) when the calendar is not configured: no calendar source,
   no calendar parser, or no calendar names. It is listed in ``SyncReport.skipped``.
5. close stale review items: a PENDING item whose evidence row is now confident, or
   no longer exists (replaced when an email was re-parsed), is marked SUPERSEDED: there
   is nothing left to decide. Decided items are never touched. Runs only if the email
   and calendar steps didn't fail (their rows are complete).
6. fill in missing email details: a pending review item whose email is older than the
   re-read window (e.g. read before headers were kept) gets its email fetched by ID,
   headers and attachment filenames only.
7. ``set_last_sync_at(now)``. Only after every configured step succeeds.

The window is ``last_sync_at - overlap`` (7 days), or ``first_sync_lookback`` (120
days) before now on the first run. A failure in one source is logged (without personal
data) and reported, and the remaining sources still run. If loading students fails,
emails are parsed against the students stored by earlier syncs. ``last_sync_at`` is
only advanced when nothing failed; a skipped step doesn't block it.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from invoice_tracking.domain.enums import Confidence
from invoice_tracking.domain.households import HouseholdIndex
from invoice_tracking.domain.models import (
    InvoiceSentEvent,
    ParsedMatch,
    RawEmail,
    ReviewItem,
    SourceRef,
    Staff,
    StaffPayment,
    StudentInvoiceSent,
)
from invoice_tracking.logging_config import get_logger
from invoice_tracking.parsers.calendar_parser import CalendarPaymentParser
from invoice_tracking.parsers.email_parser import (
    RECIPIENT_NOT_ON_FILE,
    RECIPIENT_SEVERAL_FAMILIES,
    EmailInvoiceParser,
    ParsedInvoiceEmail,
)
from invoice_tracking.ports import (
    CalendarSource,
    Clock,
    EmailReader,
    Repository,
    TutorBirdSource,
    UpsertResult,
)
from invoice_tracking.ports.repository import (
    EVIDENCE_REVIEW_PREFIXES,
    MONTHS_FROM_SEND_DATE,
    review_ref_invoice_email,
    review_ref_invoice_months,
    review_ref_staff_payment,
    review_ref_student_invoice,
)

log = get_logger(__name__)

#: Re-read this much history on every sync, so late-arriving data is never missed.
DEFAULT_OVERLAP = timedelta(days=7)
#: How far back the first sync reads (no ``last_sync_at`` yet): the reconcile lookback.
DEFAULT_FIRST_SYNC_LOOKBACK = timedelta(days=120)
#: Review items about an email (their source ID starts with the kind, then the email ID).
EMAIL_REVIEW_PREFIXES = ("student_invoice:", "invoice_email:", "invoice_months:")
#: Reason recorded in ``SyncReport.skipped`` for a source that isn't set up.
NOT_CONFIGURED = "not configured"
#: Error types whose message is written for the user and never holds record values;
#: any other error is reported by its type name only (it might contain personal data).
_SAFE_MESSAGE_ERRORS = ("TutorBirdSourceError", "GmailAuthError", "PermissionError")


@dataclass(slots=True)
class SyncReport:
    """Counts per stage (no personal data), shown by the CLI and logged."""

    results: dict[str, UpsertResult] = field(default_factory=dict)
    review_items_added: int = 0
    review_items_closed: int = 0
    errors: dict[str, str] = field(default_factory=dict)
    skipped: dict[str, str] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        """True if no configured step failed (skipped steps don't count)."""
        return not self.errors


class SyncService:
    """Orchestrates connectors -> parsers -> repository.

    Inputs (all ports): a TutorBird source, an email reader, an optional calendar
    source and parser (``None`` = not configured, skipped), the repository, the email
    parser, the staff roster, calendar names and a clock.
    Output: ``SyncReport``.
    """

    def __init__(
        self,
        *,
        tutorbird: TutorBirdSource,
        email_reader: EmailReader,
        calendar: CalendarSource | None,
        repository: Repository,
        email_parser: EmailInvoiceParser,
        calendar_parser: CalendarPaymentParser | None,
        staff_roster: Sequence[Staff],
        calendar_names: Sequence[str],
        clock: Clock,
        overlap: timedelta = DEFAULT_OVERLAP,
        first_sync_lookback: timedelta = DEFAULT_FIRST_SYNC_LOOKBACK,
    ) -> None:
        self._tutorbird = tutorbird
        self._email_reader = email_reader
        self._calendar = calendar
        self._repo = repository
        self._email_parser = email_parser
        self._calendar_parser = calendar_parser
        self._staff_roster = staff_roster
        self._calendar_names = calendar_names
        self._clock = clock
        self._overlap = overlap
        self._first_sync_lookback = first_sync_lookback

    @property
    def calendar_configured(self) -> bool:
        return bool(self._calendar and self._calendar_parser and self._calendar_names)

    def run(self) -> SyncReport:
        """Run every stage in order and return the report."""
        report = SyncReport()
        now = self._clock.now()
        last = self._repo.get_last_sync_at()
        since = last - self._overlap if last else now - self._first_sync_lookback

        self._stage(report, "staff", lambda: self._staff_stage(report))
        self._stage(report, "tutorbird", lambda: self._tutorbird_stage(report))
        self._stage(report, "email", lambda: self._email_stage(report, since))
        if self.calendar_configured:
            self._stage(report, "calendar", lambda: self._calendar_stage(report, since, now))
        else:
            report.skipped["calendar"] = NOT_CONFIGURED
        if not {"email", "calendar"} & set(report.errors):
            self._stage(report, "review_cleanup", lambda: self._close_stale_reviews(report))
        if "email" not in report.errors:  # after the cleanup: only items still pending
            self._stage(report, "email_details", self._fill_missing_email_details)

        if report.ok:
            self._repo.set_last_sync_at(now)
        log.info(
            "sync.finished",
            ok=report.ok,
            stages=sorted(report.results),
            review_items_added=report.review_items_added,
            review_items_closed=report.review_items_closed,
            errors=sorted(report.errors),
            skipped=sorted(report.skipped),
        )
        return report

    # ---- stages ----------------------------------------------------------------
    def _stage(self, report: SyncReport, name: str, body: Callable[[], object]) -> None:
        """Run one stage; record a failure without stopping the others."""
        try:
            body()
        except Exception as exc:
            kind = type(exc).__name__
            report.errors[name] = f"{kind}: {exc}" if kind in _SAFE_MESSAGE_ERRORS else kind
            log.warning("sync.stage_failed", stage=name, error=kind)

    def _staff_stage(self, report: SyncReport) -> None:
        report.results["staff"] = self._repo.upsert_staff(self._staff_roster)

    def _tutorbird_stage(self, report: SyncReport) -> None:
        report.results["students"] = self._repo.upsert_students(self._tutorbird.fetch_students())
        report.results["invoices"] = self._repo.upsert_invoices(self._tutorbird.fetch_invoices())

    def _email_stage(self, report: SyncReport, since: datetime) -> None:
        students = self._repo.list_students()  # this sync's, or earlier ones' if it failed
        households = HouseholdIndex.build(students)
        named: list[StudentInvoiceSent] = []
        summaries: list[InvoiceSentEvent] = []
        not_invoices: list[str] = []
        to_review: list[RawEmail] = []
        settled: list[str] = []
        for email in self._email_reader.list_sent_messages(since):
            parsed = self._email_parser.parse(email, students, households)
            named.extend(parsed.students)
            summaries.extend(parsed.family)
            if parsed.is_empty:
                not_invoices.append(email.message_id)
            elif _needs_review(parsed):
                to_review.append(email)  # headers only, shown next to its review items
            else:
                settled.append(email.message_id)
        # A re-read email that no longer parses as an invoice email (e.g. after a rule
        # change) loses its old rows; the review cleanup then closes its review items.
        self._repo.remove_email_evidence(not_invoices)
        # Keep headers only for emails that need review (decided Dec 2026); drop them
        # once a re-read email no longer does.
        self._repo.upsert_sent_emails(to_review)
        self._repo.forget_sent_emails(settled)
        report.results["student_invoices_sent"] = self._repo.upsert_student_invoices_sent(named)
        report.results["invoice_sent_events"] = self._repo.upsert_invoice_sent_events(summaries)
        self._add_reviews(
            report,
            [
                (
                    review_ref_student_invoice(e),
                    e.match,
                    _student_issue_key(
                        e.match, self._email_parser.attachment_student_name(e.attachment_name)
                    ),
                )
                for e in named
            ]
            + [
                (review_ref_invoice_email(e), e.match, _recipient_issue_key(e.match))
                for e in summaries
            ]
            + [
                (review_ref_invoice_months(e), _months_review(e), None)  # one-off per email
                for e in summaries
                if _needs_months_review(e)
            ],
        )

    def _calendar_stage(self, report: SyncReport, since: datetime, now: datetime) -> None:
        if self._calendar is None or self._calendar_parser is None:  # checked by run()
            return
        payments: list[StaffPayment] = []
        for event in self._calendar.list_events(since, now, self._calendar_names):
            payments.extend(self._calendar_parser.parse(event, self._staff_roster))
        report.results["staff_payments"] = self._repo.upsert_staff_payments(payments)
        self._add_reviews(
            report,
            [(review_ref_staff_payment(p), p.match, _staff_issue_key(p.match)) for p in payments],
        )

    def _fill_missing_email_details(self) -> None:
        """Pending email review items whose email is older than the re-read window may
        have no stored headers (e.g. read before headers were kept): fetch just those
        emails by ID (headers and attachment filenames only) and store them."""
        wanted = {
            item.source.source_id.split(":", 2)[1]
            for item in self._repo.list_review_items()  # pending only
            if item.source.source_id.startswith(EMAIL_REVIEW_PREFIXES)
        }
        missing = wanted - set(self._repo.get_sent_emails(wanted))
        if missing:
            self._repo.upsert_sent_emails(self._email_reader.get_messages(sorted(missing)))

    def _close_stale_reviews(self, report: SyncReport) -> None:
        """Supersede PENDING evidence review items whose row no longer needs review."""
        still_open = {
            review_ref_student_invoice(e)
            for e in self._repo.list_student_invoices_sent(accepted_only=False)
            if e.match.needs_review
        }
        still_open |= {
            review_ref_invoice_email(e)
            for e in self._repo.list_invoice_sent_events(accepted_only=False)
            if e.match.needs_review
        }
        still_open |= {
            review_ref_invoice_months(e)
            for e in self._repo.list_invoice_sent_events(accepted_only=False)
            if _needs_months_review(e)
        }
        still_open |= {
            review_ref_staff_payment(p)
            for p in self._repo.list_staff_payments(accepted_only=False)
            if p.match.needs_review
        }
        stale = [
            item.review_id
            for item in self._repo.list_review_items()  # PENDING only
            if item.source.source_id.startswith(EVIDENCE_REVIEW_PREFIXES)
            and item.source not in still_open
        ]
        report.review_items_closed += self._repo.supersede_review_items(stale)

    def _add_reviews(
        self,
        report: SyncReport,
        candidates: Sequence[tuple[SourceRef, ParsedMatch, str | None]],
    ) -> None:
        """One review item per row that needs a decision, linked to the row's key. The
        issue key groups identical issues (see ``_*_issue_key``); an issue already
        accepted or reassigned arrives decided (``Repository.add_review_items``)."""
        items = [
            ReviewItem(
                review_id=f"{ref.source.value}:{ref.source_id}",
                source=ref,
                match=match,
                issue_key=issue_key,
            )
            for ref, match, issue_key in candidates
            if match.needs_review
        ]
        report.review_items_added += self._repo.add_review_items(items).inserted


def _needs_months_review(event: InvoiceSentEvent) -> bool:
    """Rule 3c: unnamed invoices with no month anywhere, in an email to a known
    household (an unknown household is already under review for its recipient)."""
    return event.months_unknown and event.match.target_id is not None


def _months_review(event: InvoiceSentEvent) -> ParsedMatch:
    """The review item's match: the email's household, flagged for review."""
    return event.match.model_copy(
        update={"confidence": Confidence.MEDIUM, "rule_id": MONTHS_FROM_SEND_DATE}
    )


# ---- issue keys: identical issues get the same key (shown once, decided together, and
# an accepted / reassigned answer is remembered for future items with that key).


def _words(text: str) -> str:
    return " ".join(text.lower().split())


def _recipient_issue_key(match: ParsedMatch) -> str | None:
    """Same unknown recipient address(es): e.g. every email to a parent whose address
    isn't in the students Table. Other email issues (nothing attached) are one-offs."""
    if match.rule_id not in (RECIPIENT_NOT_ON_FILE, RECIPIENT_SEVERAL_FAMILIES):
        return None
    addresses = sorted({_words(a) for a in match.source_text.split(",") if "@" in a})
    return f"email:{match.rule_id}:{','.join(addresses)}" if addresses else None


def _student_issue_key(match: ParsedMatch, student_name: str | None) -> str | None:
    """Same student name in the attachment, sent to review for the same reason (e.g.
    "Jordon" every month, or a student from another household)."""
    if not student_name:
        return None
    return f"student:{match.rule_id}:{_words(student_name)}"


def _staff_issue_key(match: ParsedMatch) -> str | None:
    """Same calendar note text (e.g. "paid Mo")."""
    text = _words(match.source_text)
    return f"staff:{match.rule_id}:{text}" if text else None


def _needs_review(parsed: ParsedInvoiceEmail) -> bool:
    """True if any row from this email goes to the review queue."""
    return any(e.match.needs_review for e in parsed.students) or any(
        e.match.needs_review or _needs_months_review(e) for e in parsed.family
    )
