# Payments: from families, and to staff

**Status (10 Dec 2026): staff payments built; family payments built.**

- **Built (steps 1–4):** staff pay is checked end to end: lessons from the calendar,
  Beem confirmations from Gmail, and each staff member's running balance on the Staff
  payments tab (section 5; periods and staff reminders dropped 10 Dec 2026).
- **Built (step 5):** families' e-transfers are stored with the family that paid,
  found by Reply-To or payer name, or answered in the Review queue (sections 6.1, 6.2).
- **Built (step 6):** e-transfers pay the family's TutorBird invoices by amount, and a
  sent month the family has paid turns green (PAID) on the Invoices matrix (6.3, 9).
- **Built (step 7, 10 Dec 2026):** cash and cheque families, marked **Paid** from a
  "Cash/cheque payment" card in the Review queue (sections 7 and 8).
- **Done (step 8, 10 Dec 2026):** ADRs 0016–0018, docs and checklist. Nothing is left
  to build; section 11 lists what's still to check on real mail.

Section 1 is what was asked for. Section 2 lists the decisions, all confirmed on 9 Dec
2026. Section 11 lists what's still open. Section 12 is the order of work.

## 1. The plan as requested

- **Families pay by e-transfer.** Each payment arrives as an email to the manager.
- **Some families pay by cash or cheque.** They are listed explicitly. Their payments are
  marked by hand: once their invoice is sent, a review item waits until the manager
  clicks **Paid** (decided 9 Dec 2026).
- **Staff are always paid by e-transfer.** Each payment produces a confirmation email
  to the manager.
- **Who an e-transfer email belongs to is decided by its sender:**
  - **Sender is Beem Credit Union:** a staff payment confirmation. The staff member is
    found by their **first and last name in the subject**. The **date the email was sent**
    is the payment date (it pays off their oldest unpaid lessons, section 5.2).
  - **Any other sender:** a family payment. The **sender name must contain the first and
    last name** of someone in a student's family.
  - **No match:** a review item in the dashboard's **Review queue** asks the manager
    whether the payer belongs to a student's family. If yes, a **drop-down** links the
    payer to a family.

## 2. Decisions

**Confirmed (9 Dec 2026):**

1. **Only e-transfer emails count.** A Gmail search (in `matching_rules.yaml`) picks out
   e-transfer notifications and Beem confirmations. Other email, even from a family, is
   never treated as a payment.
2. **Email headers only.** The tracker reads the sender (name and address), Reply-To,
   subject, date and attachment names, as for invoices. It never reads the email body. Anything only in
   the body (a message, sometimes the amount) isn't available.
3. **Staff payments come from Beem emails, not calendar notes.** This replaces the
   planned "paid" notes ([ADR 0009](adr/0009-macos-calendar-via-eventkit.md)), which were
   never built. The Calendar is still synced, but for a different purpose: the
   **lessons each staff member taught**, which decide what they should be paid
   (decision 12).
4. **A family payment is matched to invoices by amount, oldest first.** It uses
   TutorBird's invoice amounts (the invoices Table). When the amount can't be known from
   the headers, the manager is asked which months it covers.
5. **"Paid" is decided per family and month.** The invoices Table carries the family,
   not the student (ADR 0013). A month is **paid** when all of that family's invoices
   billing that month are paid. Then every sibling's cell for that month turns green.
6. **The cash/cheque list is a personal config file, `config/payment_method.yaml`.** It
   is not in `rules.yaml`, because `home update-rules` replaces that file. Like
   `staff.yaml`, it starts from a fictional example and is never overwritten.
7. **No Payments tab.** Cash and cheque payments are marked from the **Review queue**: a
   "Cash/cheque payment" item appears once the family's invoice for a month is sent, and
   the manager clicks **Paid** when the money arrives (section 8). Saving a review
   decision is already what the dashboard does, so there's no new kind of write.
8. **Answers about payers are remembered.** "This payer is the Smith family" and "this
   payer isn't a family" are remembered, so the next payment from them is matched without
   asking, like recipient answers today (`review_rules`).
9. **No reminders for unpaid family invoices.** Unpaid shows on the dashboard only.
   **None for staff pay either** (revised 10 Dec 2026): it has no due date, so the
   dashboard shows what's owed (section 5.2).

10. **Staff pay is a running balance, not pay periods** (revised 10 Dec 2026). Staff
    are paid about twice a month, on a weekend near the 1st and the 15th, but a payment
    is never tied to a period: every lesson adds what it's worth, every payment pays off
    the oldest unpaid lessons (section 5.2).
11. **Cash and cheque families' invoices are still emailed**, so the usual "invoice not
    sent" checks apply to them (confirmed 9 Dec 2026; section 7).

12. **Pay is checked by amount, not by counting confirmations** (confirmed 9 Dec 2026).
    A Beem confirmation can pay any amount. What each staff member is owed is **hours
    taught × their hourly wage**. The
    hours come from the lessons in the synced calendar: each lesson is its own event,
    its length is the time worked, and its title names the **staff member** who taught
    it (the calendar setting was changed 9 Dec 2026; before that it named only the
    student, and staff were going to be found from assigned students). Each staff member has **one
    hourly rate** (in `staff.yaml`). Payments pay off lessons by amount, oldest
    first (sections 5.2 and 5.4).

## 3. Where the emails come from

### 3.1 What the emails look like

Checked on 4 real samples in `data/samples/etransfers/` (9 Dec 2026: 3 family payments,
1 Beem confirmation), headers only. Names and amounts below are placeholders.

| | Family e-transfer | Beem staff confirmation |
|---|---|---|
| From name | The payer, in capitals: `JANE Q SAMPLE` | `Beem Credit Union` |
| From address | `notify@payments.interac.ca` | `catch@payments.interac.ca` |
| Reply-To | The payer's name and their own email (or a bank relay address) | `Beem Credit Union`, at `memberdirect.net` |
| Subject | `Interac e-Transfer: You've received $150.00 from JANE Q SAMPLE and it has been automatically deposited.` | `Interac e-Transfer: Your $400.00 transfer to ALEX TUTOR has been successfully deposited.` |

What this settles:

- **Every payment email comes from Interac** (`payments.interac.ca`), so the sender's
  **address can't tell staff from families**. The **display name** can: "Beem Credit
  Union" for staff confirmations, the payer's name otherwise. This is the plan in
  section 1.
- **The payer's name is the From display name**, and the same name is in the subject.
  It's in capitals, and can have more than two words (middle names, or a business
  name with a number in it).
- **The amount is in every subject**, as `$` and two decimals.
- **The staff member's name is in the Beem subject**, after "transfer to", in capitals
  (first and last name).
- **Families' payments arrive auto-deposited**, one email per payment ("has been
  automatically deposited").
- **A transfer that isn't auto-deposited** has a different subject (seen 9 Dec 2026):
  `Interac e-Transfer: JANE Q SAMPLE sent you $150.00. Claim your deposit!`. The payer's
  name and the amount are in it too, so it counts as a family payment, dated when the
  email was sent.
- **Reply-To can hold the payer's own email:** in 1 of the 3 family samples it was a
  family email on file. In another it was a bank's relay address, which matches
  nobody.
- **Name matching alone isn't enough:** 1 of the 3 payers contains a parent contact's
  first and last name. The other two need the "Payer not on file" review the first
  time, then they're remembered. Payers are often the parent who isn't Parent Contact 1
  in TutorBird, or a joint or business account.

### 3.2 Reading them

- **Mailbox:** the same business mailbox the tracker already reads (the manager's). The
  Gmail sign-in already has `gmail.readonly`, which covers received mail. No new scope.
- **Search:** besides the sent-invoice search (`in:sent (invoice OR statement OR bill)`),
  a second search finds received payment emails, set in `matching_rules.yaml`:

  ```yaml
  payments:
    query: '-in:sent from:payments.interac.ca'
    staff_bank_senders: ["Beem Credit Union"]
    staff_subjects:
      - id: staff_deposited
        pattern: '^Interac e-Transfer: Your \$(?P<amount>[\d,]+\.\d{2}) transfer to (?P<name>.+?) has been successfully deposited'
    family_subjects:
      - id: family_auto_deposited
        pattern: '^Interac e-Transfer: You.ve received \$(?P<amount>[\d,]+\.\d{2}) from (?P<name>.+?) and it has been automatically deposited'
      - id: family_claim
        pattern: '^Interac e-Transfer: (?P<name>.+?) sent you \$(?P<amount>[\d,]+\.\d{2})\. Claim your deposit'
  ```

  Built in step 2 (9 Dec 2026): `PaymentEmailRules` in `matching/rules.py`. Every
  pattern has an id (as the other matching rules do) and must have `(?P<amount>…)` and
  `(?P<name>…)`, checked when the config loads. A bank name matches ignoring case and
  spacing. The block is optional: a home whose `matching_rules.yaml` predates it keeps
  working, without reading payments, until `home update-rules` copies the new one.

  An Interac email whose subject matches none of these (a payment request, a cancelled
  or expired transfer, a reminder) isn't counted. It
  is listed in the sync report by count, so new kinds can be added.
- **Window:** like invoice emails, from the last time payments were read minus 7 days,
  but kept separately (`payments_synced_at`, 9 Dec 2026). The first time payments are
  read on a database, even one that has synced before, they're read `lookback_days` +
  `invoices.early_days` back (186 days today), so their history is filled in once. A
  failed payments read doesn't move its window (the next sync retries) and doesn't hold
  back the other emails' `last_sync_at`.
- **Headers kept** (built in step 2): `RawEmail` gains `sender_name` and
  `sender_address` (From), `reply_to`, `payment_key` (`X-PaymentKey`) and `message_type`
  (`X-MessageType`). Only the payments search (`EmailReader.list_payment_emails`) fills
  them; the sent-invoice search still keeps only To and Subject. For payment emails To
  isn't kept, and `sent_at` is when Gmail received the email: the deposit date. Bodies
  are never fetched.

## 4. Telling staff and family payments apart

For each Interac email, in this order:

1. **The From display name is the bank** (`staff_bank_senders`) and the subject matches
   one of `staff_subjects`: a **staff payment confirmation** (section 5).
2. **Otherwise, the subject matches one of `family_subjects`:** a **family payment**
   (section 6).
   The payer's name is the From display name.
3. **Neither:** not a payment (counted in the sync report only).

Names are compared after normalising: case, accents, extra spaces and punctuation are
ignored ("ANA-MARÍA  LÓPEZ" matches "Ana Maria Lopez").

## 5. Staff payments

Built 9 Dec 2026 (step 4). Run `invoice-tracking sync` and `reconcile` (or `run`), then
check the dashboard's Staff pay tab. Staff, wages and payee names can be changed in
the dashboard's Operations tab (11 Dec 2026, [OPERATIONS_TAB.md](OPERATIONS_TAB.md)
section 3); someone who leaves is marked as left, never deleted.

### 5.1 Who was paid

- The name after "transfer to" in the subject must be a staff member's **first and last
  name**, from `staff.yaml` (`name`). The optional `payee_names` list covers a different
  name on the e-transfer (for example a legal name). The calendar `aliases` ("AF", "Andy") are too loose for
  this and aren't used.
- **A staff member found:** matched, high confidence. A confirmation only ever pays one
  person (confirmed 9 Dec 2026).
- **No staff member found:** a **Staff payment** review item (the kind already exists in
  [REVIEW_QUEUE.md](REVIEW_QUEUE.md) section 7). The manager picks the staff member from a
  drop-down, or marks it "not a staff payment". The answer is remembered for that name,
  so later confirmations to it are matched without asking.

### 5.2 A running balance, not pay periods

- **Decided 10 Dec 2026**, replacing pay periods (first fixed 1st–14th / 15th–end, then
  briefly the weekend nearest the 1st and 15th). Staff are paid about twice a month, on
  a weekend, but the amounts never lined up with any period exactly, so the tracker
  doesn't use periods at all.
- **Every lesson adds what it's worth** (minutes × hourly wage, section 5.3) and **every
  payment** (a Beem confirmation, section 5.4) **pays off the oldest unpaid lessons
  first**. What's left is the balance: owed, or credit if they were paid ahead.
- **Counted from `reconciliation.start_on`** (1 Sep 2026), lessons and payments alike,
  up to today.
- **No due dates, no overdue status, no staff reminders.** The dashboard shows, week by
  week, which lessons are paid (section 9).
- `rules.yaml`:

  ```yaml
  staff_payments:
    # A balance within this much of zero counts as fully paid (rounding).
    amount_tolerance: 1.00
    # Lesson minutes -> minutes charged (section 5.3).
    charged_minutes:
      50: 60
  ```

### 5.3 What each staff member is owed

- **Hours taught**, from the synced calendar(s) (`INVOICE_TRACKING_CALENDAR_NAMES`):
  - **Where the lessons are** (9 Dec 2026): TutorBird syncs the lessons to a **Google
    Calendar**, one event per lesson. **That one calendar holds every staff member's
    lessons.** Its name goes in `INVOICE_TRACKING_CALENDAR_NAMES`
    in the data home's `.env` (not in the repo: the name includes a person's name). The
    tracker reads it through macOS Calendar (EventKit, ADR 0009), so on the real
    tracker's Mac the Google account must be added in Calendar (System Settings →
    Internet Accounts), with that calendar ticked.
  - **Each lesson names who taught it** (calendar setting changed 9 Dec 2026). The
    titles TutorBird writes:
    - **One student:** `First Last (Lesson with Staff Name)`.
    - **Several students:** `2 Students (Lesson with Staff Name)` (any number), with the
      students in the notes. A group lesson counts **once**.
    - **Cancelled:** `(Absent) First Last (Lesson with Staff Name)`. `(Cancelled)` is
      treated the same. **Billable (counted toward pay) unless TutorBird's attendance
      says "Absent, notice given"** (decided 9 Dec 2026, below).
    - **The old format**, `First Last (Lesson)` with no staff name, may still appear on
      events from before the change: it goes to review (below).
    - Any other title isn't a lesson and is skipped, as are all-day events.
  - **Who taught it:** the staff name in the title is matched to `staff.yaml`, its `name`
    or `aliases`, ignoring case, accents, punctuation and spacing. Students aren't needed
    to work out who taught a lesson, so `staff.yaml` has no student lists (removed 9 Dec
    2026).
  - **The owner's lessons are skipped** (decided 9 Dec 2026): the owner teaches them and
    isn't paid through the tracker. The owner's name, as the calendar shows it, goes in
    `staff.yaml` as `owner_names` (personal, never in the repo); `config-check` warns if
    it's missing.
  - **The time worked is the event's length** (end minus start).
  - A lesson counts from its **start date**. Only lessons that have already started
    count.
- **`staff.yaml`** (personal, never in the repo):

  ```yaml
  owner_names: ["Pat Owner"]
  staff:
    - staff_id: "staff-001"
      name: "Alex Tutor"
      hourly_wage: 25.00
  ```

- **When a lesson can't be placed**, a review item asks "Which staff member taught
  this?", with a drop-down of staff and "the owner" (and "not a lesson"):
  - the title names **someone not in `staff.yaml`** (or a name shared by two people);
  - the title names **no teacher** (the old format).

  The answer counts for that lesson only. A name that keeps coming up should be added to
  `staff.yaml` (as a staff member or an alias).
- **Checking it:** `invoice-tracking lessons [--days N]` reads the calendar and shows each
  staff member's lessons and hours, the owner's lessons, absences and anything to review.
  It saves nothing. Run it from **Terminal.app**: macOS gives calendar access (Full
  Access; there is no read-only option) to the app running the command, and the tracker
  only reads.
- **Hourly wage:** one rate per person in `staff.yaml` (above).
  A staff member with lessons but no `hourly_wage` is flagged by `config-check`, and
  their balance shows "wage not set" rather than an amount.
- **Each lesson is worth its minutes × wage**, rounded to the cent. **A 50-minute
  lesson is charged as 60 minutes** (decided 10 Dec 2026; `staff_payments.charged_minutes`
  in `rules.yaml`, lesson length → minutes charged). Other lengths are charged as they
  are. This matched the bank: three 50-minute lessons at $60/h were paid $180.
- **The calendar can change after a payment** (a lesson added or cancelled late). The
  balance is recalculated on every reconcile, so it can move from paid up to owed, or
  to credit, and the dashboard shows it.

### 5.4 Matching payments to lessons

- **The payment date is the deposit date** (decided 9 Dec 2026): the date of the Beem
  email, which Interac sends when the staff member deposits the money. It's the only
  date in the headers (`Date`, `X-Date` and `Received` all give the same moment; the
  subject has none). With auto-deposit, that's when the transfer was sent.
- **Payments pay off lessons oldest first, by amount** (`staff_balance` in
  `services/reconciliation.py`):
  - A lesson is **paid** once payments cover it; a payment can pay many lessons, and a
    lesson can be paid by two payments.
  - Lessons not covered yet are **unpaid**; a week is **paid** once all its lessons
    are. A balance within `amount_tolerance` of zero counts as paid up (rounding).
  - Payments beyond everything owed are **credit**. No review item: an advance or a
    bonus is normal, and the dashboard makes it visible.
  - **Wage not set:** the staff member has no `hourly_wage`, so nothing can be owed;
    their hours and payments still show.
- Lessons and payments before `reconciliation.start_on` aren't counted, so a payment for
  work before the tracker's data doesn't show as credit.
- **Absent lessons** (`(Absent) …`, decided 9 Dec 2026): billable, so counted toward
  pay, unless TutorBird's attendance says "Absent, notice given". The attendance comes
  from a third Zapier Table, `Tutorbird_attendance` (columns `event_id`, `student_id`,
  `family_id`, `event_date`, `attendance`; `INVOICE_TRACKING_ZAPIER_TABLE_ATTENDANCE`),
  read whole on every sync. A row belongs to an absent lesson when its student (by
  name, the students Table vs. the lesson title, or a group lesson's notes) and its date
  (as written, or in local time) match. A group lesson isn't paid only if every student
  gave notice. No attendance Table, or no matching row: billable. The calendar decides
  which lessons are absent; attendance only decides whether an absence is paid. An
  absent lesson whose teacher isn't in `staff.yaml` still isn't counted (not reviewed).

## 6. Family payments by e-transfer

**Who paid (6.1, 6.2): built 9 Dec 2026 (step 5).** Each sync stores the family
e-transfers it reads (`family_payments`, one per email, with the amount, date and payer
name), with their family once known. **Which invoices they pay (6.3): built 9 Dec 2026
(step 6).**

On the real mail (9 Dec 2026, 73 family e-transfers in the last 186 days, counts only):
36 matched by Reply-To, 3 by the payer's name, and 34 from 14 different payers need a
one-time answer in the Review queue (no payer matched several families).

### 6.1 Who paid

The payer name is matched to families, in this order:

1. **A remembered payer** (an earlier review answer): that family, or "not a family".
   Built with the review queue's issue keys (`family_payer:<payer name>`, stored in
   `review_rules`), so there's no separate payer table.
2. **The Reply-To address is a family email on file:** that family. This is the same rule
   as for invoice recipients (ADR 0015). The From address is always Interac's, so it's
   never used.
3. **The payer name contains a family's first and last name.** "Family name" means the
   parent contact (Parent Contact 1, first and last) from TutorBird, or the family
   account name. Both words must appear in the payer name, in any order, so a middle
   name doesn't stop a match ("JANE Q SAMPLE" contains "Jane Sample"). Case, accents
   and punctuation are ignored. A name on file of one word is too weak and isn't used.
4. **Exactly one family:** matched. **Several** (for example two households with the
   same parent name): a review item whose drop-down lists only those families. **None:**
   the review flow below.

### 6.2 Review: "Payer not on file"

A new review item kind, in the Review queue ([REVIEW_QUEUE.md](REVIEW_QUEUE.md)
section 9), with "Payer matches several families" for the several case:

- **The email card:** who sent it (the From name; the address is always Interac's),
  the amount, the date received and the subject.
- **Question 1: "Is <payer name> paying for a student's family?"**
  - **Yes:** a drop-down of families, shown by parent name with the students' names.
    Saved as this payment's family, and remembered for this payer name.
  - **No:** saved as "not a family payment". It's ignored, and future payments from this
    payer are ignored too.
- After saving, reconcile re-runs (as for every card), so the Invoices matrix updates
  at once.
- **Closed automatically** if a later sync finds the family itself (e.g. the payer's
  address was added in TutorBird).

Remembered answers can be undone later from a Settings screen (DESKTOP_APP.md section 9).
Until then, they're rows in the database.

### 6.3 Which invoices a payment covers

1. **The amount is known** (from the subject): it pays the family's **unpaid TutorBird
   invoices oldest first**, by amount. Each invoice's billing month comes from its
   start date (or due date and `invoices.billing_month`).
   - Exactly enough for N invoices: those are paid.
   - **Less:** the oldest invoice not fully covered is **partly paid**, and stays unpaid
     on the matrix.
   - **More:** the rest is **credit**, used by the family's next invoices.
2. **The amount isn't known:** ~~a review item "Which months does this payment
   cover?"~~ **Not needed** (decided 10 Dec 2026): every e-transfer subject carries the
   amount (section 3.1), so this case doesn't happen.

TutorBird invoices exist only from when the invoices Zap started (no history backfill).

**As built (9 Dec 2026, step 6;** `family_pay_findings` in `services/reconciliation.py`):

- Per household, its accepted e-transfers (found, or answered in review; "not a family"
  never counts) pay its non-void TutorBird invoices **oldest billing month first**, by
  "New charges". The billing month is the invoice's **Start date** month (always the 1st
  on the real Table), else from its due date, else its create date.
- An invoice is paid once covered to within `invoices.payment_tolerance` (1.00 in
  `rules.yaml`). A payment can pay several invoices; several payments can pay one.
- Per billing month: **paid** (all its invoices), **partly paid** (something went to
  it), or **unpaid**. Credit left after the newest month is shown on it.
- **Payments before the tracker's invoices are ignored:** those dated before the
  family's first tracked month was invoiced, meaning the day that month's invoice was
  **emailed** (the earliest accepted invoice email for it, named attachment or family
  email; a resend doesn't move it). With no email found, that month's due date (e.g.
  1 Nov for October) minus `invoices.early_days`.
  - Why the email date: families pay on the day the invoice is emailed, and some pay
    months late, several months at once. Counting from the due date spent such a
    payment for older, untracked months on the tracked ones. On the real data (9 Dec
    2026) one family showed October and November paid with credit, when the November
    invoice was unpaid. A second family's partly paid October became unpaid. The other
    eight came out the same.
  - Trade-off: a family that pays *before* the invoice email has that payment ignored
    for its first tracked month, which shows unpaid. A wrong "unpaid" gets checked; a
    wrong "paid" hides money owed. Later months aren't affected.
  - Never the Zapier "Create date": on the real Table it was 25 Nov to 10 Dec, weeks
    after families had paid.
- Invoices of a TutorBird family with no known student are left out.
- Stored as `family_payment_findings` (schema v13); invoices keep their Start date.
- **"Which months does this payment cover?"** won't be built (decided 10 Dec 2026):
  every e-transfer subject carries the amount, so it isn't needed (section 3.1).

On the real data (9 Dec 2026, before any payer answers): 16 invoices from 10 families,
October and November; most e-transfers in the last 186 days predate them. Expect few
green months until the payer cards are answered and November's invoices are paid.

## 7. Families who pay by cash or cheque

**Built** (step 7, 10 Dec 2026). Families can be added (by name) or removed in the
dashboard's Operations tab (11 Dec 2026, [OPERATIONS_TAB.md](OPERATIONS_TAB.md) section 4).

- **The list:** `config/payment_method.yaml` (personal, gitignored, seeded from
  `payment_method.example.yaml`):

  ```yaml
  # Families who pay by cash or cheque. Everyone else pays by e-transfer.
  cash_or_cheque:
    - family_id: "fml_XXXXXX"   # TutorBird family ID
      note: "Smith"             # for you only: the tracker uses the ID
  ```

  `invoice-tracking families` lists the family IDs with their parent names and students,
  so you can find the ID (and marks the families already listed). `config-check` says
  how many families are listed and warns about an ID that isn't a known family. No
  file at all means everyone pays by e-transfer; a new data home starts from the
  example.
- **What the list changes:**
  - Their payments are marked from the Review queue (section 8), not matched by amount.
  - An e-transfer from them is still matched normally (a family can pay both ways).
- **Their invoices are still sent by email** (decided 9 Dec 2026), so they stay in
  the usual "invoice not sent" checks and reminders. The list only changes how their
  payments are recorded.

## 8. Marking a cash or cheque payment

A new review item kind, **Cash/cheque payment**, in the Review queue:

- **When it appears:** reconcile adds one for each month a cash/cheque family's invoice
  is **sent** (INVOICED on the matrix) and not yet marked paid. One item per family and
  month, covering all siblings. Months before `dashboard.first_month` get none, nor
  does a month already paid by e-transfer. Each reconcile adds the newly sent months
  (the dashboard re-runs reconcile after every decision), and closes cards no longer
  needed (marked paid, or paid by e-transfer).
- **The card:** the family (parent name and students), the invoice month, and the date
  the invoice was first sent. Its review ID is
  `manual_review:cash_payment:<household>:<YYYY-MM>`.
- **Paid:** a single **Paid** button; no date received or method is asked (decided
  10 Dec 2026). It marks that family's month **paid in full**, with no amount: there's
  nothing to match by amount. The cells turn green, and the item leaves the queue. The
  mark is kept in `cash_payments` (schema v17, rebuilt in v18) with the day it was clicked, apart from
  the review item.
- **Not paid yet:** do nothing. The item stays in the queue until it's marked.
- **A mistake:** there is no Undo in the dashboard (removed 11 Dec 2026). A payment
  marked by error is fixed by the developer with `undo_cash_paid`, which deletes the
  mark: the month goes back to INVOICED and the item returns.
- **A family taken off the list** (decided 11 Dec 2026): its unanswered items stay,
  titled **Former cash/cheque family**, since those months were sent while it paid by
  cash or cheque. They have a second answer, **Not paid by cash/cheque** (the family
  will pay that month another way; closed for good). An e-transfer paying the month
  also closes one. The family's later months get no item. Months already marked paid
  stay paid. ([ADR 0018](adr/0018-cash-and-cheque-payments-marked-in-review.md) point 8.)
- Mark payments on the **real tracker's Mac only** ([DESKTOP_APP.md](DESKTOP_APP.md)
  section 12). Marks made on the development Mac stay in its test database.

## 9. Dashboard changes

- **Invoices matrix: green for paid**, which the matrix already reserves:

  | Cell | Colour | Meaning |
  |---|---|---|
  | **PAID** | Green | Sent, and the family's invoices for that month are paid |
  | **INVOICED** | Yellow | Sent, not (fully) paid. Partly paid shows here too |
  | **TODO** | Light red | Not sent: due or overdue |
  | blank | none | Nothing due |

  A cash/cheque family's students show "(cash/cheque)" after their name: their
  yellow cells are waiting for a **Paid** click, not an e-transfer.
- **Staff pay tab** (a matrix since 10 Dec 2026): staff down, weeks across
  (Monday to Sunday, the latest 12 up to the current week: `dashboard.staff_weeks` in
  `rules.yaml`; a staff member with no lessons in them has no row). Each cell
  shows what that week's lessons are worth (hours × wage), **green once every lesson
  that week is paid** (payments pay the oldest lessons first, section 5.4); uncoloured
  while some is still unpaid; blank with no lessons. Hovering a cell shows the hours and
  what's unpaid. The **Staff pay owed** tile adds up everyone's unpaid lessons.
- **Review queue:**
  - built: "Which staff member taught this?" (step 3), "Staff payment", now from
    email instead of the calendar (step 4), and "Payer not on file" / "Payer matches
    several families" (step 5);
  - built (step 7): "Cash/cheque payment";
  - not needed (decided 10 Dec 2026): "Which months does this payment cover?", since
    every e-transfer subject carries the amount (section 6.3).
- **No Payments tab** (decided 9 Dec 2026).

## 10. Code and data changes

Items marked *(built)* are done; the rest are for steps 6 to 8.

- *(built)* **`RawEmail`:** `sender_name`, `sender_address`, `reply_to`, `payment_key`,
  `message_type`; a separate received-payments search (`list_payment_emails`).
- *(built)* **`FamilyPayment`:** keyed on the email ID: payment key, date, amount, payer
  name, the matched households when several, and the match. "Not a family payment" is
  the target `not_a_family`, so the answer can be remembered like any other.
  Remembered payers use `review_rules`, not a separate `PayerAlias` table.
- *(built)* **Cash/cheque marks** (step 7): `CashPayment`, the family and month paid
  in full, with the day it was marked; stored in `cash_payments` (schema v17; v18 dropped the date received and method).
- *(built)* **`StaffPayment`:** keyed on the email ID, with the payment key, deposit date
  and amount.
- *(built)* **Calendar:** the EventKit source and the lesson rules (built in step 3a): the staff
  member named in each lesson's title, and its length. The "paid" note parser is
  dropped.
- **Parsers:**
  - *(built)* `PaymentEmailParser` (bank or family, payer name, amount from the
    subject), and `PayerDirectory` for the family (Reply-To through the household
    index, then the names on file).
- **Reconcile:**
  - *(built)* each staff member's running balance: lessons × wage, payments paying the
    oldest lessons first, the unpaid lessons (`staff_balance`; replaced the per-period
    findings 10 Dec 2026);
  - *(built)* family payment findings per family and billing month: invoiced amount,
    paid amount, status (paid, partly paid, unpaid), credit left over
    (`family_pay_findings`).
- **Storage** (the usual migration in `storage/db.py`):
  - *(built)* `lessons` (schema v9); `staff_payments` keyed on the email, and the new
    staff finding columns (schema v10);
  - *(built)* `family_payments` (schema v11);
  - *(built)* `family_payment_findings`, and invoices' `period_start` (schema v13);
  - *(built)* `staff_balances` replaces `staff_payment_findings` (schema v15), with
    weekly totals (schema v16).
- **Config:**
  - *(built)* `matching_rules.yaml` `payments` (section 3);
  - *(built)* `staff.yaml`: `hourly_wage`, `owner_names` and optional `payee_names`
    (shown in `staff.example.yaml`);
  - new `payment_method.yaml` (personal, with `payment_method.example.yaml`; added to
    `seed_home` and `.gitignore`, never touched by `home update-rules`);
  - *(built)* `rules.yaml`: `staff_payments.amount_tolerance` (the pay period settings
    were removed 10 Dec 2026).
- **Calendar access stays** (Full Calendar Access on the real tracker's Mac, as in
  DESKTOP_APP.md section 12.3). ADR 0009 is updated: the calendar gives lessons
  (hours), not "paid" notes.
- **Privacy** ([ADR 0008](adr/0008-personal-data-and-logging.md)): payer names, amounts,
  wages, hours and pay are payment information. Wages live only in `staff.yaml`.
  - Logs carry counts and IDs only.
  - Review cards show the sender, subject and date, as for invoices.
  - Fixtures are fictional, including the bank: tests set `staff_bank_senders` to a
    made-up name.
- **Docs:**
  - a new ADR "Payments from e-transfer emails" (staff and families, headers only, the
    cash/cheque list, cash/cheque marked from the Review queue);
  - ADR 0009 updated: lessons for hours, not "paid" notes;
  - ADR 0002 updated: family payments are now tracked, from email, still not through
    the *Payment Added* Zap;
  - REVIEW_QUEUE.md: the new review kinds;
  - README;
  - INVOICE_CHECKLIST.md.

## 11. Before building: what's settled, and what's left

**Settled from the samples** (section 3.1, 9 Dec 2026):

- The payer's name is the From display name. The address is Interac's for everyone.
- The amount is in every subject.
- Beem confirmations are told apart by the display name "Beem Credit Union". The staff
  member's name follows "transfer to" in the subject.
- Families' payments arrive auto-deposited, one email per payment; a transfer that
  isn't auto-deposited sends "… sent you $… Claim your deposit!", which counts too.

**Checked on real mail, 9 Dec 2026** (headers only, last 186 days, counts only):

- **The search** `-in:sent from:payments.interac.ca` found 89 emails: 73 family payments
  (72 auto-deposited, 1 "Claim your deposit"), 15 Beem confirmations, and 1 Beem
  "received a request to register" notice, which matches neither pattern and is rightly
  ignored. A wider search for "e-Transfer" or "Interac" found 19 more emails, all from
  ordinary senders (personal addresses, a client business, the company's own domain), none
  with Interac's headers: conversations, not payments. The search is right as planned.
- **Amounts of $1,000 or more** are written `$1,234.56` (16 emails); the pattern handles
  the comma.
- **No duplicates:** every email but one carries an `X-PaymentKey` header, and no key
  appears twice. The parser stores it and skips a key it has seen, as a guard.
- **`X-MessageType`** is 602 for auto-deposited family payments, 608 for Beem
  confirmations, 601 for the register notice, and 2 for the one "Claim your deposit"
  email. The subject patterns stay the rule; the header is a cross-check only.
- **Payer name:** the From display name is used; the subject's name is the same
  (confirmed by you, 9 Dec 2026), so it isn't tried separately.

**Still to check on real mail:**

1. **After claiming a deposit:** only one "Claim your deposit!" email was found, so it's
   not yet known whether claiming it sends a second email that also matches (it would
   count the payment twice; the `X-PaymentKey` guard should catch it if the key is the
   same). Also check what a claim that's never made looks like (an "expired" or
   "cancelled" email), so the payment can be undone.

**Still open, for you:**

- `staff.yaml` on the real tracker's Mac: copy it across when that Mac is set up (it's
  done on this Mac).

- [x] **Are staff paid for an absent lesson?** Answered 9 Dec 2026: yes, unless
      TutorBird's attendance says "Absent, notice given" (section 5.4). Built.

Answered 9 Dec 2026: the lessons come from TutorBird through one Google Calendar that
holds every staff member's lessons. Its titles now name the teacher,
`Student (Lesson with Staff Name)` or `N Students (Lesson with Staff Name)`, so
`staff.yaml` lists the owner's name instead of assigned students (section 5.3). This
Mac's `staff.yaml` was updated (student lists removed, owner name added; backup in
`config/backup/`).

**Later, only if a staff member starts teaching group lessons** (today only the owner
does, 9 Dec 2026):

- [ ] **How are group lessons paid?** The plan counts a group lesson once, at the staff
      member's hourly wage, for its length (section 5.3). If they pay more (per student,
      or a group rate), the wage needs a group rate in `staff.yaml`.

Answered 9 Dec 2026 (staff pay revised 10 Dec 2026: a running balance, section 5.2);
cash and
cheque families' invoices are still emailed (section 7); a Beem confirmation can pay any
amount, so pay is checked against hours × wage (section 5.3).

## 12. Order of work

1. ~~Check real emails~~ (done 9 Dec 2026 on 4 samples, section 3.1). Answer the
   questions still open in section 11.
2. ~~Sender headers on `RawEmail`, and the received-payments search~~ (done 9 Dec 2026;
   no behaviour change: nothing calls the search yet).
3. ~~**Hours taught**~~ (done 9 Dec 2026): the EventKit reader
   (`connectors/calendar/eventkit.py`), the lesson rules (`domain/lessons.py`, staff from
   the lesson title), `owner_names` in `staff.yaml`, `invoice-tracking lessons`, and the
   sync's lesson step: every sync re-reads the last `lookback_days` + `early_days` of the
   calendar into the `lessons` table (schema v9), removes lessons deleted from it, and
   adds a "Which staff member taught this?" review per lesson it can't place
   (REVIEW_QUEUE.md section 8). A calendar failure is reported but doesn't hold back
   `last_sync_at`. The old "paid notes" parser and its `matching_rules.yaml` block are
   gone (an old file's block is ignored). Absent lessons are stored; since 9 Dec 2026
   they count unless the attendance Table says notice was given (schema v12).
4. ~~**Staff payments from Beem**~~ (done 9 Dec 2026):
   - `rules.yaml` `staff_payments`: semi-monthly from the 15th, due 1 day after the
     period ends, `amount_tolerance` 1.00. `pay_periods` in `domain/schedules.py`.
   - `parsers/payment_parser.py`: bank confirmations → `StaffPayment` (amount, deposit
     date, the staff member by `name` or the new `payee_names`); family payments are
     recognised and counted but not stored yet. The sync's payments step reads them
     (`payments.query`), skips a transfer already stored (same X-PaymentKey), and adds a
     "Staff payment" review for an unknown name, remembered per name.
   - Reconcile (`staff_pay_findings`): per staff member and period, minutes × wage,
     payments matched oldest period first by amount, credit, and the statuses (new:
     partly paid, wage not set). Overdue periods get the existing reminder.
   - **Revised 10 Dec 2026:** periods, due dates and staff reminders replaced by a
     running balance per staff member (section 5.2; schema v15).
   - Dashboard: the Staff pay tab (hours, owed, paid, credit, due, paid on,
     status, newest first) and the "Staff payment" card (REVIEW_QUEUE.md section 7).
   - Schema v10: `staff_payments` rebuilt for emails (the calendar version was never
     filled); findings gain hours, owed, paid, credit and payment dates.
5. ~~**Family e-transfers**~~ (done 9 Dec 2026):
   - `parsers/payment_parser.py`: `FamilyPayment` from the subject (amount) and From
     name (payer); the family by Reply-To, then by name (section 6.1).
   - Sync: stored in `family_payments` (schema v11); the X-PaymentKey guard now spans
     staff and family payments. A payer matching no family, or several, gets a review
     item keyed on the payer's name, so the answer is remembered.
   - Dashboard: the "Payer not on file" / "Payer matches several families" card
     (REVIEW_QUEUE.md section 9).
6. ~~**Matching payments to invoices**~~ (done 9 Dec 2026): `family_pay_findings`,
   `invoices.payment_tolerance`, the invoices' Start date, `family_payment_findings`
   (schema v13), and PAID (green) on the Invoices matrix. Section 6.3, "As built".
7. ~~**Cash/cheque**~~ (done 10 Dec 2026): `payment_method.yaml`, `invoice-tracking
   families`, the "Cash/cheque payment" review item, and `cash_payments` (schemas v17 and v18). The
   "Paid by hand" Undo list was removed on 11 Dec 2026.
8. ~~**ADRs, docs and checklist**~~ (done 10 Dec 2026):
   [ADR 0016](adr/0016-payments-from-interac-email-headers.md) (payments from Interac
   email headers), [ADR 0017](adr/0017-staff-pay-as-a-running-balance.md) (staff pay as
   a running balance), [ADR 0018](adr/0018-cash-and-cheque-payments-marked-in-review.md)
   (cash and cheque marked from the Review queue); ADRs 0005 and 0009 updated; the
   payments item ticked in INVOICE_CHECKLIST.md.

Each step ends with tests and `make check`, and is released to the real tracker with
`make update` (DESKTOP_APP.md section 12.4).
