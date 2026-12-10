"""Sync: pull every source into the store. Safe to re-run (idempotent upserts).

Order of a sync run:
1. staff roster (config) -> ``upsert_staff``
2. TutorBird students and invoices -> ``upsert_*``; attendance (optional Table) ->
   ``replace_attendance``, its own step so a missing or broken attendance Table doesn't
   stop students and invoices. Reconcile uses it for absent lessons.
2b. families with no parent name (neither "Parent" nor Parent Contact 1, on any active
   student's household): a "Parent name missing" review item each, from the stored
   students (so it runs even if TutorBird failed). A pending one whose family now has a
   name, or no active student, is closed as SUPERSEDED. "No parent to add" (rejected)
   is never asked again for that family.

2c. family emails that look mistyped (built 10 Dec 2026, docs/adr/0015):
   ``near_duplicate_emails`` over the active students' ``family_email`` -> a "Family
   email may be mistyped" review item per pair (``review_ref_email_typo``: its ID is a
   hash, never the addresses). A typo silently splits a household. The manager fixes
   the address in TutorBird (and the Zapier Table), and the pending item closes on the
   next sync once the pair no longer appears; "Not a typo" (rejected) is never asked
   again for that pair.
3. sent emails since the last sync (minus an overlap window) -> ``EmailInvoiceParser``
   -> confident matches ``upsert_student_invoices_sent`` (attachments naming a student)
   and ``upsert_invoice_sent_events`` (family fallback), the rest ``add_review_items``.
   Store *every* parsed row (confident or not), and give each review item
   ``source = review_ref_*(row)`` from ``ports.repository``: that is how reads find the
   manager's decision (accepted / reassigned rows count, the rest don't). An invoice
   email whose unnamed invoices name no month gets a months question
   (``review_ref_invoice_months``): "months guessed from the send date" when no month
   is known at all (rule 3c), "months taken from the email" when the months come from
   the subject or the other invoices' names (rule 3b, 10 Dec 2026). Asked once per
   email, also for emails stored before this sync, never for one already answered;
   it doesn't stop the email from counting.
3b. received payment emails since the last sync (minus the overlap), when
   ``matching_rules.yaml`` has a ``payments`` block (docs/PAYMENTS.md sections 3-5):
   ``list_payment_emails(payments.query)`` -> ``PaymentEmailParser``. Bank confirmations
   of staff pay -> ``upsert_staff_payments``; one whose payee isn't in ``staff.yaml``
   gets a "Staff payment" review item (remembered per payee name). Family e-transfers
   -> ``upsert_family_payments``, the family found by Reply-To or the payer's name
   (section 6.1); one whose payer matches no family, or several, gets a "Payer not on
   file" / "Payer matches several families" review item (remembered per payer name,
   "not a family" included). A transfer already stored under another email (same
   X-PaymentKey) is skipped. Other Interac emails are only counted
   (``SyncReport.payment_emails``). **Skipped** when there's no ``payments`` block.
   Its window is its own: from when payments were last read (minus the overlap), or
   ``first_sync_lookback`` the first time, even on a database that has synced before
   (one made before payments were read gets their history once).
4. lessons from the calendar (docs/PAYMENTS.md section 5.3): every event in the last
   ``first_sync_lookback`` (not just since the last sync, so a lesson deleted or retitled
   in the calendar is caught; EventKit reads a local copy, so this is cheap) ->
   ``place_lesson`` (the teacher named in the title) -> ``replace_lessons``. A lesson
   naming someone not in ``staff.yaml``, or no teacher, gets a "Which staff member
   taught this?" review item (one per lesson, not remembered). **Skipped** (not failed)
   when the calendar is not configured: no calendar source or no calendar names.
5. close stale review items: a PENDING item whose evidence row is now confident, or
   no longer exists (replaced when an email was re-parsed), is marked SUPERSEDED: there
   is nothing left to decide. Decided items are never touched. Runs only if the email
   and calendar steps didn't fail (their rows are complete).
6. fill in missing email details: a pending review item whose email is older than the
   re-read window (e.g. read before headers were kept) gets its email fetched by ID,
   headers and attachment filenames only.
7. ``set_last_sync_at(now)``. Only after every configured step succeeds, except the
   calendar and payments: they don't depend on ``last_sync_at`` (the calendar re-reads
   its whole window, payments keep their own), so their failure (e.g. no calendar
   access yet) is reported but doesn't make the next sync re-read old email.

The window is ``last_sync_at - overlap`` (7 days), or ``first_sync_lookback`` before now
on the first run (the CLI sets it to ``reconciliation.lookback_days`` plus
``invoices.early_days``; 120 days when not set). A failure in one source is logged (without personal
data) and reported, and the remaining sources still run. If loading students fails,
emails are parsed against the students stored by earlier syncs. ``last_sync_at`` is
only advanced when nothing but the calendar or payments failed; a skipped step doesn't block it.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from invoice_tracking.domain.enums import Confidence
from invoice_tracking.domain.households import (
    HouseholdIndex,
    households_missing_parent_name,
    near_duplicate_emails,
)
from invoice_tracking.domain.lessons import StaffDirectory, lesson_record, place_lesson
from invoice_tracking.domain.models import (
    FamilyPayment,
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
from invoice_tracking.matching.rules import PaymentEmailRules
from invoice_tracking.parsers.email_parser import (
    RECIPIENT_NOT_ON_FILE,
    RECIPIENT_SEVERAL_FAMILIES,
    EmailInvoiceParser,
    ParsedInvoiceEmail,
)
from invoice_tracking.parsers.payment_parser import (
    PaymentEmailKind,
    PaymentEmailParser,
    payee_issue_key,
    payer_issue_key,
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
    EMAIL_TYPO,
    EVIDENCE_REVIEW_PREFIXES,
    MONTHS_FROM_EMAIL,
    MONTHS_FROM_SEND_DATE,
    PARENT_NAME_MISSING,
    review_ref_email_typo,
    review_ref_family_payment,
    review_ref_invoice_email,
    review_ref_invoice_months,
    review_ref_lesson,
    review_ref_parent_name,
    review_ref_staff_payment,
    review_ref_student_invoice,
)

log = get_logger(__name__)

#: Re-read this much history on every sync, so late-arriving data is never missed.
DEFAULT_OVERLAP = timedelta(days=7)
#: How far back the first sync reads (no ``last_sync_at`` yet) when the caller doesn't say.
#: The CLI passes the reconcile lookback instead (``reconciliation.lookback_days``).
DEFAULT_FIRST_SYNC_LOOKBACK = timedelta(days=120)
#: Review items about an email (their source ID starts with the kind, then the email ID).
EMAIL_REVIEW_PREFIXES = ("student_invoice:", "invoice_email:", "invoice_months:")
#: Reason recorded in ``SyncReport.skipped`` for a source that isn't set up.
NOT_CONFIGURED = "not configured"
#: Error types whose message is written for the user and never holds record values;
#: any other error is reported by its type name only (it might contain personal data).
_SAFE_MESSAGE_ERRORS = (
    "TutorBirdSourceError",
    "GmailAuthError",
    "PermissionError",
    "CalendarNotFoundError",
)
#: Stages whose failure doesn't hold back ``last_sync_at`` (they don't read from it).
_INDEPENDENT_STAGES = frozenset({"calendar", "payments"})


@dataclass(slots=True)
class SyncReport:
    """Counts per stage (no personal data), shown by the CLI and logged."""

    results: dict[str, UpsertResult] = field(default_factory=dict)
    review_items_added: int = 0
    review_items_closed: int = 0
    #: Parent names typed in review that a TutorBird parent contact replaced.
    parent_names_replaced: int = 0
    errors: dict[str, str] = field(default_factory=dict)
    skipped: dict[str, str] = field(default_factory=dict)
    #: Received Interac emails read, by kind (staff / family / neither).
    payment_emails: dict[str, int] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        """True if no configured step failed (skipped steps don't count)."""
        return not self.errors


class SyncService:
    """Orchestrates connectors -> parsers -> repository.

    Inputs (all ports): a TutorBird source, an email reader, an optional calendar
    source (``None`` = not configured, skipped), the repository, the email parser, the
    staff roster and the owner's names (``staff.yaml``), calendar names and a clock.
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
        staff_roster: Sequence[Staff],
        owner_names: Sequence[str] = (),
        payment_rules: PaymentEmailRules | None = None,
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
        self._staff_roster = staff_roster
        self._owner_names = owner_names
        self._payment_rules = payment_rules
        self._calendar_names = calendar_names
        self._clock = clock
        self._overlap = overlap
        self._first_sync_lookback = first_sync_lookback

    @property
    def calendar_configured(self) -> bool:
        return bool(self._calendar and self._calendar_names)

    def run(self) -> SyncReport:
        """Run every stage in order and return the report."""
        report = SyncReport()
        now = self._clock.now()
        last = self._repo.get_last_sync_at()
        since = last - self._overlap if last else now - self._first_sync_lookback

        self._stage(report, "staff", lambda: self._staff_stage(report))
        self._stage(report, "tutorbird", lambda: self._tutorbird_stage(report))
        self._stage(report, "attendance", lambda: self._attendance_stage(report))
        self._stage(report, "parent_names", lambda: self._parent_names_stage(report))
        self._stage(report, "email_typos", lambda: self._email_typos_stage(report))
        self._stage(report, "email", lambda: self._email_stage(report, since))
        if self._payment_rules is not None:
            self._stage(report, "payments", lambda: self._payments_stage(report, now))
        else:
            report.skipped["payments"] = NOT_CONFIGURED
        if self.calendar_configured:
            self._stage(report, "calendar", lambda: self._calendar_stage(report, now))
        else:
            report.skipped["calendar"] = NOT_CONFIGURED
        if not {"email", "payments", "calendar"} & set(report.errors):
            self._stage(report, "review_cleanup", lambda: self._close_stale_reviews(report))
        if "email" not in report.errors:  # after the cleanup: only items still pending
            self._stage(report, "email_details", self._fill_missing_email_details)

        if not set(report.errors) - _INDEPENDENT_STAGES:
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

    def _attendance_stage(self, report: SyncReport) -> None:
        report.results["attendance"] = self._repo.replace_attendance(
            self._tutorbird.fetch_attendance()
        )

    def _parent_names_stage(self, report: SyncReport) -> None:
        # A parent contact now in TutorBird replaces the name typed in review for good.
        report.parent_names_replaced += self._repo.drop_replaced_parent_names()
        missing = households_missing_parent_name(self._repo.list_students())
        self._add_reviews(
            report,
            [
                (
                    review_ref_parent_name(household),
                    ParsedMatch(
                        target_id=household,
                        score=0.0,
                        confidence=Confidence.LOW,
                        source_text=", ".join(s.display_name for s in members),
                        rule_id=PARENT_NAME_MISSING,
                    ),
                    None,
                )
                for household, members in missing.items()
            ],
        )
        wanted = {review_ref_parent_name(h) for h in missing}
        fixed = [
            item.review_id
            for item in self._repo.list_review_items()  # pending only
            if item.source.source_id.startswith("parent_name:") and item.source not in wanted
        ]
        report.review_items_closed += self._repo.supersede_review_items(fixed)

    def _email_typos_stage(self, report: SyncReport) -> None:
        active = [s for s in self._repo.list_students() if s.active]
        pairs = near_duplicate_emails(s.family_email for s in active)
        self._add_reviews(
            report,
            [
                (
                    review_ref_email_typo(a, b),
                    ParsedMatch(
                        target_id=None,
                        score=0.0,
                        confidence=Confidence.LOW,
                        source_text=f"{a}, {b}",
                        rule_id=EMAIL_TYPO,
                    ),
                    None,
                )
                for a, b in pairs
            ],
        )
        wanted = {review_ref_email_typo(a, b) for a, b in pairs}
        fixed = [
            item.review_id
            for item in self._repo.list_review_items()  # pending only
            if item.source.source_id.startswith("email_typo:") and item.source not in wanted
        ]
        report.review_items_closed += self._repo.supersede_review_items(fixed)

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
            + self._months_questions(),
        )

    def _months_questions(self) -> list[tuple[SourceRef, ParsedMatch, str | None]]:
        """A months question (one-off) for every stored invoice email that needs one
        (``_months_rule``) and hasn't been answered: emails read before rule 3b was
        asked about get theirs too. Months the manager set are skipped, as their
        answer already replaced the deduced months."""
        answered = self._repo.list_month_corrections()
        return [
            (review_ref_invoice_months(e), _months_review(e, rule), None)
            for e in self._repo.list_invoice_sent_events(accepted_only=False)
            if e.email_message_id not in answered and (rule := _months_rule(e))
        ]

    def _payments_stage(self, report: SyncReport, now: datetime) -> None:
        if self._payment_rules is None:  # checked by run()
            return
        last = self._repo.get_payments_synced_at()
        since = last - self._overlap if last else now - self._first_sync_lookback
        parser = PaymentEmailParser(
            self._payment_rules, self._staff_roster, self._repo.list_students()
        )
        stored: list[StaffPayment | FamilyPayment] = [
            *self._repo.list_staff_payments(accepted_only=False),
            *self._repo.list_family_payments(accepted_only=False),
        ]
        known_keys = {p.payment_key: p.email_message_id for p in stored if p.payment_key}

        def first_notice(key: str | None, message_id: str) -> bool:
            """False for the same transfer notified twice (same X-PaymentKey)."""
            return not key or known_keys.setdefault(key, message_id) == message_id

        counts = {kind.value: 0 for kind in PaymentEmailKind}
        staff_payments = []
        family_payments = []
        reviews: list[tuple[SourceRef, ParsedMatch, str | None]] = []
        for email in self._email_reader.list_payment_emails(since, self._payment_rules.query):
            parsed = parser.parse(email)
            counts[parsed.kind.value] += 1
            payment = parsed.payment
            if payment is not None and first_notice(payment.payment_key, email.message_id):
                staff_payments.append(payment)
                reviews.append(
                    (
                        review_ref_staff_payment(payment),
                        payment.match,
                        payee_issue_key(parsed.payee) if parsed.payee else None,
                    )
                )
            family = parsed.family_payment
            if family is not None and first_notice(family.payment_key, email.message_id):
                family_payments.append(family)
                reviews.append(
                    (
                        review_ref_family_payment(family),
                        family.match,
                        payer_issue_key(family.payer_name) if family.payer_name else None,
                    )
                )
        report.payment_emails = counts
        report.results["staff_payments"] = self._repo.upsert_staff_payments(staff_payments)
        report.results["family_payments"] = self._repo.upsert_family_payments(family_payments)
        self._add_reviews(report, reviews)
        self._repo.set_payments_synced_at(now)

    def _calendar_stage(self, report: SyncReport, now: datetime) -> None:
        if self._calendar is None:  # checked by run()
            return
        start = now - self._first_sync_lookback
        staff = StaffDirectory(self._staff_roster, self._owner_names)
        lessons = [
            lesson_record(lesson)
            for event in self._calendar.list_events(start, now, self._calendar_names)
            if (lesson := place_lesson(event, staff)) is not None
        ]
        report.results["lessons"] = self._repo.replace_lessons(start, now, lessons)
        self._add_reviews(
            report,
            [(review_ref_lesson(x), x.match, None) for x in lessons if x.needs_review],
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
            if _months_rule(e)
        }
        still_open |= {
            review_ref_staff_payment(p)
            for p in self._repo.list_staff_payments(accepted_only=False)
            if p.match.needs_review
        }
        still_open |= {
            review_ref_family_payment(p)
            for p in self._repo.list_family_payments(accepted_only=False)
            if p.match.needs_review
        }
        still_open |= {
            review_ref_lesson(x)
            for x in self._repo.list_lessons(accepted_only=False)
            if x.needs_review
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


def _months_rule(event: InvoiceSentEvent) -> str | None:
    """The months question an email to a known household needs (an unknown household
    is already under review for its recipient), or None. Its invoices that name no
    month were credited to deduced months: from the send date when the email names no
    month at all (rule 3c), else from the subject or the other invoices' names (3b)."""
    if event.match.target_id is None or event.unnamed_without_month == 0:
        return None
    return MONTHS_FROM_SEND_DATE if event.months_unknown else MONTHS_FROM_EMAIL


def _months_review(event: InvoiceSentEvent, rule: str) -> ParsedMatch:
    """The review item's match: the email's household, flagged for review."""
    return event.match.model_copy(update={"confidence": Confidence.MEDIUM, "rule_id": rule})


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


def _needs_review(parsed: ParsedInvoiceEmail) -> bool:
    """True if any row from this email goes to the review queue."""
    return any(e.match.needs_review for e in parsed.students) or any(
        e.match.needs_review or _months_rule(e) for e in parsed.family
    )
