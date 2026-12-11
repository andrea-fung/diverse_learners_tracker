# Invoice tracking checklist

What is left to build so that invoices are **sent → tracked → matched to the invoices
expected → reminded by email or queued for review on the dashboard**. In pipeline order:
each stage needs the ones above it.

- Tick an item when its code is written **and** its placeholder tests (marked `@todo`)
  pass. Then delete the `@todo` marker: the test runner fails a `@todo` test that
  starts passing, so it will tell you.
- Run everything with: `ruff check . && mypy && pytest -q`.
  `tests/local/` also checks the real samples in `data/samples/` when they exist
  (never committed; skipped on other machines).
- Rules: [ADR 0013](adr/0013-track-invoices-per-family.md) (family counting),
  [ADR 0014](adr/0014-match-invoices-per-student-by-attachment-name.md) (per-student
  matching) and [ADR 0015](adr/0015-group-families-by-email-address.md) (households).
  The full matching rule is the docstring of
  [reconciliation.py](../src/invoice_tracking/services/reconciliation.py).

### Decisions so far (Dec 2026)

- **All TutorBird data comes from Zapier Tables** (students and invoices; no payments
  Zap: payments come from e-transfer emails, [PAYMENTS.md](PAYMENTS.md)), read
  through the Node bridge with the Zapier client ID and secret from the data home's
  `.env`. There is
  **no CSV import and no history backfill**: invoices are tracked from when the Zap
  starts ([ADR 0002](adr/0002-tutorbird-access-via-zapier-tables.md)).
- **A "family" is a household:** students sharing a family email, a Parent Contact 1
  first + last name, or a TutorBird family ID
  ([ADR 0015](adr/0015-group-families-by-email-address.md)). Mistyped emails are
  flagged for review, never merged automatically.
- **Status decides who is active.** "Date Started" and "Inactive Date" stay blank, so
  Active students count for every due date and inactive ones for none (trade-off in
  section 9).
- **All amounts are CAD** (`currency` in `config/rules.yaml`).
- **Every student is invoiced monthly on the 1st** (the default schedule).
- **One-week grace period:** an invoice due on the 1st is overdue from the 8th
  (`reminder_delay_days: 7` in `config/rules.yaml`).
- **Reminder emails once a month, on the 8th** (`reminder_day_of_month: 8`, decided
  11 Dec 2026, [ADR 0021](adr/0021-reminder-emails-once-a-month.md)): `run` syncs every
  day but checks for reminders only on that day, or the first run after it.
- **An email's family comes from its To address only**, never from names in the
  email. An email to an address not on file goes to review. Gmail reads headers and
  attachment filenames only (no body, no Cc).
- **Settings and data live in one data home** (Dec 2026):
  `~/Library/Application Support/Diverse-learners/Invoice Tracker/` holds the database,
  `.env`, `config/` and `secrets/`. Edit settings there; the project folder holds code
  and templates only, so the copies there go to GitHub with no personal data
  ([DESKTOP_APP.md](DESKTOP_APP.md) sections 0 and 4).

---

## 0. Confirm with real data first

These are guesses in the code today. Check them before building on them.

- [x] **Billing month.** Does a due date bill the month before it (due Nov 1 bills the
      October invoice)? Setting: `invoices.billing_month` in `config/rules.yaml`
      (default `previous`).
- [x] **Semi-monthly schedules.** Not needed for now: the code and its tests are
      commented out (search `SEMI-MONTHLY (disabled`). Staff semi-monthly pay periods
      are unaffected.
- [x] **Family email addresses.** Which contact-list columns hold family addresses
      ("Parent Contact 1 Email", "Email", any others)? Needed for the recipient check
      in step 3.
- [x] **Zapier connection.** `read.mjs` reads the invoices and students Tables, with
      credentials from `.env` only.
- [x] **Zapier Table records.** First real run (Dec 2026): `data` is keyed by field
      name; empty values are mostly `""` but sometimes `null`; dates are UTC
      timestamps.
- [ ] **Is the invoices Table's `Emailed` flag reliable?** It is written when the
      invoice is created and may never update; don't use it as the "sent" signal
      until checked.
- [x] **Start and inactive dates.** Blank for every student and expected to stay
      blank: "Status" decides whether a student counts (`Student.was_active_on`).
- [ ] **Families with no email.** 4 of 18 have no "Parent Contact 1 Email". Add them in
      TutorBird, or send their emails to review (TODO in email_parser.py).
- [x] **Siblings and family IDs.** TutorBird splits some siblings across family IDs,
      so families are grouped into households by email address and parent name too
      ([ADR 0015](adr/0015-group-families-by-email-address.md)). The one typo pair
      found has been fixed in the Zapier Table (re-checked Dec 2026).
- [x] **"Last Name" field name.** The invisible character seen on the first read is
      gone (re-checked Dec 2026).
- [x] **Family payments.** No payments Zap or Table (decided Dec 2026): the code reads
      only students and invoices from TutorBird. *Updated 9–10 Dec 2026:* family payments
      come from Interac e-transfer emails instead, with cash/cheque marked by hand
      ([PAYMENTS.md](PAYMENTS.md), ADRs 0016 and 0018).
- [x] **Currency.** Neither source has a currency column; all amounts are CAD
      (`currency` in `config/rules.yaml`).

## 1. Know what is expected: students, families and schedules

- [x] **Students from the Zapier students Table** (the only source of students):
      `ZapierTablesSource.fetch_students` via `ZAPIER_STUDENT_FIELDS`, and the bridge
      call `_read_table`, in
      [zapier_tables.py](../src/invoice_tracking/connectors/tutorbird/zapier_tables.py).
      [read.mjs](../bridges/zapier_tables/read.mjs) is done. Nothing needed from the
      manager. Rules:
      - trim field names; `null` and `""` both mean missing;
      - name = "First Name" + "Last Name"; parent name = Parent Contact 1 first + last;
      - family email = "Parent Contact 1 Email", else "Email", only if it looks like
        an address;
      - active = "Status" is "Active" (a missing Status counts as inactive);
      - start/inactive dates are calendar dates, taken as written (no timezone
        shift), in case one is ever filled in;
      - a record with no student ID is skipped.

      Checked on the real Table (Dec 2026): 18 students, 17 households.
      Tests: `test_zapier_tables_fetch_students` and the edge-rule tests next to it.
- [x] **Invoices from the Zapier invoices Table** (the only source of invoices; no
      history backfill): `fetch_invoices` in zapier_tables.py. Skip `Void`; amount =
      "New charges", which is in **dollars** (CAD), converted to cents for storage;
      `student_id` stays empty (the Table has only the family).
      Dates are calendar dates stored at midnight US Central (`T06:00:00Z` /
      `T05:00:00Z`): taken as written, never shifted to Vancouver time.
      Checked on the real Table (Dec 2026): 6 invoices, all mapped to a household.
      Tests: `test_zapier_tables_fetch_invoices` and the edge-rule tests next to it.
- [x] **One family email per student is enough** (decided Dec 2026): `family_email` =
      "Parent Contact 1 Email", else "Email". A household's addresses are its
      students' emails (`HouseholdIndex.by_email`).
- [x] **Expand schedules into due dates.** `scheduled_dates` in
      [schedules.py](../src/invoice_tracking/domain/schedules.py): monthly,
      weekly, every *n* weeks.
      Tests: `tests/domain/test_schedules.py`.
- [x] **Group students into households.** Done in
      [households.py](../src/invoice_tracking/domain/households.py):
      `HouseholdIndex.build`, `.group(students)` (household → its students) and
      `.household_for_family(family_id)` (Zapier invoice → household). Used wherever a
      family is meant: sync, the email and payment parsers, reconcile and the
      dashboard.
- [x] **Flag mistyped family emails** (10 Dec 2026). Each sync runs
      `near_duplicate_emails` over the active students' family emails and adds a
      "Family email may be mistyped" card per pair ([REVIEW_QUEUE.md](REVIEW_QUEUE.md)
      section 13). The card closes by itself once the address is fixed in TutorBird;
      "Not a typo" is never asked again for that pair. None on the real data (10 Dec).
- [x] **Due dates per family, active students only.** `family_due_dates` in
      reconciliation.py.
      Tests: `test_family_due_dates_counts_only_active_siblings`,
      `test_siblings_on_different_schedules_get_separate_dates`.

## 2. Track invoices sent: read Gmail

- [x] **Gmail login.** One login since Dec 2026: `invoice-tracking auth gmail` in
      [cli.py](../src/invoice_tracking/cli.py), login and token handling in
      [oauth.py](../src/invoice_tracking/connectors/email/oauth.py) (shared with
      the sender). Tests: `tests/connectors/email/test_oauth.py`.
      Run with a **test account** (Dec 2026): login, search and the headers-only
      fetch work on real Gmail, and the one real invoice email was found and its
      attachment recognised.
      **New OAuth client (8 Dec 2026):** a new Desktop app client replaced the old one
      in the data home's `secrets/`, and `auth gmail` was run again so the token comes
      from it (a token only works with the client that issued it). Checked the same
      day: both permissions granted, and a sync read Gmail (7 new invoice emails,
      18 students, 16 invoices, 3 review items added).
- [x] **List sent messages** since the last sync (`GmailReader.list_sent_messages`):
      To, Subject, send time and **attachment filenames only**. Gmail is asked for those
      fields alone, so bodies and attachment contents are never downloaded. Decided Dec
      2026: keep the broad query `in:sent (invoice OR statement OR bill)`; read To only,
      not Cc. Tests: `tests/connectors/email/test_gmail.py` (fake Gmail service).

## 3. Understand each sent email: parse

- [x] **Is it an invoice email?** `EmailInvoiceParser.is_invoice_email` in
      [email_parser.py](../src/invoice_tracking/parsers/email_parser.py):
      - has a `^[\s_-]*invoice.*\.pdf$` attachment → invoice email, whatever the
        subject (stray spaces, underscores or dashes before "Invoice" allowed since
        8 Dec 2026, after a real "_Invoice to …_September 2026.pdf" was missed);
      - a reply (`Re:`) with no invoice attachment → skip;
      - not a reply, subject looks like an invoice, no invoice attachment → review.

      `classify` returns which case (`EmailKind`); checked on real test emails (Dec
      2026): all three cases recognised.
      An email sent only to yourself (the manager address, e.g. the tracker's own
      reminder or test email) is never an invoice email. A re-read email that no
      longer parses as one loses its stored rows, and its review item is closed.
      Tests: `test_is_invoice_email[msg-fake-*]`, `test_classify_*`.
- [x] **Which family?** From the **To addresses only** (decided Dec 2026): the
      household whose family email is a recipient
      (`HouseholdIndex.household_for_email`). Never from names in the email, so the
      family's address is always a recipient. Ignore the manager's own address if it
      is in To (Cc is not read).
      - No recipient is a family email on file (typo, old address, or a family with
        no email) → review, nothing credited until assigned.
      - Recipients from two or more households → review.

      Done: `EmailInvoiceParser.find_family` returns a `ParsedMatch` (rule IDs
      `recipient_email` / `recipient_not_on_file` / `recipient_several_families`).
      The manager's address (`INVOICE_TRACKING_MANAGER_EMAIL`) is ignored.
      Tests: `test_*family*` and `test_*recipient*` in `tests/parsers/test_email_parser.py`.
- [x] **Fuzzy name matching.** `FuzzyMatcher.match_name` in
      [matcher.py](../src/invoice_tracking/matching/matcher.py): rapidfuzz
      `token_set_ratio` (case, punctuation and word order ignored); ≥ 0.85 accepted,
      0.60–0.85 review, below = no match; ties go to review.
      `student_name_candidates` adds each student's first name as its own candidate
      (filenames use first names; a typo scores better against the first name alone).
      Checked on the real samples (Dec 2026): all 22 named attachments sent to a known
      household matched exactly. Tests: `tests/matching/test_matcher.py`.
- [x] **Per attachment.**
      - Names a known student and a month → `StudentInvoiceSent`.
      - Otherwise → counts toward the family, together with its month if the
        filename gives one (`unnamed_by_month`).
      - A match to a student in a different family → review.
- [x] **One family summary per invoice email** (`InvoiceSentEvent`): all invoice
      files, the unnamed ones, and the months covered (filenames + subject).
      Done in `EmailInvoiceParser.parse`: a name is matched within the recipient
      household first; a student from another household (`student_in_other_family`)
      or an unknown recipient gives a review item, never a credit. The send date is
      the local date. Checked on the 36 real samples (Dec 2026): 22 invoices
      credited to students, 1 to review (recipient not on file), 1 email with no
      attachment to review.
      Tests: `test_parse_matches_expected[msg-fake-*]` and the review-path tests.

## 4. Store everything: SQLite

- [x] **Upserts and lists** in
      [sqlite_repository.py](../src/invoice_tracking/storage/sqlite_repository.py):
      - students, invoices;
      - `student_invoice_events`, `invoice_sent_events`;
      - review items;
      - findings and email checks;
      - the reminder log.

      `accepted_only` reads must include matches the manager accepted in review.
      Done: a review item points at its evidence through `review_ref_*` in
      `ports/repository.py`; accepted or reassigned items count (with the decided
      target), pending or rejected ones don't. A re-parsed email replaces its old
      summary. Checked with the real students and invoices in a throwaway database
      (Dec 2026): a second run reports everything unchanged. The in-memory fake
      follows the same rules.
      Tests: `tests/storage/test_sqlite_repository.py`.
- [x] **Sync service** runs the stages in order and only moves `last_sync_at`
      forward when everything succeeds. Code: `SyncService.run` in
      [sync.py](../src/invoice_tracking/services/sync.py). Tests:
      `tests/services/test_sync.py`.
      Done: staff → TutorBird (students, invoices) → Gmail → calendar. The calendar is
      **skipped, not failed**, while not configured (no source, parser or calendar
      names), so `last_sync_at` still advances; a configured step that fails blocks it.
      Window: last sync − 7 days (first run: `lookback_days` + `early_days`, 186 days). If TutorBird fails, emails are
      matched against students stored by earlier syncs. Errors in the report never
      quote record values.
      A pending review item whose row became confident or was replaced is closed as
      `superseded` (kept for the record, out of the review queue); it reopens if the
      row becomes uncertain again. Decided items are never touched.
- [x] **CLI command `invoice-tracking sync`** wired up (`_sync` in cli.py):
      `_build_sync_service` builds Zapier, read-only Gmail and SQLite from `.env` (calendar
      off) and creates the database if needed; missing `.env` values are named. Prints
      counts only; exit 1 (and the last-sync time kept) if a step failed. First real
      run (Dec 2026, test Gmail account): 18 students, 6 invoices, 5 invoice emails; a
      second run reported everything unchanged. Tests: `tests/test_cli.py`.

## 5. Match sent invoices to expected invoices: reconcile

All in [reconciliation.py](../src/invoice_tracking/services/reconciliation.py). Tests:
`tests/services/test_reconciliation.py`.

- [x] **Status of one due date.** `classify_invoice`: on time, late, overdue or due
      (in the grace period). Sent in full on or before the due date (early counts) → on time, after →
      late; not complete (nothing or only some siblings' invoices) → overdue once
      `reminder_delay_days` have passed, else **due** (still in the grace period).
- [x] **Per student first.** `match_student_invoices`: a named invoice resolves that
      student's due date billing that month, whenever it was sent. One invoice per
      student per billing month: it covers every due date billing that month.
- [x] **Family fallback.** `count_family_invoices`, for students still unresolved.
      Unnamed invoices are credited in this order:
      1. to their own month;
      2. if they have no month, to the email's months, oldest first;
      3. if no month is known at all, by the send-date window, **and** the sync puts
         the email up for review ("months guessed from the send date",
         decided Dec 2026); it counts meanwhile.

      If nothing unnamed was sent, the program produces one finding per missing
      student.
- [x] **Each email complete?** `check_invoice_email`: expected = active students due,
      summed over the months the email covers (students × months, each student once
      per month); lists the missing (student, month) pairs when every attachment is
      named. Emails with no known month aren't checked.
      Only gaps still open are shown (decided Dec 2026): a short email whose missing
      invoice went out in a follow-up email drops off the list.
      Real samples (Dec 2026): 17 complete, 1 short (Oct 25, "Invoice for August and
      September" with nothing attached), 1 not checked (recipient not on file).
      Local-only regression test over the samples: `tests/local/` (reads the gitignored
      `data/samples/`, skips elsewhere; regenerate with
      `python -m tests.local.test_real_email_samples` after reviewing changes).
- [x] **Put it together.** `ReconciliationService.run`: build households, then per
      household: due dates → per-student matches → family fallback → email checks;
      then `replace_findings`. Window: due dates from today − `lookback_days` (184 since
      Dec 2026), never before `start_on` (1 Sep 2026), to today;
      only accepted evidence counts. Staff findings stay empty until the staff side is
      built ([PAYMENTS.md](PAYMENTS.md): pay owed from lessons × wage, paid from Beem
      e-transfer emails). Checked on the local database (Dec 2026, test mailbox): 18 students × 4
      due dates, all overdue, as expected with no family emails in that mailbox.
- [x] **CLI command `invoice-tracking reconcile`** wired up (`_reconcile` in cli.py):
      runs `ReconciliationService` on the SQLite store and prints counts only (per
      status, overdue invoices and households, short emails). Stops with "run sync
      first" if no students are stored, and warns when `config/invoice_schedules.yaml`
      names student IDs TutorBird doesn't have. Tests: `tests/test_cli.py`.
- [x] **Real invoice schedules.** Decided Dec 2026: every student is invoiced monthly
      on the 1st (the default in `config/invoice_schedules.yaml`), so no per-student
      entries are needed.

## 6. Remind by email

- [x] **Which reminders to send.** `requests_from_findings` in
      [reminders.py](../src/invoice_tracking/services/reminders.py): one reminder
      per OVERDUE finding.
      - The subject is the student, or the family for family-level findings.
      - Honour `re_remind_after_days`.
      - Incomplete email checks send **no** extra reminder.

      Done: only OVERDUE findings (not DUE, sent or late), oldest first. Repeats use
      a round number in the key (`…:r2`, `:r3`), so each round is sent once;
      `re_remind_after_days: null` (current) = one reminder per missed invoice.
- [x] **Reminder text.** `ReminderTemplates` in
      [templates.py](../src/invoice_tracking/notifications/templates.py). **One summary
      email per run** (decided Dec 2026), families named by the **parent's name**:
      - subject "Invoice tracker: 3 invoices overdue";
      - a line per reminder: "Pat Example (Alex Example): October invoice, due 1 Nov,
        not sent", or for a household "… (Alex, Jamie): 1 of 2 October invoices…";
      - repeats say "(2nd reminder)"; no dashboard link in the body (decided Dec 2026).

      The dispatcher sends one email for all new reminders and still logs and
      deduplicates each one. Include no amounts or contact details. Tests:
      `tests/notifications/test_templates.py`.
- [x] **Gmail sending.** One token for reading and sending (decided Dec 2026,
      [ADR 0010](adr/0010-gmail-api-with-split-scopes.md)): `invoice-tracking auth gmail`
      grants `gmail.readonly` + `gmail.send.self` ("send email to yourself", can't reach
      families). `GmailSender.send` in
      [gmail_sender.py](../src/invoice_tracking/connectors/email/gmail_sender.py).
      `INVOICE_TRACKING_MANAGER_EMAIL` must be the signed-in account (checked).
- [x] **Log in once with both permissions and send a test email.** Done Dec 2026
      (test account): `auth gmail` and `auth test-email` worked, so `gmail.send.self`
      sends as expected, and sync reads Gmail with the same token.
- [x] **CLI command `invoice-tracking remind`** wired up (`_remind` in cli.py): reads
      the saved findings, picks reminders, builds the one summary email and dispatches
      it. Prints counts and the subject only; `--preview` prints the email (names).
      Dry run by default (a dry run never uses up a reminder). `--live` sends through
      Gmail, after checking the manager address is the signed-in account.
- [x] **Dry run.** Worked end to end (Dec 2026, test mailbox). The first `--live`
      run is in section 8: "Start from a fresh database before the first `--live`
      run".

## 7. Review and status on the dashboard

All in [view_model.py](../src/invoice_tracking/dashboard/view_model.py) and
[app.py](../src/invoice_tracking/dashboard/app.py).

- [x] **Load real data.** `load_dashboard_data`: findings, students, staff, email
      checks and pending review items, with families named by the
      parent (shared with the reminder email: `name_lookups`). Invoice rows sorted by
      what needs action (overdue, due, late, on time); review items get plain labels
      and the proposed student or family by name; short emails (gap still open) are in
      `short_emails` for the "Incomplete emails" item. (Removed Dec 2026: the Trend and
      Reminder log tabs, and the "Invoices sent" tile. The reminder log is still kept in
      the database for deduplication.) The page shows placeholder data only when there is no database yet. The
      "family paid" column was dropped (payments aren't tracked). Tests:
      `tests/dashboard/test_view_model.py`.
- [x] **Invoices tab.** A matrix since 9 Dec 2026 (it replaced the list of overdue and
      due rows): one row per student, one column per invoice month (the month billed,
      e.g. October 2026 for due 1 Nov). Cells: **INVOICED** (yellow, sent on time or
      late), **TODO** (light red, due or overdue), blank (nothing due). Design:
      [DESKTOP_APP.md](DESKTOP_APP.md) section 6. Shows the latest 6 months
      (`dashboard.matrix_months`), with reconcile keeping 184 days from 1 Sep 2026
      (`lookback_days`, `start_on`; decided 9 Dec 2026). Still to do:
  - [x] **Paid invoices in green** (9 Dec 2026): a sent month the family's e-transfers
        cover is PAID (green); INVOICED (yellow) means sent but not paid in full
        ([PAYMENTS.md](PAYMENTS.md) section 6.3).
  - [x] Cash/cheque families marked **Paid** from the Review queue (10 Dec 2026,
        PAYMENTS.md step 7, [ADR 0018](adr/0018-cash-and-cheque-payments-marked-in-review.md)).
  - [x] Mark cells "months unconfirmed" while a months question is unanswered (10 Dec
        2026): such a cell shows "?", with a hover note and a legend entry. It covers
        both months questions (rules 3b and 3c).
- [x] **Incomplete emails.** Listed at the bottom of the Review queue tab: family, sent
      date, months covered, "found of expected" invoices, and which (student, month) is
      missing. A **Resolved** button hides one for good (`resolved_email_checks`, schema
      v7), even as reconcile recomputes the checks. Only gaps still open are listed.
- [x] **Identical review items** (decided Dec 2026). Items for the exact same issue
      share an `issue_key` (same unknown recipient address; same student name in the
      attachment for the same reason; same calendar note). The queue shows them once
      with a count; deciding one decides all pending ones; an **accepted or reassigned**
      answer is remembered (`review_rules`) and future identical items arrive already
      decided. "Nothing attached" and "months guessed" are one-offs per email. Rejected
      answers aren't remembered. Database schema v2 (upgrades itself).
- [x] **Email next to each review item** (Dec 2026): the Review queue is the first
      tab; each card shows the email on the left (recipients, subject, sent time,
      attachment filenames, never the body or contents) and the item on the right. The
      sync stores those headers (`sent_emails`, schema v3) **only for emails that need
      review**, and drops them once a re-read email no longer does. A pending item whose
      email is older than the re-read window gets its email fetched by ID on the next
      sync (`EmailReader.get_messages`, headers and attachment filenames only).
- [x] **Guided review flows** (Dec 2026, `services/review.py`, dashboard Review queue;
      diagram of every issue and answer: [REVIEW_QUEUE.md](REVIEW_QUEUE.md)):
      - **Recipient not on file:** 1. invoice for a student? (Yes goes straight to 2; no
        student drop-down, named students keep their suggestion) 2. is the address
        right? (if not, type the right one) 3. which parent? (drop-down). Counts for
        that family; a right address is remembered, a wrong one isn't. No "Add in
        TutorBird" list.
      - **Sent to several families:** 1. invoice for a student? 2. meant for several
        families? Yes: counts for each family in To (remembered). No: pick the right
        address from a drop-down; counts for that family only.
      - **Which student?:** 1. invoice for a student? (No: rejected) 2. confirm the
        student from a drop-down (remembered for that
        name), or "not an invoice".
      - **Student from another family:** 1. invoice for a student? 2. was the wrong
        student's invoice attached? Yes: it doesn't count. No: the recipient family's
        invoices count as sent for that month.
      - **No invoice attached:** 1. invoice for a student? 2. is an attachment missing?
        Yes: counts as an email with no invoices (stays overdue and short). No: counts
        as one invoice per active student for each month (from the subject, or ticked
        from the 4-month checklist). Stored with the month corrections (schema v6).
      - No "suggested" line when there's nothing to suggest.
      - After every saved decision (and "Resolved"), the dashboard re-runs reconcile,
        so the Invoices tab and tiles update at once; if that fails the decision is
        still saved and a warning says the counts update on the next run.
- [x] **Review tab, accept/reject.** Closed 10 Dec 2026: every review kind has its own
      guided card that saves through `ReviewDecisions.decide`, so generic Accept /
      Reject / Reassign buttons aren't needed. The disabled fallback buttons in
      `_review_actions` (app.py) are reached by no card.
- [x] **Months guessed from send date** (Dec 2026): the card asks "Which months does
      this invoice cover?" with a checkbox for each of the 4 months up to the send month
      (the guess pre-ticked; several can be ticked). `correct_invoice_months` stores them
      apart from the parsed email (`invoice_month_corrections`, schema v5), so a re-sync
      can't overwrite them; reads return them as the email's months and reconcile spreads
      its invoices over them, oldest first.
- [x] **Months deduced from the subject** (rule 3b, 10 Dec 2026): an email whose
      invoices name no month, counted for the months in its subject or the other
      invoices' names, gets a "Months taken from the email" card with those months
      pre-ticked ([REVIEW_QUEUE.md](REVIEW_QUEUE.md) section 12). It still counts
      meanwhile. Asked once per email, also for emails read before; never for one
      already answered.
- [x] **Invoices shown as due for months before a student joined** (found Dec 2026;
      fixed 10 Dec 2026 for months from September 2026 by "invoices only for months
      with a lesson", section 9: a student with no lessons yet expects no invoice. Only
      a month with no lessons at all in the calendar still falls back to the schedule). The Invoices tab lists overdue invoices for months before a new student
      became a client, because "Date Started" is blank for every student and an Active
      student is then expected for every due date in the look-back window.
      - Workaround now: fill in the student's "Date Started", in TutorBird and in the
        Zapier students Table (the Zap triggers on new students only, so an edit may
        not reach the Table), then `invoice-tracking run`.
      - Fix: "Student status history" in section 9 (count a student only from when
        they were first seen Active).
- [x] **Recipient-check items.** "Recipient not on file" and "Sent to several
      families" cards (see "Guided review flows").

## 8. Run it automatically

- [x] **`invoice-tracking run`** does sync → reconcile → remind in one go (cli.py).
      Stops at the first failing stage; remind is a dry run unless `--live`.
      First full dry run (Dec 2026, test mailbox) worked end to end.
- [ ] **Switch Gmail to the manager's account** before going live: run
      `invoice-tracking auth gmail` again, signing in as the manager, and set
      `INVOICE_TRACKING_MANAGER_EMAIL` (in the data home's `.env`) to that address. It
      replaces the test token. The new OAuth client (8 Dec 2026) can be kept: if its
      consent screen is in Testing mode, add the manager as a test user first, or
      publish the app.
- [ ] **Start from a fresh database before the first `--live` run.** The database
      (`data/invoice_tracking.db` in the data home,
      `~/Library/Application Support/Diverse-learners/Invoice Tracker/`) holds the
      **test** mailbox, so it shows 64 overdue findings (8 Dec 2026) that aren't real; a
      live run would send them and mark them sent for good. After switching Gmail to
      the manager's account:
      1. with the app closed, move the old database aside (e.g. rename it to
         `invoice_tracking.test.db` in the same `data/` folder, together with its
         `-wal` and `-shm` files if present);
      2. `invoice-tracking run` (dry run): sync, reconcile and remind rebuild it from
         the manager's mailbox (the first sync reads 186 days back since Dec 2026);
      3. check the result with `invoice-tracking remind --preview`;
      4. only then `invoice-tracking remind --live`.
- [ ] **launchd job every day** ([ADR 0012](adr/0012-scheduling-every-five-days.md)).
      Start in dry run, and switch to live once a few dry runs look right.
- [x] **Desktop app, DL Tracker** (Dec 2026, [DESKTOP_APP.md](DESKTOP_APP.md)): the
      dashboard in its own Mac window, built with `make app` (needs Apple's Command
      Line Tools). Installed in Applications. Closing or quitting stops the dashboard
      server and logs it.
      - [x] **Data moved to the data home** (`invoice-tracking home migrate`), shared by
            the app, the CLI and the launchd job. Checked 8 Dec 2026: every file
            identical and every database table with the same row count.
      - [x] **Old copies archived** (8 Dec 2026): `.env`, the database, the old Gmail
            files and the real `staff.yaml` / `invoice_schedules.yaml` moved out of the
            project folder into the data home's
            `archive/project-folder-2026-12-08/`. Nothing deleted.
      - [ ] Confirm on the installed app that the window shows the real data and a
            review decision saves (DESKTOP_APP.md section 10). The 3 review items from
            the 8 Dec sync are there to try it on.
      - [ ] Decide about `data/samples/` (saved emails and a students file for the
            offline parser check in `tests/local/`): it's gitignored, but if the
            samples are real they're personal data in the project folder. Keep it, or
            move it to the data home and point `tests/local/` there.

## 9. Later features

- [x] **Payments: from families, and to staff.** Built 9–10 Dec 2026
      ([PAYMENTS.md](PAYMENTS.md); ADRs [0016](adr/0016-payments-from-interac-email-headers.md),
      [0017](adr/0017-staff-pay-as-a-running-balance.md),
      [0018](adr/0018-cash-and-cheque-payments-marked-in-review.md)).
      Family e-transfers and Beem staff confirmations from Gmail headers; family
      payments pay TutorBird's invoices by amount, oldest month first, and paid months
      turn green on the Invoices matrix. Cash/cheque families in
      `config/payment_method.yaml`, marked **Paid** from the Review queue. Staff pay is
      a running balance: lessons from the calendar (the teacher named in each title,
      50-minute lessons charged as 60) × hourly wage, paid off oldest first, shown week
      by week on the Staff pay tab; no pay periods or staff reminders. The owner's
      lessons (`owner_names`) are skipped.
  - [ ] Check on real mail what claiming a "Claim your deposit!" transfer sends, and
        what an expired or cancelled one looks like (PAYMENTS.md section 11).
  - [ ] Copy `staff.yaml` and `payment_method.yaml` to the real tracker's Mac when it's
        set up.
  - [ ] Only if a staff member starts teaching group lessons: decide how they're paid
        (PAYMENTS.md section 11).

- [ ] **Settings tab in the app.** Change the rules, schedules and staff list from the
      dashboard instead of editing YAML files. Build a `ConfigStore` in `settings.py`
      that validates with the existing models, writes atomically and keeps a `.bak`
      ([DESKTOP_APP.md](DESKTOP_APP.md) section 9). Could include "reset to default" for
      the rules files (`home update-rules` does this from the CLI, section 4).
- [ ] **App icon.** Add `packaging/icon.icns` ([packaging/README.md](../packaging/README.md)).
- [ ] **The real tracker on another Mac.** Decided (Dec 2026): the other Mac runs the
      real tracker for the same business (sync, review decisions, the only Mac that sends
      reminders); this Mac is for development. Shared editing from both Macs was set
      aside: it needs an always-on hosted database, and it had to be free and work with
      this Mac off. Plan: [DESKTOP_APP.md](DESKTOP_APP.md) section 12.
  - [x] `make update` (`scripts/update_tracker.sh`): pull, reinstall, rebuild and install
        the app, update the rules, check the config.
  - [x] `invoice-tracking home update-rules`: new default rules into the home, with backups.
  - [ ] Set up the other Mac (DESKTOP_APP.md 12.3) with its own new database (the data
        isn't moved across), decide its review items, and stop the launchd job here.
  - [ ] One release end to end with `make update` (12.4).
- [x] **Families who pay by cash.** Decided 9 Dec 2026: their invoices are still sent
      by email, so the "invoice not sent" checks apply to them as to everyone. Only
      their payments differ: listed in `config/payment_method.yaml` and marked **Paid**
      from the Review queue ([PAYMENTS.md](PAYMENTS.md) sections 7 and 8).
- [ ] ~~**Several due dates in one billing month**~~ **Not needed now** (decided 10 Dec
      2026; the code stays commented out until it is). (Weekly, every n weeks.) Today one
      invoice per student per month covers all of them, so a missing second invoice
      isn't flagged. Match the k-th due date to the k-th attachment: code and tests are
      commented out (search `SEVERAL-DUE-DATES`).
- [x] **Invoices only for months with a lesson** (requested 10 Dec 2026;
      `invoices.lessons_from`, `only_attended` in reconciliation.py). From September
      2026 a student is expected only for a month they had a billable lesson in the synced
      calendar: taught, or `(Absent)` unless attendance says "Absent, notice given". A month with no lessons at all in the calendar
      falls back to the schedule, so a failed calendar sync never hides a missing
      invoice. This covers most breaks: a month with no lessons expects no invoice.
- [ ] ~~**TODO: students on vacation**~~ **Not needed now** (decided 10 Dec 2026: the
      "invoices only for months with a lesson" rule above covers the usual breaks).
      (Requested Dec 2026.) A student taking a break
      (e.g. a summer or holiday pause) gets no invoice for those months, but the
      tracker still expects one, so it shows them as overdue and would remind about
      them. Add a way to mark a pause, from a start date to an end date, and skip any
      due date inside it.
      Mostly covered by "invoices only for months with a lesson" above; what's left is
      a break that starts mid-month, and showing "on break" instead of a blank cell.
      - Decide where the pause is recorded: per student in the data home's config
        (e.g. `pauses:` in `invoice_schedules.yaml`), a TutorBird status such as "On
        Hold" if one exists, or a button on the dashboard.
      - Decide whether a due date that falls inside the pause but bills a month before
        it (e.g. due 1 Jul for June, pause from 1 Jul) is still expected.
      - Show paused students as "on break" on the Invoices tab instead of overdue, and
        send no reminders for them.
- [ ] **Student status history.** With no start/inactive dates, past months are judged
      by today's Status: a student who leaves drops their past months too, and a new or
      returning student is expected for months before they started (false "not sent"
      findings). Record each student's status at every sync and use the dates it was
      first seen Active / inactive. TODO on `Student.was_active_on` in models.py.

---

### Already done

These parts are implemented and tested:
- the Zapier bridge (`bridges/zapier_tables/read.mjs`), reading credentials from the
  data home's `.env`;
- expanding schedules into due dates (`scheduled_dates`: monthly, weekly, every *n*
  weeks, never before the anchor);
- a household's due dates, active students only (`family_due_dates`);
- Gmail: one login (`auth gmail`), reading sent mail (`list_sent_messages`), sending
  to yourself (`GmailSender`, `auth test-email`);
- classifying sent emails (`EmailInvoiceParser.classify` / `is_invoice_email`);
- reading students from Zapier (`ZapierTablesSource.fetch_students`, bridge call
  `_read_table`);
- reading invoices from Zapier (`ZapierTablesSource.fetch_invoices`);
- finding an email's household from its To address (`find_family`);
- reading saved `.eml` files offline (`EmlFolderReader`, same headers-only rule as
  Gmail) to check the parser on real samples in `data/samples/emails` (gitignored);
- fuzzy name matching (`FuzzyMatcher.match_name`, `student_name_candidates`);
- parsing an invoice email into per-student records and a family summary
  (`EmailInvoiceParser.parse`);
- the SQLite store: upserts, lists, review decisions, findings, reminder log
  (`SqliteRepository`);
- the sync service (`SyncService.run`, calendar skipped while not configured);
- the `invoice-tracking sync` command;
- the status of one due date (`classify_invoice`);
- per-student matching of due dates (`match_student_invoices`);
- the family fallback for unnamed invoices (`count_family_invoices`);
- checking each invoice email is complete (`check_invoice_email`);
- reconcile, put together (`ReconciliationService.run`);
- the `invoice-tracking reconcile` command;
- choosing which reminders to send (`requests_from_findings`);
- the reminder email (`ReminderTemplates`, one summary per run);
- the `invoice-tracking remind` command (dry run; live waits for the sender);
- loading the dashboard's data from the store (`load_dashboard_data`);
- who counts as active (`Student.was_active_on`: Status, or dates if ever filled in);
- the currency setting (`currency: CAD`);
- grouping students into households by email, parent name or family ID
  (`HouseholdIndex`), and
  finding near-duplicate emails (`near_duplicate_emails`);
- reading a student and month from an attachment filename
  (`describe_invoice_attachment`);
- counting invoice attachments and detecting replies;
- reading months from a subject (`subject_months`);
- filling in a missing year (`billing_month_from`);
- billing-month helpers (`billing_month_for`, `due_by_billing_month`);
- model validation;
- the database schema;
- reminder dry-run, deduplication and logging (`ReminderDispatcher`);
- the data home (`home_dir`, `seed_home`, `invoice-tracking home show` and
  `home migrate`), with every path resolved against it;
- the desktop app (`invoice_tracking.desktop`: window, server process, self-test) and
  its build (`make app`).
