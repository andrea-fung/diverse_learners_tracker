# 0016. Read payments from Interac e-transfer email headers

- **Status:** Accepted (amends [0005](0005-fuzzy-matching-and-review-queue.md) and
  [0009](0009-macos-calendar-via-eventkit.md))
- **Date:** 2026-12-10

## Context

- Families pay by Interac e-transfer, and staff are paid by e-transfer from the
  business's Beem Credit Union account. Each payment sends the manager an email from
  Interac.
- The Zaps feed TutorBird's invoices and students to the tracker (ADR 0002). TutorBird's
  *Payment Added* trigger isn't used (decided Dec 2026), so the tracker gets no payments
  from TutorBird.
- ADRs 0005 and 0009 planned to read staff payments from "paid" notes in the manager's
  calendar. Those notes were never written consistently and were never built.
- The tracker already reads sent invoice emails through the Gmail API with headers only
  (ADR 0010, docs/PAYMENTS.md decision 2): no body is ever read.
- A check of 186 days of real mail (9 Dec 2026, counts only) found 89 Interac emails:
  73 family payments, 15 Beem confirmations and one registration notice. Every subject
  carries the amount, and all but one carry an `X-PaymentKey` header, unique per
  transfer.

## Decision

1. **Only Interac emails count as payments.** A Gmail search in `matching_rules.yaml`
   (`payments.query`, `-in:sent from:payments.interac.ca`) picks them out. No other
   email, even from a family, is treated as a payment.
2. **Headers only, as for invoices.** The parser (`parsers/payment_parser.py`) uses the
   From display name, Reply-To, subject, date, `X-PaymentKey` and `X-MessageType`. The
   body is never read.
3. **The sender decides the kind:**
   - **Beem Credit Union** is a staff payment (`StaffPayment`). The staff member is the
     name after "transfer to" in the subject, matched to `staff.yaml` (`name` or
     `payee_names`). The email's date is the deposit date.
   - **Anyone else** is a family payment (`FamilyPayment`). The family is found by
     Reply-To (a family email in TutorBird), then by the payer's first and last name
     against the parents on file (`PayerDirectory`).
4. **The amount comes from the subject**, including amounts like `$1,234.56`.
5. **A transfer is stored once.** The `X-PaymentKey` is kept, and a key seen before is
   skipped, across staff and family payments.
6. **Anything uncertain goes to review (ADR 0005):** a payee not in `staff.yaml`
   ("Staff payment"), or a payer matching no family or several ("Payer not on file",
   "Payer matches several families"). Each answer is remembered for that name in
   `review_rules`. A family payment can be answered "not a family", which is also
   remembered.
7. **Family payments pay TutorBird's invoices by amount, oldest billing month first**
   (`family_pay_findings`). A month is paid when all its invoices are, within
   `invoices.payment_tolerance`. Payments made before the family's first tracked
   invoice was emailed are ignored (docs/PAYMENTS.md section 6.3).
8. **The calendar is still read through EventKit (ADR 0009)**, but for the lessons each
   staff member taught, not for payments (ADR 0017).

## Consequences

- Payments are found with no manual entry, for e-transfers. Cash and cheque payments
  are invisible to email and are marked by hand (ADR 0018).
- Anything only in the body (a message, a memo naming the months paid for) isn't
  available. Since every subject has the amount, a "which months does this payment
  cover?" question isn't needed (docs/PAYMENTS.md section 6.3).
- Each new payer needs one answer in the Review queue, unless their Reply-To or name is
  already on file. The real mail had 14 such payers.
- The tracker depends on Interac's subject wording and sender name. If they change, the
  parser stops recognising payments. The amounts on the dashboard would then stop
  moving, which is visible.
- Not yet seen on real mail: what claiming a "Claim your deposit!" transfer sends, and
  what an expired or cancelled one looks like (docs/PAYMENTS.md section 11). The
  `X-PaymentKey` guard should stop a second email for the same transfer being counted.
- Invoices exist only from when the TutorBird invoices Zap started, so older payments
  don't pay anything.

## Alternatives considered

- **Calendar "paid" notes** (ADRs 0005, 0009 as first written): free text, often missing
  and only for staff. Replaced.
- **Bank statement export (CSV):** complete, but manual every time, and it holds far
  more personal financial data than the tracker needs.
- **Reading the email body:** would give memos and sometimes the months paid for, but
  breaks the headers-only rule (ADR 0008, docs/PAYMENTS.md decision 2). The subject was
  enough.
- **A payments Zap from TutorBird (*Payment Added*):** not used (ADR 0002). It would only
  cover payments someone records in TutorBird, and never staff pay. The e-transfer
  emails arrive for every payment, staff and family, with nothing extra to set up.
