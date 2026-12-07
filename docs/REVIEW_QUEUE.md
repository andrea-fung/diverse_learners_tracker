# Review queue: every issue and decision

What the dashboard's **Review queue** tab asks for each kind of review item, and what
each answer does. Code: `services/review.py` (the decisions) and
`dashboard/app.py` (the questions).

Applies to every card:

- **Identical issues are one card.** Items for the exact same issue (same unknown
  address, same student name for the same reason, same calendar note) are shown once;
  the answer applies to all of them.
- **"Remembered"** means future items with the same issue arrive already decided and
  never reach the queue. Rejections are never remembered.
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
send date (the invoices count for the guess until answered).

```mermaid
%%{init: {'theme': 'default'}}%%
flowchart TD
    A["MONTHS GUESSED FROM SEND DATE"] --> Q{"Which months does this invoice cover?<br/>(tick from the 4 months up to the send month; the guess pre-ticked)"}
    Q -- "Confirm (at least one month)" --> OK["Those months become the email's months;<br/>its invoices are spread over them, oldest first. Saved apart from the email,<br/>so a re-sync can't undo it."]
```

## 7. Staff payment

A calendar note that may record a staff payment. Not produced yet (the calendar side
isn't built); its card shows disabled Accept / Reject buttons.

## Below the cards

```mermaid
%%{init: {'theme': 'default'}}%%
flowchart TD
    B["INCOMPLETE EMAILS (list)"] --> Q{"Resolved?"}
    Q -- "Resolved" --> OK["Hidden for good (even when reconcile runs again)"]
```
