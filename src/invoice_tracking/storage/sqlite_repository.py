"""SQLite implementation of the ``Repository`` and ``ReviewDecisions`` ports.

Responsibilities:
- idempotent upserts keyed on natural keys, using ``content_hash`` to report
  inserted / updated / unchanged;
- reads used by reconciliation, reminders and the dashboard, where ``accepted_only``
  applies the manager's review decisions (``ports.repository.apply_review_decision``);
- review items that a re-sync never duplicates or resets;
- findings replaced atomically by each reconcile run;
- the append-only reminder log (the DB allows each dedupe_key to be *sent* only once).

Nothing here logs record contents (docs/adr/0008).
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import UTC, date, datetime
from typing import Any, TypeVar

from sqlalchemy import Connection, Engine, text
from sqlalchemy.exc import IntegrityError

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
from invoice_tracking.ports.repository import (
    UpsertResult,
    apply_review_decision,
    invoice_email_key,
    review_ref_invoice_email,
    review_ref_staff_payment,
    review_ref_student_invoice,
    split_targets,
    staff_payment_key,
    student_invoice_key,
)

_LAST_SYNC_KEY = "last_sync_at"

Row = dict[str, Any]
E = TypeVar("E", StudentInvoiceSent, InvoiceSentEvent, StaffPayment)


class SqliteRepository:
    """Repository backed by the SQLite schema in ``schema.sql``.

    Input: an engine from ``storage.db.make_engine`` whose schema has been initialised.
    Every write runs in one transaction: a failure leaves the store as it was.
    """

    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    # ---- ingestion (idempotent) ------------------------------------------------
    def upsert_students(self, students: Iterable[Student]) -> UpsertResult:
        return self._upsert("students", "student_id", [_student_row(s) for s in students])

    def upsert_staff(self, staff: Iterable[Staff]) -> UpsertResult:
        rows = [
            {"staff_id": s.staff_id, "name": s.name, "aliases_json": json.dumps(list(s.aliases))}
            for s in staff
        ]
        return self._upsert("staff", "staff_id", rows)

    def upsert_invoices(self, invoices: Iterable[Invoice]) -> UpsertResult:
        return self._upsert("invoices", "invoice_id", [_invoice_row(i) for i in invoices])

    def upsert_student_invoices_sent(self, events: Iterable[StudentInvoiceSent]) -> UpsertResult:
        rows = [
            {
                "event_key": student_invoice_key(e),
                "email_message_id": e.email_message_id,
                "attachment_name": e.attachment_name,
                "sent_on": e.sent_on.isoformat(),
                "billing_month": e.billing_month.isoformat(),
                **_match_row(e.match, "target_student_id"),
            }
            for e in events
        ]
        return self._upsert("student_invoice_events", "event_key", rows)

    def upsert_invoice_sent_events(self, events: Iterable[InvoiceSentEvent]) -> UpsertResult:
        rows = [
            {
                "event_key": invoice_email_key(e),
                "email_message_id": e.email_message_id,
                "sent_on": e.sent_on.isoformat(),
                "invoice_attachments": e.invoice_attachments,
                "unnamed_invoice_count": e.unnamed_invoice_count,
                "unnamed_by_month_json": json.dumps(
                    [[m.isoformat(), n] for m, n in e.unnamed_by_month]
                ),
                "billing_months_json": json.dumps([m.isoformat() for m in e.billing_months]),
                **_match_row(e.match, "target_family_id"),
            }
            for e in events
        ]
        return self._upsert(
            "invoice_sent_events", "event_key", rows, replace_group="email_message_id"
        )

    def upsert_staff_payments(self, payments: Iterable[StaffPayment]) -> UpsertResult:
        rows = [
            {
                "event_key": staff_payment_key(p),
                "calendar_event_id": p.calendar_event_id,
                "paid_on": p.paid_on.isoformat(),
                **_match_row(p.match, "target_staff_id"),
            }
            for p in payments
        ]
        return self._upsert("staff_payments", "event_key", rows, replace_group="calendar_event_id")

    def add_review_items(self, items: Iterable[ReviewItem]) -> UpsertResult:
        """Insert new review items. An item already stored (same ``review_id`` or same
        source) is left untouched, so a re-sync never resets the manager's decision.
        Exceptions:
        - a SUPERSEDED item offered again is reopened with the new match (its row
          became uncertain again), counted as ``updated``;
        - an item whose ``issue_key`` has a remembered decision (``review_rules``)
          arrives (or reopens) already decided that way, so it never reaches the queue;
        - a still-PENDING item takes the latest match and issue key (its email was
          re-parsed), so the queue shows the current reason.
        """
        result = UpsertResult()
        with self._engine.begin() as conn:
            for item in items:
                rule = _review_rule(conn, item.issue_key)
                decision = rule[0] if rule else item.decision
                target = rule[1] if rule else item.decided_target_id
                row = {
                    "review_id": item.review_id,
                    "source": item.source.source.value,
                    "source_id": item.source.source_id,
                    **_match_row(item.match, "target_id"),
                    "decision": decision.value,
                    "decided_target_id": target,
                    "decided_at": _now() if rule else None,
                    "issue_key": item.issue_key,
                }
                reopened = conn.execute(
                    text(
                        "UPDATE review_items SET decision = :decision, "
                        "decided_target_id = :decided_target_id, decided_at = :decided_at, "
                        "target_id = :target_id, score = :score, confidence = :confidence, "
                        "source_text = :source_text, rule_id = :rule_id, issue_key = :issue_key "
                        "WHERE source = :source AND source_id = :source_id "
                        "AND decision = :superseded"
                    ),
                    {**row, "superseded": ReviewDecision.SUPERSEDED.value},
                ).rowcount
                if reopened:
                    result += UpsertResult(updated=1)
                    continue
                # A still-pending item takes the latest match and issue key (the row was
                # re-parsed); decided items are never changed.
                conn.execute(
                    text(
                        "UPDATE review_items SET target_id = :target_id, score = :score, "
                        "confidence = :confidence, source_text = :source_text, "
                        "rule_id = :rule_id, issue_key = :issue_key "
                        "WHERE source = :source AND source_id = :source_id AND decision = :p"
                    ),
                    {**row, "p": ReviewDecision.PENDING.value},
                )
                if item.issue_key is not None:  # decided items stored before issue keys (v1)
                    conn.execute(
                        text(
                            "UPDATE review_items SET issue_key = :issue_key "
                            "WHERE source = :source AND source_id = :source_id "
                            "AND issue_key IS NULL"
                        ),
                        row,
                    )
                inserted = conn.execute(
                    text(
                        "INSERT OR IGNORE INTO review_items (review_id, source, source_id, "
                        "target_id, score, confidence, source_text, rule_id, decision, "
                        "decided_target_id, decided_at, issue_key) VALUES (:review_id, "
                        ":source, :source_id, :target_id, :score, :confidence, :source_text, "
                        ":rule_id, :decision, :decided_target_id, :decided_at, :issue_key)"
                    ),
                    row,
                ).rowcount
                result += UpsertResult(inserted=1) if inserted else UpsertResult(unchanged=1)
        return result

    def remove_email_evidence(self, message_ids: Iterable[str]) -> int:
        removed = 0
        with self._engine.begin() as conn:
            for message_id in message_ids:
                for table in ("student_invoice_events", "invoice_sent_events"):
                    removed += conn.execute(
                        text(f"DELETE FROM {table} WHERE email_message_id = :m"),  # noqa: S608
                        {"m": message_id},
                    ).rowcount
                conn.execute(
                    text("DELETE FROM sent_emails WHERE message_id = :m"), {"m": message_id}
                )
        return removed

    def upsert_sent_emails(self, emails: Iterable[RawEmail]) -> UpsertResult:
        rows = [
            {
                "message_id": e.message_id,
                "sent_at": e.sent_at.isoformat(),
                "to_json": json.dumps(list(e.to)),
                "subject": e.subject,
                "attachments_json": json.dumps(list(e.attachment_names)),
            }
            for e in emails
        ]
        return self._upsert("sent_emails", "message_id", rows)

    def forget_sent_emails(self, message_ids: Iterable[str]) -> None:
        with self._engine.begin() as conn:
            for message_id in message_ids:
                conn.execute(
                    text("DELETE FROM sent_emails WHERE message_id = :m"), {"m": message_id}
                )

    def get_sent_emails(self, message_ids: Iterable[str]) -> dict[str, RawEmail]:
        found: dict[str, RawEmail] = {}
        for message_id in dict.fromkeys(message_ids):
            rows = self._rows("SELECT * FROM sent_emails WHERE message_id = :m", {"m": message_id})
            if rows:
                r = rows[0]
                found[message_id] = RawEmail(
                    message_id=r["message_id"],
                    sent_at=datetime.fromisoformat(r["sent_at"]),
                    to=tuple(json.loads(r["to_json"])),
                    subject=r["subject"],
                    attachment_names=tuple(json.loads(r["attachments_json"])),
                )
        return found

    def supersede_review_items(self, review_ids: Iterable[str]) -> int:
        closed = 0
        with self._engine.begin() as conn:
            for review_id in review_ids:
                closed += conn.execute(
                    text(
                        "UPDATE review_items SET decision = :superseded, decided_at = :at "
                        "WHERE review_id = :id AND decision = :pending"
                    ),
                    {
                        "superseded": ReviewDecision.SUPERSEDED.value,
                        "pending": ReviewDecision.PENDING.value,
                        "at": _now(),
                        "id": review_id,
                    },
                ).rowcount
        return closed

    # ---- reads -----------------------------------------------------------------
    def list_students(self) -> Sequence[Student]:
        return [_student(r) for r in self._rows("SELECT * FROM students ORDER BY student_id")]

    def list_staff(self) -> Sequence[Staff]:
        return [
            Staff(
                staff_id=r["staff_id"], name=r["name"], aliases=tuple(json.loads(r["aliases_json"]))
            )
            for r in self._rows("SELECT * FROM staff ORDER BY staff_id")
        ]

    def list_invoices(self, since: date | None = None) -> Sequence[Invoice]:
        rows = self._rows_since("invoices", "issued_on", since, "issued_on, invoice_id")
        return [_invoice(r) for r in rows]

    def list_student_invoices_sent(
        self, since: date | None = None, *, accepted_only: bool = True
    ) -> Sequence[StudentInvoiceSent]:
        rows = self._rows_since("student_invoice_events", "sent_on", since, "sent_on, event_key")
        events = [
            StudentInvoiceSent(
                email_message_id=r["email_message_id"],
                attachment_name=r["attachment_name"],
                sent_on=date.fromisoformat(r["sent_on"]),
                billing_month=date.fromisoformat(r["billing_month"]),
                match=_match(r, "target_student_id"),
            )
            for r in rows
        ]
        return self._accepted(events, review_ref_student_invoice) if accepted_only else events

    def list_invoice_sent_events(
        self, since: date | None = None, *, accepted_only: bool = True
    ) -> Sequence[InvoiceSentEvent]:
        rows = self._rows_since("invoice_sent_events", "sent_on", since, "sent_on, event_key")
        events = [
            InvoiceSentEvent(
                email_message_id=r["email_message_id"],
                sent_on=date.fromisoformat(r["sent_on"]),
                invoice_attachments=r["invoice_attachments"],
                unnamed_invoice_count=r["unnamed_invoice_count"],
                unnamed_by_month=tuple(
                    (date.fromisoformat(m), n) for m, n in json.loads(r["unnamed_by_month_json"])
                ),
                billing_months=tuple(
                    date.fromisoformat(m) for m in json.loads(r["billing_months_json"])
                ),
                match=_match(r, "target_family_id"),
            )
            for r in rows
        ]
        rows = self._rows("SELECT * FROM invoice_month_corrections")
        corrections = {
            r["email_message_id"]: tuple(
                date.fromisoformat(m) for m in json.loads(r["months_json"])
            )
            for r in rows
        }
        counts = {r["email_message_id"]: r["invoices"] for r in rows if r["invoices"]}
        events = [_with_corrected_months(e, corrections, counts) for e in events]
        return self._accepted(events, review_ref_invoice_email) if accepted_only else events

    def list_staff_payments(
        self, since: date | None = None, *, accepted_only: bool = True
    ) -> Sequence[StaffPayment]:
        rows = self._rows_since("staff_payments", "paid_on", since, "paid_on, event_key")
        payments = [
            StaffPayment(
                calendar_event_id=r["calendar_event_id"],
                paid_on=date.fromisoformat(r["paid_on"]),
                match=_match(r, "target_staff_id"),
            )
            for r in rows
        ]
        return self._accepted(payments, review_ref_staff_payment) if accepted_only else payments

    def list_review_items(
        self, decision: ReviewDecision | None = ReviewDecision.PENDING
    ) -> Sequence[ReviewItem]:
        if decision is None:
            rows = self._rows("SELECT * FROM review_items ORDER BY review_id")
        else:
            rows = self._rows(
                "SELECT * FROM review_items WHERE decision = :d ORDER BY review_id",
                {"d": decision.value},
            )
        return [
            ReviewItem(
                review_id=r["review_id"],
                source=SourceRef(source=Source(r["source"]), source_id=r["source_id"]),
                match=_match(r, "target_id"),
                decision=ReviewDecision(r["decision"]),
                decided_target_id=r["decided_target_id"],
                issue_key=r["issue_key"],
            )
            for r in rows
        ]

    # ---- reconciliation output -------------------------------------------------
    def replace_findings(
        self,
        invoice_findings: Iterable[InvoiceFinding],
        staff_findings: Iterable[StaffPaymentFinding],
        email_checks: Iterable[InvoiceEmailCheck] = (),
    ) -> None:
        """Swap in a fresh reconcile result in one transaction: readers see either the
        old findings or the new ones, never a mix."""
        now = _now()
        with self._engine.begin() as conn:
            for table in ("invoice_findings", "staff_payment_findings", "invoice_email_checks"):
                conn.execute(text(f"DELETE FROM {table}"))  # noqa: S608 (fixed table names)
            for f in invoice_findings:
                _insert(
                    conn,
                    "invoice_findings",
                    {
                        "level": f.level.value,
                        "subject_id": f.subject_id,
                        "family_id": f.family_id,
                        "scheduled_on": f.scheduled_on.isoformat(),
                        "student_ids_json": json.dumps(list(f.student_ids)),
                        "expected": f.expected,
                        "found": f.found,
                        "status": f.status.value,
                        "sent_on": _iso(f.sent_on),
                        "last_sent_on": _iso(f.last_sent_on),
                        "computed_at": now,
                    },
                )
            for s in staff_findings:
                _insert(
                    conn,
                    "staff_payment_findings",
                    {
                        "staff_id": s.staff_id,
                        "period_start": s.period_start.isoformat(),
                        "period_end": s.period_end.isoformat(),
                        "due_on": s.due_on.isoformat(),
                        "status": s.status.value,
                        "paid_on": _iso(s.paid_on),
                        "computed_at": now,
                    },
                )
            for c in email_checks:
                _insert(
                    conn,
                    "invoice_email_checks",
                    {
                        "email_message_id": c.email_message_id,
                        "family_id": c.family_id,
                        "sent_on": c.sent_on.isoformat(),
                        "billing_months_json": json.dumps(
                            [m.isoformat() for m in c.billing_months]
                        ),
                        "expected": c.expected,
                        "found": c.found,
                        "missing_json": json.dumps([[s, m.isoformat()] for s, m in c.missing]),
                        "computed_at": now,
                    },
                )

    def list_invoice_findings(self) -> Sequence[InvoiceFinding]:
        return [
            InvoiceFinding(
                level=InvoiceMatchLevel(r["level"]),
                family_id=r["family_id"],
                scheduled_on=date.fromisoformat(r["scheduled_on"]),
                student_ids=tuple(json.loads(r["student_ids_json"])),
                expected=r["expected"],
                found=r["found"],
                status=InvoiceStatus(r["status"]),
                sent_on=_date(r["sent_on"]),
                last_sent_on=_date(r["last_sent_on"]),
            )
            for r in self._rows(
                "SELECT * FROM invoice_findings ORDER BY family_id, scheduled_on, level, subject_id"
            )
        ]

    def list_invoice_email_checks(self) -> Sequence[InvoiceEmailCheck]:
        return [
            InvoiceEmailCheck(
                email_message_id=r["email_message_id"],
                family_id=r["family_id"],
                sent_on=date.fromisoformat(r["sent_on"]),
                billing_months=tuple(
                    date.fromisoformat(m) for m in json.loads(r["billing_months_json"])
                ),
                expected=r["expected"],
                found=r["found"],
                missing=tuple((s, date.fromisoformat(m)) for s, m in json.loads(r["missing_json"])),
            )
            for r in self._rows(
                "SELECT * FROM invoice_email_checks ORDER BY sent_on, email_message_id"
            )
        ]

    def list_staff_payment_findings(self) -> Sequence[StaffPaymentFinding]:
        return [
            StaffPaymentFinding(
                staff_id=r["staff_id"],
                period_start=date.fromisoformat(r["period_start"]),
                period_end=date.fromisoformat(r["period_end"]),
                due_on=date.fromisoformat(r["due_on"]),
                status=StaffPaymentStatus(r["status"]),
                paid_on=_date(r["paid_on"]),
            )
            for r in self._rows(
                "SELECT * FROM staff_payment_findings ORDER BY staff_id, period_start"
            )
        ]

    # ---- reminders -------------------------------------------------------------
    def last_sent_reminder(self, dedupe_key: str) -> Reminder | None:
        rows = self._rows(
            "SELECT * FROM reminder_log WHERE dedupe_key = :k AND outcome = :sent "
            "ORDER BY id DESC LIMIT 1",
            {"k": dedupe_key, "sent": ReminderOutcome.SENT.value},
        )
        return _reminder(rows[0]) if rows else None

    def log_reminder(self, reminder: Reminder) -> None:
        """Append one attempt. A second SENT row for the same key is refused by the
        database (``ValueError``), so a reminder can never be sent twice."""
        try:
            with self._engine.begin() as conn:
                _insert(
                    conn,
                    "reminder_log",
                    {
                        "dedupe_key": reminder.dedupe_key,
                        "kind": reminder.kind.value,
                        "subject_id": reminder.subject_id,
                        "due_on": reminder.due_on.isoformat(),
                        "outcome": reminder.outcome.value,
                        "attempted_at": reminder.attempted_at.isoformat(),
                        "message_id": reminder.message_id,
                    },
                )
        except IntegrityError:
            raise ValueError("dedupe_key already sent") from None

    def list_reminders(self, limit: int = 100) -> Sequence[Reminder]:
        return [
            _reminder(r)
            for r in self._rows(
                "SELECT * FROM reminder_log ORDER BY id DESC LIMIT :n", {"n": limit}
            )
        ]

    # ---- review decisions (dashboard's only write) -----------------------------
    def decide(
        self,
        review_id: str,
        decision: ReviewDecision,
        target_id: str | None = None,
        *,
        remember: bool = True,
    ) -> None:
        """Record the manager's decision. ``target_id`` is required for REASSIGNED;
        an unknown ``review_id`` raises ``KeyError``.

        For an item with an ``issue_key`` the decision also applies to every other
        PENDING item with that key (identical issues are decided together), and an
        ACCEPTED or REASSIGNED decision is remembered (``review_rules``) for future
        items with that key. REJECTED is not remembered.
        """
        if decision is ReviewDecision.SUPERSEDED:
            raise ValueError("SUPERSEDED is set by the sync, not by a review decision")
        if decision is ReviewDecision.REASSIGNED and not target_id:
            raise ValueError("target_id is required for REASSIGNED")
        now = _now()
        with self._engine.begin() as conn:
            found = conn.execute(
                text("SELECT issue_key FROM review_items WHERE review_id = :id"),
                {"id": review_id},
            ).first()
            if found is None:
                raise KeyError(review_id)
            values = {"d": decision.value, "t": target_id, "at": now}
            conn.execute(
                text(
                    "UPDATE review_items SET decision = :d, decided_target_id = :t, "
                    "decided_at = :at WHERE review_id = :id"
                ),
                {**values, "id": review_id},
            )
            issue_key = found[0]
            if issue_key is None:
                return
            conn.execute(
                text(
                    "UPDATE review_items SET decision = :d, decided_target_id = :t, "
                    "decided_at = :at WHERE issue_key = :k AND decision = :pending"
                ),
                {**values, "k": issue_key, "pending": ReviewDecision.PENDING.value},
            )
            if not remember:
                return
            if decision in (ReviewDecision.ACCEPTED, ReviewDecision.REASSIGNED):
                conn.execute(
                    text(
                        "INSERT INTO review_rules (issue_key, decision, target_id, decided_at) "
                        "VALUES (:k, :d, :t, :at) ON CONFLICT(issue_key) DO UPDATE SET "
                        "decision = excluded.decision, target_id = excluded.target_id, "
                        "decided_at = excluded.decided_at"
                    ),
                    {**values, "k": issue_key},
                )
            else:  # a rejection replaces an older remembered answer for this issue
                conn.execute(
                    text("DELETE FROM review_rules WHERE issue_key = :k"), {"k": issue_key}
                )

    def count_invoices_as_sent(self, email_message_id: str, invoices: int) -> None:
        if invoices < 1:
            raise ValueError("there must be at least one invoice to count")
        with self._engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO invoice_month_corrections (email_message_id, months_json, "
                    "decided_at, invoices) VALUES (:m, '[]', :at, :n) "
                    "ON CONFLICT(email_message_id) DO UPDATE SET invoices = excluded.invoices, "
                    "decided_at = excluded.decided_at"
                ),
                {"m": email_message_id, "at": _now(), "n": invoices},
            )

    def correct_invoice_months(self, email_message_id: str, months: Sequence[date]) -> None:
        cleaned = _checked_months(months)
        with self._engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO invoice_month_corrections (email_message_id, months_json, "
                    "decided_at) VALUES (:m, :j, :at) ON CONFLICT(email_message_id) DO UPDATE "
                    "SET months_json = excluded.months_json, decided_at = excluded.decided_at"
                ),
                {
                    "m": email_message_id,
                    "j": json.dumps([m.isoformat() for m in cleaned]),
                    "at": _now(),
                },
            )

    def add_address_note(self, household_id: str, address: str) -> None:
        with self._engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT OR IGNORE INTO address_notes (household_id, address, created_at) "
                    "VALUES (:h, :a, :at)"
                ),
                {"h": household_id, "a": address.strip().lower(), "at": _now()},
            )

    def resolve_email_check(self, email_message_id: str) -> None:
        with self._engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT OR IGNORE INTO resolved_email_checks (email_message_id, "
                    "resolved_at) VALUES (:m, :at)"
                ),
                {"m": email_message_id, "at": _now()},
            )

    def list_resolved_email_checks(self) -> set[str]:
        return {
            r["email_message_id"]
            for r in self._rows("SELECT email_message_id FROM resolved_email_checks")
        }

    def list_address_notes(self) -> list[tuple[str, str]]:
        return [
            (r["household_id"], r["address"])
            for r in self._rows("SELECT * FROM address_notes ORDER BY created_at, address")
        ]

    # ---- metadata --------------------------------------------------------------
    def get_last_sync_at(self) -> datetime | None:
        """Timestamp of the last completed sync (the dashboard polls this)."""
        with self._engine.connect() as conn:
            row = conn.execute(
                text("SELECT value FROM schema_meta WHERE key = :k"), {"k": _LAST_SYNC_KEY}
            ).first()
        return datetime.fromisoformat(row[0]) if row else None

    def set_last_sync_at(self, when: datetime) -> None:
        """Record a completed sync. ``when`` must be timezone-aware."""
        if when.tzinfo is None:
            raise ValueError("last_sync_at must be timezone-aware")
        with self._engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO schema_meta (key, value) VALUES (:k, :v) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value"
                ),
                {"k": _LAST_SYNC_KEY, "v": when.isoformat()},
            )

    # ---- helpers ---------------------------------------------------------------
    def _upsert(
        self, table: str, key: str, rows: Sequence[Row], *, replace_group: str | None = None
    ) -> UpsertResult:
        """Insert new rows, update changed ones, count identical ones as unchanged.

        ``replace_group``: a column (e.g. the email ID) whose rows are replaced as a
        set: older rows of the same group under a key not in this batch are deleted.
        """
        result = UpsertResult()
        now = _now()
        with self._engine.begin() as conn:
            for row in rows:
                content_hash = _hash(row)
                existing = conn.execute(
                    text(f"SELECT content_hash FROM {table} WHERE {key} = :k"),  # noqa: S608
                    {"k": row[key]},
                ).first()
                if existing is not None and existing[0] == content_hash:
                    result += UpsertResult(unchanged=1)
                    continue
                full = {**row, "content_hash": content_hash, "updated_at": now}
                columns = list(full)
                updates = ", ".join(f"{c} = excluded.{c}" for c in columns if c != key)
                conn.execute(
                    text(
                        f"INSERT INTO {table} ({', '.join(columns)}) "  # noqa: S608
                        f"VALUES ({', '.join(':' + c for c in columns)}) "
                        f"ON CONFLICT({key}) DO UPDATE SET {updates}"
                    ),
                    full,
                )
                result += UpsertResult(updated=1) if existing else UpsertResult(inserted=1)
            if replace_group is not None:
                keys_by_group: dict[str, set[str]] = {}
                for row in rows:
                    keys_by_group.setdefault(row[replace_group], set()).add(row[key])
                for group, keys in keys_by_group.items():
                    stale = conn.execute(
                        text(f"SELECT {key} FROM {table} WHERE {replace_group} = :g"),  # noqa: S608
                        {"g": group},
                    ).scalars()
                    for old_key in set(stale) - keys:
                        conn.execute(
                            text(f"DELETE FROM {table} WHERE {key} = :k"),  # noqa: S608
                            {"k": old_key},
                        )
        return result

    def _rows(self, sql: str, params: Mapping[str, Any] | None = None) -> list[Row]:
        with self._engine.connect() as conn:
            return [dict(r._mapping) for r in conn.execute(text(sql), dict(params or {}))]

    def _rows_since(self, table: str, column: str, since: date | None, order_by: str) -> list[Row]:
        if since is None:
            return self._rows(f"SELECT * FROM {table} ORDER BY {order_by}")  # noqa: S608
        return self._rows(
            f"SELECT * FROM {table} WHERE {column} >= :since ORDER BY {order_by}",  # noqa: S608
            {"since": since.isoformat()},
        )

    def _decisions(self) -> dict[tuple[str, str], tuple[ReviewDecision, str | None]]:
        return {
            (r["source"], r["source_id"]): (ReviewDecision(r["decision"]), r["decided_target_id"])
            for r in self._rows(
                "SELECT source, source_id, decision, decided_target_id FROM review_items"
            )
        }

    def _accepted(self, items: Sequence[E], ref: Callable[[E], SourceRef]) -> list[E]:
        """Only items that count: confident ones, plus those accepted or reassigned in
        review (with the decided target)."""
        decisions = self._decisions()
        kept: list[E] = []
        for item in items:
            source = ref(item)
            decision, target = decisions.get((source.source.value, source.source_id), (None, None))
            match = apply_review_decision(item.match, decision, target)
            if match is not None:  # one copy per household if it counts for several
                kept.extend(item.model_copy(update={"match": m}) for m in split_targets(match))
        return kept


# --------------------------------------------------------------------------- row mapping


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _iso(value: date | None) -> str | None:
    return value.isoformat() if value is not None else None


def _date(value: str | None) -> date | None:
    return date.fromisoformat(value) if value else None


def _hash(row: Row) -> str:
    return hashlib.sha256(json.dumps(row, sort_keys=True, default=str).encode()).hexdigest()


def _insert(conn: Connection, table: str, row: Row) -> None:
    conn.execute(
        text(
            f"INSERT INTO {table} ({', '.join(row)}) "  # noqa: S608 (fixed table names)
            f"VALUES ({', '.join(':' + c for c in row)})"
        ),
        row,
    )


def _match_row(match: ParsedMatch, target_column: str) -> Row:
    return {
        target_column: match.target_id,
        "score": match.score,
        "confidence": match.confidence.value,
        "source_text": match.source_text,
        "rule_id": match.rule_id,
    }


def _match(row: Row, target_column: str) -> ParsedMatch:
    return ParsedMatch(
        target_id=row[target_column],
        score=row["score"],
        confidence=Confidence(row["confidence"]),
        source_text=row["source_text"],
        rule_id=row["rule_id"],
    )


def _source_row(ref: SourceRef) -> Row:
    return {"source": ref.source.value, "source_id": ref.source_id}


def _source(row: Row) -> SourceRef:
    return SourceRef(source=Source(row["source"]), source_id=row["source_id"])


def _student_row(s: Student) -> Row:
    return {
        "student_id": s.student_id,
        **_source_row(s.source),
        "display_name": s.display_name,
        "family_id": s.family_id,
        "family_name": s.family_name,
        "family_email": s.family_email,
        "parent_contact_name": s.parent_contact_name,
        "active": int(s.active),
        "started_on": _iso(s.started_on),
        "inactive_on": _iso(s.inactive_on),
    }


def _student(r: Row) -> Student:
    return Student(
        student_id=r["student_id"],
        display_name=r["display_name"],
        family_id=r["family_id"],
        family_name=r["family_name"],
        family_email=r["family_email"],
        parent_contact_name=r["parent_contact_name"],
        active=bool(r["active"]),
        started_on=_date(r["started_on"]),
        inactive_on=_date(r["inactive_on"]),
        source=_source(r),
    )


def _invoice_row(i: Invoice) -> Row:
    return {
        "invoice_id": i.invoice_id,
        "family_id": i.family_id,
        "student_id": i.student_id,
        "invoice_number": i.invoice_number,
        "issued_on": i.issued_on.isoformat(),
        "due_on": _iso(i.due_on),
        "amount_cents": i.amount_cents,
        "currency": i.currency,
        "void": int(i.void),
        **_source_row(i.source),
    }


def _invoice(r: Row) -> Invoice:
    return Invoice(
        invoice_id=r["invoice_id"],
        family_id=r["family_id"],
        student_id=r["student_id"],
        invoice_number=r["invoice_number"],
        issued_on=date.fromisoformat(r["issued_on"]),
        due_on=_date(r["due_on"]),
        amount_cents=r["amount_cents"],
        currency=r["currency"],
        void=bool(r["void"]),
        source=_source(r),
    )


def _reminder(r: Row) -> Reminder:
    return Reminder(
        dedupe_key=r["dedupe_key"],
        kind=ReminderKind(r["kind"]),
        subject_id=r["subject_id"],
        due_on=date.fromisoformat(r["due_on"]),
        outcome=ReminderOutcome(r["outcome"]),
        attempted_at=datetime.fromisoformat(r["attempted_at"]),
        message_id=r["message_id"],
    )


def _review_rule(
    conn: Connection, issue_key: str | None
) -> tuple[ReviewDecision, str | None] | None:
    """The remembered decision for ``issue_key``, if any."""
    if issue_key is None:
        return None
    row = conn.execute(
        text("SELECT decision, target_id FROM review_rules WHERE issue_key = :k"),
        {"k": issue_key},
    ).first()
    return (ReviewDecision(row[0]), row[1]) if row else None


def _checked_months(months: Sequence[date]) -> tuple[date, ...]:
    if not months:
        raise ValueError("tick at least one month")
    if any(m.day != 1 for m in months):
        raise ValueError("months must be first days of months")
    return tuple(sorted(set(months)))


def _with_corrected_months(
    event: InvoiceSentEvent,
    corrections: Mapping[str, tuple[date, ...]],
    counts: Mapping[str, int] | None = None,
) -> InvoiceSentEvent:
    """Apply the manager's answers: months for an email whose invoices named none, and
    an invoice count for an email with nothing attached whose invoices were sent."""
    update: dict[str, object] = {}
    months = corrections.get(event.email_message_id)
    if months and not event.billing_months:
        update["billing_months"] = months
    count = (counts or {}).get(event.email_message_id)
    if count and not event.invoice_attachments:
        update.update(invoice_attachments=count, unnamed_invoice_count=count)
    return event.model_copy(update=update) if update else event
