# 0013. Track invoices per family by counting active siblings

- **Status:** Amended by [0014](0014-match-invoices-per-student-by-attachment-name.md):
  invoices are now matched per student from attachment names first; this family count
  is the fallback. Amended by [0015](0015-group-families-by-email-address.md): a
  "family" is a household grouped by email address as well as family ID.
- **Date:** 2026-11-20

## Context

- TutorBird issues **one invoice per student**, and many families have siblings.
- The Zapier invoices Table (ADR 0002) has a `Family ID` but **no student field**, and the
  TutorBird "New Invoice" trigger offers nothing per student.
- The manager sends **one email per family per cycle, with one invoice attachment per active
  student**, so email evidence is family-level too.
- Schedules are per student (siblings can be invoiced on different days), so "which child is
  this invoice for?" can't be answered from Zapier or Gmail.

## Decision

Reconcile **per family, by counting** (full rule in `services/reconciliation.py`):

1. A student counts toward a due date only if they were **active** on it
   (`Student.was_active_on`). In practice "Date Started" and "Inactive Date" are blank
   (Dec 2026), so the student's **Status** decides: Active counts, inactive doesn't. If a
   date is ever filled in, it is used.
2. Each family due date has `expected` = active siblings due that date.
3. Each due date owns a window `[d - early_days, next_d - early_days)`. `found` = invoice
   attachments in the family's accepted invoice emails inside it
   (`invoice_attachment_patterns` in `config/matching_rules.yaml`).
4. `found < expected` → overdue (after `reminder_delay_days`). The finding stores the siblings,
   `expected` and `found`, so the reminder says e.g. "Example Family (Alex, Jamie): 1 of 2
   invoices due 1 Nov not sent".

Single-student families behave exactly as before (expected = 1).

## Consequences

- Fully automatic; no per-invoice manual step.
- Reminders name the family and the siblings due, not the one child whose invoice is missing.
  If attachment filenames turn out to name the student or invoice number, per-student
  matching can be added later on top of this.
- `Invoice.student_id` is optional and left empty: the Zapier Table doesn't name the student,
  and there is no CSV import from the TutorBird export that does (Dec 2026).
- An invoice email with no invoice attachment goes to the review queue.
- Findings are keyed `(family_id, scheduled_on)`; reminder dedupe keys use the family ID.

## Alternatives considered

- **Review queue per invoice:** the manager picks the child for every multi-student invoice.
  Exact, but manual work every cycle for many families.
- **Match by amount:** guess the child from the amount vs each sibling's lesson price. Breaks
  when siblings pay the same rate.
- **CSV enrichment:** join each Zapier record to a manual CSV export that names the student.
  Accurate, but needs a manual export each cycle.
