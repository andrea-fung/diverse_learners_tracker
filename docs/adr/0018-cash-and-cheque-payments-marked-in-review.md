# 0018. Mark cash and cheque payments from the Review queue

- **Status:** Accepted
- **Date:** 2026-12-10

## Context

- Some families pay by cash or cheque. No email is sent, so the tracker can't see the
  payment (ADR 0016), and their months would stay unpaid forever.
- Their invoices are still emailed, so the usual "invoice not sent" checks apply to
  them.
- The dashboard's only writes are review decisions (ADR 0011). A separate Payments tab
  would be a new kind of form to build and maintain.
- One family pays this way today.

## Decision

1. **The families are listed in `config/payment_method.yaml`** (`cash_or_cheque`, each
   with a TutorBird `family_id` and a `note` for the manager). The file is personal and
   gitignored, like `staff.yaml`: a new data home starts from the fictional
   `payment_method.example.yaml`, and `home update-rules` never touches it. No file
   means everyone pays by e-transfer. `invoice-tracking families` lists the family IDs;
   `config-check` warns about an ID that isn't a known family.
2. **Reconcile adds a "Cash/cheque payment" review item** for each listed family
   (household, ADR 0015) and invoice month that is sent and not yet paid, from
   `dashboard.first_month`. One item covers all siblings. Its review ID is
   `manual_review:cash_payment:<household>:<YYYY-MM>`. Items no longer needed (marked
   paid, paid by e-transfer) are closed as superseded.
3. **The card asks one thing: Paid.** No date received, method or amount is asked
   (decided 10 Dec 2026). Clicking it marks the month paid in full. The mark is stored
   in `cash_payments` (schema v18: household, billing month, the day it was marked),
   apart from the review item.
4. **Not paid yet:** the card stays in the queue until it's marked.
5. **A marked month is PAID on the Invoices matrix**, like a month paid by e-transfer.
   The family's students show "(cash/cheque)" after their name.
6. **Undo:** not in the dashboard (the "Paid by hand" list was removed on 11 Dec 2026).
   The developer can call `undo_cash_paid`, which deletes the
   mark and puts the card back in the queue (pending) at once. The reconcile run
   straight after closes it if the month was paid by e-transfer meanwhile.
7. **An e-transfer from a listed family still counts** as usual: a family can pay both
   ways.
8. **A family taken off the list keeps its unanswered cards** (decided 11 Dec 2026).
   Those months were sent while it paid by cash or cheque. Closing the cards would
   leave a month paid in cash showing unpaid, with no way to mark it. The cards stay,
   labelled **Former cash/cheque family**, with two answers: **Paid**, or **Not paid
   by cash/cheque** (closed for good, as rejected; the month shows paid once an
   e-transfer pays it). They also close by themselves if an e-transfer pays the month.
   The family's later months get no card. Not kept: a card whose household ID is no
   longer a household's own (merged into another household, ADR 0015); that
   household's own cards replace it.

## Consequences

- Cash and cheque months turn green with one click, and the queue doubles as the list of
  what they still owe.
- With no amount stored, a partial cash payment can't be recorded: the month is either
  paid or not.
- The tracker doesn't know when the money actually came, only when it was marked.
- Marks are per database. Marks made on the development Mac stay there (DESKTOP_APP.md
  section 12): mark payments on the real tracker's Mac.
- Schema v17 first stored the date received and the method. A database upgraded then is
  rebuilt by the v18 migration, keeping its marks.

## Alternatives considered

- **A Payments tab with a form** (amount, date, method): more to build and a new kind
  of write. Not needed for one family. Decided against 9 Dec 2026.
- **Recording the payment in TutorBird and syncing it:** needs the unused *Payment
  Added* Zap (ADR 0016), and the payment would still be entered by hand, in TutorBird
  instead of the tracker.
- **Asking the date received and cash or cheque** (first build): the manager didn't need
  them. Removed 10 Dec 2026.
- **Listing the families in `rules.yaml`:** `home update-rules` replaces that file, and
  the list names real families.
