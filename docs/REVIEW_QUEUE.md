# Review queue: every issue and decision

What the dashboard's **Review queue** tab asks for each kind of review item, and what
each answer does. Code: `services/review.py` (the decisions) and
`dashboard/app.py` (the questions).

Applies to every card:

- **Identical issues are one card.** Items for the exact same issue (same unknown
  address, same student name for the same reason) are shown once; the answer applies to
  all of them. Lessons are the exception: each has its own card.
- **"Remembered"** means future items with the same issue arrive already decided and
  never reach the queue. Rejections are never remembered (a payer's "Not a family
  payment" is the exception, section 9).
- **After every saved answer** the dashboard re-runs reconcile, so the Invoices tab and
  the tiles update at once. If that fails, the answer is still saved and a warning says
  the counts update on the next `invoice-tracking run`.
- **Closed automatically, no question asked:** a pending item whose email was re-read
  and is now confident (e.g. its address was added in TutorBird), or was replaced, is
  closed as *superseded*. It reopens if the email becomes uncertain again.

## 1. Recipient not on file

The email went to an address that isn't a family email in the students Table (also
used when nothing was attached, since the recipient comes first). Students named in its
attachments keep their suggested match and are settled in this card too (no student
drop-down).

```mermaid
%%{init: {'theme': 'default'}}%%
flowchart TD
    A["RECIPIENT NOT ON FILE"] --> Q1{"1. Is this an invoice for a student?"}
    Q1 -- No --> R1["Rejected: the email and its named students don't count"]
    Q1 -- Yes --> Q2{"2. Is this the right address for this family?"}
    Q2 -- Yes --> Q3a{"3. Which parent? (drop-down)"}
    Q2 -- No --> T["Type the correct address (must look like an email)"]
    T --> Q3b{"3. Which parent? (drop-down)"}
    Q3a --> OK1["Counts for that family. Named students credited.<br/>REMEMBERED: future emails to this address count automatically."]
    Q3b --> OK2["Counts for that family. Named students credited.<br/>NOT remembered (the address was a mistake)."]
```

## 2. Sent to several families

The To line has family emails of two or more households.

```mermaid
%%{init: {'theme': 'default'}}%%
flowchart TD
    A["SENT TO SEVERAL FAMILIES"] --> Q1{"1. Is this an invoice for a student?"}
    Q1 -- No --> R1["Rejected: doesn't count"]
    Q1 -- Yes --> Q2{"2. Was it meant for >1 family?"}
    Q2 -- Yes --> OK1["Counts for EACH family in To. Named students credited.<br/>REMEMBERED for this set of addresses."]
    Q2 -- No --> Q3{"3. Which address was it meant for? (drop-down)"}
    Q3 --> OK2["Counts for that family only. Named students credited.<br/>NOT remembered."]
```

## 3. Which student?

An attachment names a student the tracker couldn't confirm (shown on its own only when
the email isn't already under a recipient card).

```mermaid
%%{init: {'theme': 'default'}}%%
flowchart TD
    A["WHICH STUDENT?"] --> Q1{"1. Is this an invoice for a student?"}
    Q1 -- No --> R["Rejected: doesn't count"]
    Q1 -- Yes --> Q2{"2. Which student is this invoice for? (drop-down, suggestion pre-selected)"}
    Q2 -- "Confirm" --> OK["Credited to that student.<br/>REMEMBERED for this name (e.g. 'Jordon' -> Jordan)."]
```

## 4. Student from another family

The attachment names a student of a different household than the one the email went to.

```mermaid
%%{init: {'theme': 'default'}}%%
flowchart TD
    A["STUDENT FROM ANOTHER FAMILY"] --> Q1{"1. Is this an invoice for a student?"}
    Q1 -- No --> R1["Rejected: doesn't count"]
    Q1 -- Yes --> Q2{"2. Was the wrong student's invoice attached?"}
    Q2 -- Yes --> R2["Rejected: that attachment doesn't count<br/>(other invoices in the same email still do)"]
    Q2 -- No --> OK["The RECIPIENT family's invoices count as sent for that month<br/>(each active student credited). NOT remembered."]
```

## 5. No invoice attached

An invoice-like email (subject says invoice, statement or bill) to a known family, with
nothing attached.

```mermaid
%%{init: {'theme': 'default'}}%%
flowchart TD
    A["NO INVOICE ATTACHED"] --> Q1{"1. Is this an invoice for a student?"}
    Q1 -- No --> R1["Rejected: the email doesn't count"]
    Q1 -- Yes --> Q2{"2. Is an attachment missing?"}
    Q2 -- "Yes, it's missing" --> M["Counts as an email with NO invoices:<br/>the due dates stay overdue (and reminded), and it shows as an incomplete email"]
    Q2 -- "No, nothing's missing" --> K{"Does the subject name the months?"}
    K -- Yes --> OK1["Counts as sent: one invoice per active student for each month named"]
    K -- No --> Q3{"3. Which months does this invoice cover? (tick from the last 4 months)"}
    Q3 --> OK2["Counts as sent: one invoice per active student for each month ticked"]
```

## 6. Months guessed from send date

The email's unnamed invoices name no month anywhere, so the month was guessed from the
send date (the invoices count for the guess until answered, and the Invoices tab shows
"?" on that month's cells). When the subject or other filenames give the months, the
question is "Months taken from the email" instead (section 12).

```mermaid
%%{init: {'theme': 'default'}}%%
flowchart TD
    A["MONTHS GUESSED FROM SEND DATE"] --> Q{"Which months does this invoice cover?<br/>(tick from the 4 months up to the send month; the guess pre-ticked)"}
    Q -- "Confirm (at least one month)" --> OK["Those months become the email's months;<br/>its invoices are spread over them, oldest first. Saved apart from the email,<br/>so a re-sync can't undo it."]
```

## 7. Staff payment

A bank e-transfer confirmation ("Your $X transfer to NAME has been successfully
deposited") whose name isn't a staff member's `name` or `payee_names` in `staff.yaml`
([PAYMENTS.md](PAYMENTS.md) section 5.1; built 9 Dec 2026). The card shows the email
subject and the deposit date.

- **Paid to** (drop-down of the staff) → **Confirm**: the payment counts toward that
  person's pay. **Remembered** for that name: later confirmations to it count
  automatically. To make it permanent, add the name to their `payee_names`.
- **Not a staff payment**: it doesn't count.

## 8. Which staff member taught this?

A lesson from the TutorBird calendar ([PAYMENTS.md](PAYMENTS.md) section 5.3) whose title
names a teacher who isn't in `staff.yaml` (not a `name` or an alias, and not the owner),
or a name two people share, or no teacher at all (the old `Student (Lesson)` format). The
card shows the lesson's title, when it started and how long it was.

- **Taught by** (drop-down of the staff, plus "The owner") → **Confirm**: the lesson
  counts for that staff member's hours (the owner's aren't paid here).
- **Not a lesson**: it doesn't count.

For this lesson only, never remembered: if a name keeps coming up, add it to
`staff.yaml` (a new staff member, or an alias). Closed automatically if the lesson is
deleted from the calendar or its title is fixed.

## 9. Payer not on file / Payer matches several families

An Interac e-transfer from a family ("You've received $X from NAME …" or "NAME sent you
$X. Claim your deposit!") whose family the tracker couldn't find
([PAYMENTS.md](PAYMENTS.md) section 6; built 9 Dec 2026):

- **Payer not on file:** the Reply-To address isn't a family email in TutorBird, and the
  payer's name doesn't contain any parent's (or family account's) first and last name.
- **Payer matches several families:** the name contains the names of more than one
  family; the drop-down lists only those.

The card shows who sent it, the amount, the date received and the subject, and asks
"Is NAME paying for a student's family?"

- **Family** (drop-down: parent name with the students) → **Yes, this family**: the
  payment is that family's.
- **Not a family payment**: it never counts.

Both answers are **remembered** for that payer's name: their later e-transfers are
matched (or ignored) without asking. Closed automatically if a later sync finds the
family itself (e.g. the address was added in TutorBird). After the answer, the payment
counts toward that family's invoices, so months it pays turn green (PAID) on the
Invoices tab.

## 10. Parent name missing

A family with an active student whose TutorBird record has no parent's name (neither
"Parent" nor Parent Contact 1, on any of the family's students; added 9 Dec 2026).
Without it the dashboard and reminders show the student's name for the family, and
e-transfers from the parent can only be matched by email (section 9). The card lists
the family's students.

- **Type the name** (first and last, as on their e-transfers) → **Save name** (added
  10 Dec 2026): the card closes and the name is used for the family everywhere
  TutorBird's would be (dashboard, reminders, matching e-transfers by name). It's
  stored in the tracker (`parent_names`), not TutorBird. Once TutorBird has a parent
  contact for the family, the next sync replaces the typed name with TutorBird's for
  good (the typed one is deleted).
- **Fix it in TutorBird:** add the parent's name (Parent Contact 1, first and last), and
  make sure the change reaches the Zapier students Table. The card **closes by itself**
  on the next sync.
- **No parent to add** (e.g. an adult student): the card closes and isn't raised again
  for that family.

## 11. Cash/cheque payment

A family listed in `config/payment_method.yaml` pays by cash or cheque, so the tracker
can't see the money arrive (added 10 Dec 2026, [PAYMENTS.md](PAYMENTS.md) section 8).
Once that family's invoice for a month is sent, reconcile adds one card for the family
and month (all siblings together), from `dashboard.first_month` on. The card shows the
family, its students, the invoice month and when the invoice was first sent.

- **Paid:** click **Paid** once the money has come (nothing else is asked). The month
  turns green (PAID) on the Invoices matrix and the card closes.
- **Not paid yet:** leave the card. It stays until it's marked.
- **Paid by e-transfer instead:** the card closes by itself once the e-transfer pays
  that month.
- **Marked by mistake:** there is no Undo in the dashboard. Tell the developer (a
  note from the Operations tab); they can put the month back to unpaid.
- **Family taken off the list** (back to e-transfer): its unanswered cards stay, now
  titled **Former cash/cheque family** (added 11 Dec 2026). Those months were sent
  while the family paid by cash or cheque.
  - **Paid:** they paid that month in cash or by cheque. As above.
  - **Not paid by cash/cheque:** they'll pay it another way. The card closes for good;
    the month turns green once their e-transfer arrives.
  - An e-transfer paying that month closes the card by itself.
  - Their later months get no card.

## 12. Months taken from the email

Some of the email's invoices name no month, so the tracker counted them for the months
in the subject ("Invoice for August and September") or the other invoices' names (rule
3b, added 10 Dec 2026). They count for those months until answered, and the Invoices
tab shows "?" on the cells they affect.

```mermaid
%%{init: {'theme': 'default'}}%%
flowchart TD
    A["MONTHS TAKEN FROM THE EMAIL"] --> Q{"Which months does this invoice cover?<br/>(the months the tracker used pre-ticked)"}
    Q -- "Confirm (at least one month)" --> OK["Those months become the email's months<br/>(months an invoice's own name gives are kept);<br/>its month-less invoices are spread over them. Never asked again."]
```

Asked once per email, including emails read before this card existed; never for one
whose months were already answered in another card.

## 13. Family email may be mistyped

Two active students' family emails differ by a letter or two on the same domain
(`near_duplicate_emails`, added 10 Dec 2026). If one is a typo, siblings with them are
treated as separate families, and that family's invoices may not reach them. The card
shows both addresses, each with its family.

- **Fix it in TutorBird** (and the Zapier students Table): the card **closes by
  itself** on the next sync, once the two addresses no longer look alike.
- **Not a typo: both are right**: the card closes and isn't raised again for that pair.

## Below the cards

```mermaid
%%{init: {'theme': 'default'}}%%
flowchart TD
    B["INCOMPLETE EMAILS (list)"] --> Q{"Resolved?"}
    Q -- "Resolved" --> OK["Hidden for good (even when reconcile runs again)"]
```
