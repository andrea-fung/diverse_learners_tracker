"""In-memory ``Repository`` + ``ReviewDecisions`` with the same idempotency contract as SQLite."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from datetime import date, datetime
from typing import TypeVar

from invoice_tracking.domain.enums import ReminderOutcome, ReviewDecision
from invoice_tracking.domain.households import apply_parent_names, parent_names_replaced
from invoice_tracking.domain.models import (
    Attendance,
    CashPayment,
    FamilyPayment,
    FamilyPaymentFinding,
    Invoice,
    InvoiceEmailCheck,
    InvoiceFinding,
    InvoiceSentEvent,
    LessonRecord,
    RawEmail,
    Reminder,
    ReviewItem,
    SourceRef,
    Staff,
    StaffBalance,
    StaffPayment,
    Student,
    StudentInvoiceSent,
    UnsentNote,
)
from invoice_tracking.ports.repository import (
    UpsertResult,
    apply_review_decision,
    counts_as_family_payment,
    family_payment_key,
    invoice_email_key,
    lesson_after_review,
    review_ref_cash_payment,
    review_ref_family_payment,
    review_ref_invoice_email,
    review_ref_lesson,
    review_ref_staff_payment,
    review_ref_student_invoice,
    split_targets,
    staff_payment_key,
    student_invoice_key,
)
from invoice_tracking.storage.sqlite_repository import _with_corrected_months

T = TypeVar("T")
E = TypeVar("E", StudentInvoiceSent, InvoiceSentEvent, StaffPayment, FamilyPayment)


def _drop_stale(
    store: dict[str, T], items: list[T], key: Callable[[T], str], group: Callable[[T], str]
) -> None:
    """Remove rows of the same group (email / calendar event) under a key not in ``items``."""
    keep = {key(i) for i in items}
    groups = {group(i) for i in items}
    for k in [k for k, v in store.items() if group(v) in groups and k not in keep]:
        del store[k]


def _upsert(store: dict[str, T], items: Iterable[T], key: Callable[[T], str]) -> UpsertResult:
    result = UpsertResult()
    for item in items:
        k = key(item)
        if k not in store:
            result += UpsertResult(inserted=1)
        elif store[k] == item:
            result += UpsertResult(unchanged=1)
        else:
            result += UpsertResult(updated=1)
        store[k] = item
    return result


class InMemoryRepository:
    """Dict-backed store for tests."""

    def __init__(self) -> None:
        self.students: dict[str, Student] = {}
        self.staff: dict[str, Staff] = {}
        self.invoices: dict[str, Invoice] = {}
        self.student_sent: dict[str, StudentInvoiceSent] = {}
        self.sent_events: dict[str, InvoiceSentEvent] = {}
        self.staff_payments: dict[str, StaffPayment] = {}
        self.family_payments: dict[str, FamilyPayment] = {}
        self.lessons: dict[str, LessonRecord] = {}
        self.attendance: dict[str, Attendance] = {}
        self.review_items: dict[str, ReviewItem] = {}
        self.sent_emails: dict[str, RawEmail] = {}
        self.address_notes: list[tuple[str, str]] = []
        self.parent_names: dict[str, str] = {}
        self.month_corrections: dict[str, tuple[date, ...]] = {}
        self.invoice_counts: dict[str, int] = {}
        self.resolved_email_checks: set[str] = set()
        self.cash_payments: dict[tuple[str, date], CashPayment] = {}
        self.unsent_notes: dict[str, UnsentNote] = {}
        self.review_rules: dict[str, tuple[ReviewDecision, str | None]] = {}
        self.invoice_findings: list[InvoiceFinding] = []
        self.email_checks: list[InvoiceEmailCheck] = []
        self.staff_balances: list[StaffBalance] = []
        self.family_findings: list[FamilyPaymentFinding] = []
        self.reminder_log: list[Reminder] = []
        self.last_sync_at: datetime | None = None
        self.reminder_check_on: dict[bool, date] = {}
        self.payments_synced_at: datetime | None = None

    # ---- ingestion -----------------------------------------------------------
    def upsert_students(self, students: Iterable[Student]) -> UpsertResult:
        return _upsert(self.students, students, lambda s: s.student_id)

    def upsert_staff(self, staff: Iterable[Staff]) -> UpsertResult:
        return _upsert(self.staff, staff, lambda s: s.staff_id)

    def upsert_invoices(self, invoices: Iterable[Invoice]) -> UpsertResult:
        return _upsert(self.invoices, invoices, lambda i: i.invoice_id)

    def upsert_student_invoices_sent(self, events: Iterable[StudentInvoiceSent]) -> UpsertResult:
        return _upsert(self.student_sent, events, student_invoice_key)

    def upsert_invoice_sent_events(self, events: Iterable[InvoiceSentEvent]) -> UpsertResult:
        events = list(events)
        result = _upsert(self.sent_events, events, invoice_email_key)
        _drop_stale(self.sent_events, events, invoice_email_key, lambda e: e.email_message_id)
        return result

    def upsert_staff_payments(self, payments: Iterable[StaffPayment]) -> UpsertResult:
        return _upsert(self.staff_payments, payments, staff_payment_key)

    def upsert_family_payments(self, payments: Iterable[FamilyPayment]) -> UpsertResult:
        return _upsert(self.family_payments, payments, family_payment_key)

    def replace_lessons(
        self, start: datetime, end: datetime, lessons: Iterable[LessonRecord]
    ) -> UpsertResult:
        lessons = list(lessons)
        result = _upsert(self.lessons, lessons, lambda x: x.event_id)
        keep = {x.event_id for x in lessons}
        for key in [k for k, v in self.lessons.items() if start <= v.starts_at < end]:
            if key not in keep:
                del self.lessons[key]
        return result

    def replace_attendance(self, records: Iterable[Attendance]) -> UpsertResult:
        records = list(records)
        result = _upsert(self.attendance, records, lambda a: a.key)
        keep = {a.key for a in records}
        for key in [k for k in self.attendance if k not in keep]:
            del self.attendance[key]
        return result

    def list_attendance(self) -> Sequence[Attendance]:
        return sorted(self.attendance.values(), key=lambda a: (a.event_on, a.key))

    def add_review_items(self, items: Iterable[ReviewItem]) -> UpsertResult:
        result = UpsertResult()
        for item in items:
            rule = self.review_rules.get(item.issue_key or "")
            decided = {
                "decision": rule[0] if rule else item.decision,
                "decided_target_id": rule[1] if rule else item.decided_target_id,
            }
            existing = next(
                (r for r in self.review_items.values() if r.source == item.source), None
            )
            if existing is not None and existing.decision is ReviewDecision.SUPERSEDED:
                self.review_items[existing.review_id] = existing.model_copy(
                    update={"match": item.match, "issue_key": item.issue_key, **decided}
                )
                result += UpsertResult(updated=1)
            elif existing is not None or item.review_id in self.review_items:
                if existing is not None and existing.decision is ReviewDecision.PENDING:
                    self.review_items[existing.review_id] = existing.model_copy(
                        update={"match": item.match, "issue_key": item.issue_key}
                    )  # latest reason for a still-pending item
                elif existing is not None and existing.issue_key is None and item.issue_key:
                    self.review_items[existing.review_id] = existing.model_copy(
                        update={"issue_key": item.issue_key}  # stored before issue keys
                    )
                result += UpsertResult(unchanged=1)  # never overwrite a decision
            else:
                self.review_items[item.review_id] = item.model_copy(update=decided)
                result += UpsertResult(inserted=1)
        return result

    def upsert_sent_emails(self, emails: Iterable[RawEmail]) -> UpsertResult:
        return _upsert(self.sent_emails, emails, lambda e: e.message_id)

    def forget_sent_emails(self, message_ids: Iterable[str]) -> None:
        for message_id in message_ids:
            self.sent_emails.pop(message_id, None)

    def get_sent_emails(self, message_ids: Iterable[str]) -> dict[str, RawEmail]:
        return {m: self.sent_emails[m] for m in message_ids if m in self.sent_emails}

    def remove_email_evidence(self, message_ids: Iterable[str]) -> int:
        ids = set(message_ids)
        for message_id in ids:
            self.sent_emails.pop(message_id, None)
        removed = 0
        for store in (self.student_sent, self.sent_events):
            for key in [k for k, v in store.items() if v.email_message_id in ids]:
                del store[key]
                removed += 1
        return removed

    def supersede_review_items(self, review_ids: Iterable[str]) -> int:
        closed = 0
        for review_id in review_ids:
            item = self.review_items.get(review_id)
            if item is not None and item.decision is ReviewDecision.PENDING:
                self.review_items[review_id] = item.model_copy(
                    update={"decision": ReviewDecision.SUPERSEDED}
                )
                closed += 1
        return closed

    # ---- reads ---------------------------------------------------------------
    def list_students(self) -> Sequence[Student]:
        return apply_parent_names(list(self.students.values()), self.parent_names)

    def set_parent_name(self, household_id: str, name: str) -> None:
        name = " ".join(name.split())
        if not name:
            raise ValueError("Type the parent's name.")
        self.parent_names[household_id] = name

    def drop_replaced_parent_names(self) -> int:
        replaced = parent_names_replaced(list(self.students.values()), self.parent_names)
        for household in replaced:
            del self.parent_names[household]
        return len(replaced)

    def list_parent_names(self) -> dict[str, str]:
        return dict(self.parent_names)

    def list_staff(self) -> Sequence[Staff]:
        return list(self.staff.values())

    def list_invoices(self, since: date | None = None) -> Sequence[Invoice]:
        return [i for i in self.invoices.values() if since is None or i.issued_on >= since]

    def list_student_invoices_sent(
        self, since: date | None = None, *, accepted_only: bool = True
    ) -> Sequence[StudentInvoiceSent]:
        items = [e for e in self.student_sent.values() if since is None or e.sent_on >= since]
        return self._accepted(items, review_ref_student_invoice) if accepted_only else items

    def list_invoice_sent_events(
        self, since: date | None = None, *, accepted_only: bool = True
    ) -> Sequence[InvoiceSentEvent]:
        items = [
            _with_corrected_months(e, self.month_corrections, self.invoice_counts)
            for e in self.sent_events.values()
            if since is None or e.sent_on >= since
        ]
        return self._accepted(items, review_ref_invoice_email) if accepted_only else items

    def list_staff_payments(
        self, since: date | None = None, *, accepted_only: bool = True
    ) -> Sequence[StaffPayment]:
        items = [p for p in self.staff_payments.values() if since is None or p.paid_on >= since]
        return self._accepted(items, review_ref_staff_payment) if accepted_only else items

    def list_family_payments(
        self, since: date | None = None, *, accepted_only: bool = True
    ) -> Sequence[FamilyPayment]:
        items = sorted(
            (p for p in self.family_payments.values() if since is None or p.paid_on >= since),
            key=lambda p: (p.paid_on, p.email_message_id),
        )
        if not accepted_only:
            return items
        accepted = self._accepted(items, review_ref_family_payment)
        return [p for p in accepted if counts_as_family_payment(p)]

    def list_lessons(
        self, since: datetime | None = None, *, accepted_only: bool = True
    ) -> Sequence[LessonRecord]:
        lessons = sorted(
            (x for x in self.lessons.values() if since is None or x.starts_at >= since),
            key=lambda x: (x.starts_at, x.event_id),
        )
        if not accepted_only:
            return lessons
        decisions = {
            r.source: (r.decision, r.decided_target_id) for r in self.review_items.values()
        }
        kept = []
        for lesson in lessons:
            if not lesson.needs_review:
                kept.append(lesson)
                continue
            decision, target = decisions.get(review_ref_lesson(lesson), (None, None))
            match = apply_review_decision(lesson.match, decision, target)
            if match is not None:
                kept.append(lesson_after_review(lesson, match))
        return kept

    def _accepted(self, items: list[E], ref: Callable[[E], SourceRef]) -> list[E]:
        """Same rule as SQLite: confident items, plus those accepted/reassigned in review."""
        decisions = {
            r.source: (r.decision, r.decided_target_id) for r in self.review_items.values()
        }
        kept: list[E] = []
        for item in items:
            decision, target = decisions.get(ref(item), (None, None))
            match = apply_review_decision(item.match, decision, target)
            if match is not None:  # one copy per household if it counts for several
                kept.extend(item.model_copy(update={"match": m}) for m in split_targets(match))
        return kept

    def list_review_items(
        self, decision: ReviewDecision | None = ReviewDecision.PENDING
    ) -> Sequence[ReviewItem]:
        return [r for r in self.review_items.values() if decision is None or r.decision is decision]

    # ---- findings ------------------------------------------------------------
    def replace_findings(
        self,
        invoice_findings: Iterable[InvoiceFinding],
        staff_balances: Iterable[StaffBalance],
        email_checks: Iterable[InvoiceEmailCheck] = (),
        family_findings: Iterable[FamilyPaymentFinding] = (),
    ) -> None:
        self.invoice_findings = list(invoice_findings)
        self.staff_balances = list(staff_balances)
        self.email_checks = list(email_checks)
        self.family_findings = list(family_findings)

    def list_invoice_findings(self) -> Sequence[InvoiceFinding]:
        return list(self.invoice_findings)

    def list_invoice_email_checks(self) -> Sequence[InvoiceEmailCheck]:
        return list(self.email_checks)

    def list_staff_balances(self) -> Sequence[StaffBalance]:
        return sorted(self.staff_balances, key=lambda b: b.staff_id)

    def list_family_payment_findings(self) -> Sequence[FamilyPaymentFinding]:
        return sorted(self.family_findings, key=lambda f: (f.family_id, f.billing_month))

    # ---- reminders -----------------------------------------------------------
    def last_sent_reminder(self, dedupe_key: str) -> Reminder | None:
        sent = [
            r
            for r in self.reminder_log
            if r.dedupe_key == dedupe_key and r.outcome is ReminderOutcome.SENT
        ]
        return sent[-1] if sent else None

    def log_reminder(self, reminder: Reminder) -> None:
        if (
            reminder.outcome is ReminderOutcome.SENT
            and self.last_sent_reminder(reminder.dedupe_key) is not None
        ):
            raise ValueError("dedupe_key already sent")  # mirrors the SQLite unique index
        self.reminder_log.append(reminder)

    def list_reminders(self, limit: int = 100) -> Sequence[Reminder]:
        return list(reversed(self.reminder_log))[:limit]

    # ---- review decisions ----------------------------------------------------
    def decide(
        self,
        review_id: str,
        decision: ReviewDecision,
        target_id: str | None = None,
        *,
        remember: bool = True,
    ) -> None:
        if decision is ReviewDecision.SUPERSEDED:
            raise ValueError("SUPERSEDED is set by the sync, not by a review decision")
        if decision is ReviewDecision.REASSIGNED and target_id is None:
            raise ValueError("target_id is required for REASSIGNED")
        item = self.review_items[review_id]  # KeyError if unknown, like SQLite
        update = {"decision": decision, "decided_target_id": target_id}
        self.review_items[review_id] = item.model_copy(update=update)
        if item.issue_key is None:
            return
        for other in list(self.review_items.values()):  # identical issues, decided together
            if other.issue_key == item.issue_key and other.decision is ReviewDecision.PENDING:
                self.review_items[other.review_id] = other.model_copy(update=update)
        if not remember:
            return
        if decision in (ReviewDecision.ACCEPTED, ReviewDecision.REASSIGNED):
            self.review_rules[item.issue_key] = (decision, target_id)
        else:
            self.review_rules.pop(item.issue_key, None)

    def count_invoices_as_sent(self, email_message_id: str, invoices: int) -> None:
        if invoices < 1:
            raise ValueError("there must be at least one invoice to count")
        self.invoice_counts[email_message_id] = invoices

    def correct_invoice_months(self, email_message_id: str, months: Sequence[date]) -> None:
        if not months:
            raise ValueError("tick at least one month")
        if any(m.day != 1 for m in months):
            raise ValueError("months must be first days of months")
        self.month_corrections[email_message_id] = tuple(sorted(set(months)))

    def add_address_note(self, household_id: str, address: str) -> None:
        note = (household_id, address.strip().lower())
        if note not in self.address_notes:
            self.address_notes.append(note)

    def resolve_email_check(self, email_message_id: str) -> None:
        self.resolved_email_checks.add(email_message_id)

    def mark_cash_payment(self, payment: CashPayment) -> None:
        self.cash_payments[(payment.household_id, payment.billing_month)] = payment

    def unmark_cash_payment(self, household_id: str, billing_month: date) -> None:
        self.cash_payments.pop((household_id, billing_month), None)
        ref = review_ref_cash_payment(household_id, billing_month)
        review_id = f"{ref.source.value}:{ref.source_id}"
        item = self.review_items.get(review_id)
        if item is not None:
            self.review_items[review_id] = item.model_copy(
                update={
                    "decision": ReviewDecision.PENDING,
                    "decided_target_id": None,
                }
            )

    def list_month_corrections(self) -> dict[str, tuple[date, ...]]:
        return {**dict.fromkeys(self.invoice_counts, ()), **self.month_corrections}

    def list_cash_payments(self) -> Sequence[CashPayment]:
        return [self.cash_payments[k] for k in sorted(self.cash_payments)]

    def list_resolved_email_checks(self) -> set[str]:
        return set(self.resolved_email_checks)

    # ---- notes for the developer ---------------------------------------------
    def add_unsent_note(self, note: UnsentNote) -> None:
        self.unsent_notes[note.note_id] = note

    def note_failed(self, note_id: str, error: str) -> None:
        if note_id in self.unsent_notes:
            note = self.unsent_notes[note_id]
            self.unsent_notes[note_id] = note.model_copy(update={"last_error": error})

    def delete_unsent_note(self, note_id: str) -> None:
        self.unsent_notes.pop(note_id, None)

    def list_unsent_notes(self) -> Sequence[UnsentNote]:
        return sorted(self.unsent_notes.values(), key=lambda n: (n.written_at, n.note_id))

    def list_address_notes(self) -> list[tuple[str, str]]:
        return list(self.address_notes)

    # ---- metadata ------------------------------------------------------------
    def get_last_sync_at(self) -> datetime | None:
        return self.last_sync_at

    def set_last_sync_at(self, when: datetime) -> None:
        self.last_sync_at = when

    def get_payments_synced_at(self) -> datetime | None:
        return self.payments_synced_at

    def set_payments_synced_at(self, when: datetime) -> None:
        self.payments_synced_at = when

    def get_reminder_check_on(self, *, dry_run: bool) -> date | None:
        return self.reminder_check_on.get(dry_run)

    def set_reminder_check_on(self, when: date, *, dry_run: bool) -> None:
        self.reminder_check_on[dry_run] = when
