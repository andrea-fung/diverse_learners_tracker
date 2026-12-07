# 0014. Match invoices per student by attachment name, count per family as fallback

- **Status:** Accepted (amends [0013](0013-track-invoices-per-family.md))
- **Date:** 2026-12-02

## Context

- ADR 0013 counted invoices per family because neither Zapier nor the email subject says
  which child an invoice is for.
- 36 real sent emails (headers and attachment filenames only; read Nov 2026) show every
  invoice attachment is named `Invoice to <student>_<Month> <Year>.pdf`, with small
  variations: no space before the year, a space after the underscore, no year, no "to",
  or a ` (1)` copy suffix. All 23 invoice attachments named a student and a month.
- The emails also showed:
  - one attachment per child per month;
  - emails covering two months ("Invoice for August and September");
  - invoices often sent weeks after the billing month.

  Counting per family by sent-date window handles all three poorly.

## Decision

Match **per student first**; count per family only for what is left (full rule in
`services/reconciliation.py`).

0. An email is an invoice email if any attachment matches `^invoice.*\.pdf$`, whatever
   the subject (real invoice emails include "October 2026" and no subject). Replies
   (`Re:`) with no invoice attachment are skipped. A non-reply with an invoice-like
   subject but no invoice attachment goes to review.
1. The parser reads each invoice attachment's filename
   (`invoice_attachment_name_patterns` in `config/matching_rules.yaml`, rule
   `invoice_to_student_month`). If it names a student who confidently matches a known
   student (recipient family first), it becomes a `StudentInvoiceSent` for that student
   and billing month. A filename without a year takes the most recent such month.
2. Each due date bills for a month (`invoices.billing_month` in `config/rules.yaml`,
   default `previous`: due Nov 1 bills October). A student is resolved for a due date if
   an attachment names them and that month, whenever it was sent. On time if sent by the
   due date, else late.
3. Attachments that name no known student (unnamed, or the name didn't match) count
   toward the family, exactly as in ADR 0013. This applies only to the students still
   unresolved after step 2. If no such attachment was sent in the window, the missing
   students are known exactly and get their own findings.

4. Each invoice email must carry **active students x months** invoices. The email's
   months come from its invoice filenames and its subject ("Invoice for August and
   September"). For each month, expected = the family's students active and due on
   the date(s) billing it; summed over the months. An `InvoiceEmailCheck` records
   expected, found and (when attachments are named) the missing (student, month)
   pairs. It shows on the dashboard but sends no reminder of its own, because the
   missing invoice is already overdue from step 2 or 3.
5. Unnamed invoices are credited by month whenever possible. One whose own filename
   gives a month counts toward that month. One with no month counts toward the
   email's months (from the subject or other filenames), oldest month first. Only an
   email with no month anywhere falls back to the send-date window.

Findings carry a `level` (`student` or `family`). Reminders name the student when they
can ("Alex (Example Family): October invoice due 1 Nov not sent"), and the family plus
the remaining siblings otherwise.

## Consequences

- Most reminders now say which child's invoice is missing.
- Multi-month emails and late sends credit the right month.
- New table `student_invoice_events`. `invoice_findings` is keyed
  `(level, subject_id, scheduled_on)`. `InvoiceSentEvent` is now a per-email summary:
  `invoice_attachments`, `unnamed_invoice_count` and `billing_months`. New table
  `invoice_email_checks`.
- Attachment filenames contain student names: personal data, never logged
  (`attachment_name` is in the redaction list).
- Depends on the manager keeping the filename convention. A change in TutorBird's or the
  manager's naming silently shifts invoices to the family fallback, so it degrades
  safely rather than failing.
- A student can have several due dates billing the same month (weekly, every n weeks;
  semi-monthly too, but it is disabled since Dec 2026). For now one invoice per student
  per billing month covers all of them (Dec 2026); matching the k-th due date to the
  k-th attachment is a later feature.
- Unnamed attachments are still credited only to their send window (a TODO in
  `reconciliation.py`).

## Alternatives considered

- **Family counting only (ADR 0013):** works without filenames, but can't say which child
  is missing and misattributes multi-month and late emails.
- **Open the PDFs and read the invoice:** more exact (invoice number, period), but needs
  attachment bodies, which means a wider Gmail read and more personal data handled. The
  filename already carries what is needed.
