# Operations tab: change settings from the dashboard

Status: **built** (11 Dec 2026; ADRs 0019 and 0020). What's left is the one-time notes
sign-in on the real tracker's Mac (section 10). Where the build differs from the first
plan, the text below says so.

The Operations tab lets the manager change the tracker's settings in the dashboard,
without opening the YAML files in the config folder
(`~/Library/Application Support/Diverse-learners/Invoice Tracker/config/`). It also
has a notepad: notes the manager writes there are emailed to the developer (section
5).

## 1. Scope

**In this plan:**

| File | What the manager can do in the tab |
|---|---|
| `staff.yaml` | Add a staff member (name, aliases, hourly wage); edit one; mark one as left (or back). Staff are never removed. The owner's name(s) aren't edited in the tab. |
| `payment_method.yaml` | Add a cash/cheque family by searching for the family's name; edit a family's note; remove a family. |
| Notepad | Write a note to the developer and send it; retry a note that failed to send. |

**Not in this plan:**

- `.env` (Gmail, Zapier and calendar settings, secrets). It stays a hand-edited file.
- `matching_rules.yaml`. It stays a hand-edited file, and `invoice-tracking
  update-rules` still owns it.
- `notes.yaml` (the developer's address for notes, section 5.2). Set by hand, and
  not shown in the tab.
- `rules.yaml` and `invoice_schedules.yaml`. They could be added later with the same
  save method (section 6).

## 2. Layout of the tab

The tab has three sections, one after the other:

1. **Staff** (its own **Save** button)
2. **Cash and cheque families** (its own **Save** button)
3. **Notes for the developer** (a **Send** button)

A section's changes are kept on screen until **Save** is pressed. Leaving the tab or
pressing **Cancel** throws them away. Each section shows its file's path in small text
under its heading, so the manager knows which file is changed.

If a file can't be read (for example, a hand edit broke it), its section shows the
error and the path instead of the editor, and has no Save button. The other sections
still work.

## 3. Staff (`staff.yaml`)

### 3.1 The list

A table with one row per staff member:

| Column | From | Notes |
|---|---|---|
| Name | `name` | First and last name, as written in the calendar's lesson titles. |
| Aliases | `aliases` | Other ways the calendar writes the name (nicknames, initials). |
| Hourly wage | `hourly_wage` | In dollars. Blank shows "not set". |

`staff_id` is not shown. It is a fixed internal key (section 3.4). `payee_names` is not
shown or edited either (removed from the tab 11 Dec 2026): any already in `staff.yaml`
are kept when a staff member is edited, and can still be changed in the file.

The table lists current staff only. A **Show former staff** toggle adds the staff
marked as left (section 3.3), greyed out.

The owner's name(s) (`owner_names`) are not shown or edited in the tab (decided 11 Dec
2026). A save writes them back as they are, and staff names are still checked against
them (section 3.4). Change them by hand in `staff.yaml` if ever needed.

### 3.2 Add a staff member

An **Add staff member** form:

- **Name** (required).
- **Aliases**: a comma-separated list, optional.
- **Hourly wage**: a number with up to 2 decimals, optional. Blank means "wage not
  set": their Staff pay rows then show no amount owed.

The form explains each field in one short line, taken from the comments in
`staff.example.yaml`.

### 3.3 Edit a staff member, or mark them as left

Each row has **Edit** and **Mark as left**. Edit opens the same form, already filled
in.

**Mark as left** sets `has_left: true` on their entry in `staff.yaml`:

```yaml
  - staff_id: "staff-002"
    name: "Robert Fong"
    hourly_wage: 30.50
    has_left: true
```

- They stay in the file. Every run re-reads the calendar for the last 186 days
  (`lookback_days` + `early_days`) and matches each lesson title to the staff in
  `staff.yaml` again. Someone taken out of the file would turn each of their recent
  lessons into a "Which staff member taught this?" card, and those lessons would stop
  counting toward their pay. Keeping them in the file avoids both.
- Their lessons, payments and balance are unchanged. They still appear on the Staff
  payments tab while they have lessons in its weeks, so money still owed to them
  shows.
- Their name, aliases and payee names still count when the tracker matches lessons
  and payments, and still count in the duplicate check (section 3.4).
- It is a yes/no flag, with no date.

**There is no Remove.** Staff are never deleted from the tab: a former staff member
stays in the file for good. Under **Show former staff**, the row's button is **Mark
as current**, which sets `has_left` back to false (or drops it), for someone who comes
back. Their history is still there.

A hand edit that deletes someone from `staff.yaml` still works, with the cards
described above.

### 3.4 Rules checked before saving

- **Name is required.** No two staff members, aliases or payee names may be the same
  text, ignoring case and extra spaces. Otherwise one calendar title could name two
  people.
- **No staff name or alias may equal an owner name.**
- **Wage:** 0 or more, at most 2 decimals. These are the existing `Staff` model rules
  (`domain/models.py`).
- **`staff_id`:** a new staff member gets the next free `staff-NNN`. An existing
  member's ID never changes, even if their name is edited, so their past lessons and
  payments stay theirs.

### 3.5 When a change takes effect

| Change | Takes effect |
|---|---|
| Wage | At once: Save re-runs reconcile (section 4.4), which recomputes the balances. |
| New staff member, name, alias | On the next `invoice-tracking run`. Lessons are matched to staff when the calendar is read (`services/sync.py`, calendar stage), so the run has to read the calendar again. |
| Mark as left / as current | At once. It only changes which list they appear in on this tab: lessons and payments are matched to them as before. |

After a save that needs a run, the tab says so: "Saved. Lessons and payments use the
new names after the next `invoice-tracking run`."

## 4. Cash and cheque families (`payment_method.yaml`)

### 4.1 The list

A table with one row per family in `cash_or_cheque`:

| Column | From | Notes |
|---|---|---|
| Family | the students in the database | The parent's name and the students' names, the same label as the Invoices tab. |
| Note | `note` | Free text for the manager. The tracker ignores it. |

A `family_id` that matches no family in the database is still listed, with the label
"Family not found (<family_id>)", so it can be removed. This happens with a mistyped
ID or a family that has left.

### 4.2 Add a family by name

An **Add family** box lets the manager type part of a name: the parent's name or a
student's name. It lists the families that match, for example "Kamani (Aiden
Shroff)". Choosing one adds it.

- The list comes from the students in the database, grouped into families the same
  way as everywhere else (`HouseholdIndex`, docs/adr/0015). It includes only families
  with at least one active student. Families already on the list are left out.
- The saved `family_id` is the household's ID (its smallest TutorBird family ID). The
  manager never types an ID.
- The note is pre-filled with the family's label, and can be changed.
- If no family matches, the box says: "No family by that name. New students appear
  after the next `invoice-tracking run`."

### 4.3 Edit or remove

Each row has an editable **Note** and **Remove**. Removing a family stops new
"Cash/cheque payment" cards for it. Months already marked **Paid** stay paid, and its
unanswered cards stay in the Review queue as **Former cash/cheque family** cards
(built 11 Dec 2026; REVIEW_QUEUE.md section 11). Remove asks first, naming how many:
"<family> has 2 months not marked paid. Their cards stay in the Review queue until
answered."

### 4.4 When a change takes effect

At once. Save re-runs reconcile, as review decisions do (`_save` and `_reconcile` in
`dashboard/app.py`):

- A family added: "Cash/cheque payment" cards appear for its sent, unpaid months, and
  "(cash/cheque)" appears next to its name on the Invoices tab.
- A family removed: its pending cards become "Former cash/cheque family" cards, and
  the "(cash/cheque)" label goes.

## 5. Notes for the developer

The manager uses the real tracker's Mac; the developer works on the development Mac
(DESKTOP_APP.md section 12). The two Macs share no data: code goes one way through
GitHub, and each keeps its own database. The notepad lets the manager write down a
problem or a change they want ("Aiden's family pays by e-transfer from January", "the
Staff pay tab should show last month first") and get it to the developer without
leaving the dashboard.

Decided 11 Dec 2026: notes go **by email, from the developer's own Gmail account to
itself**, using Gmail's "send to yourself" permission (`gmail.send.self`), the same
narrow permission the tracker already uses for reminders (ADR 0010).

### 5.1 What the manager sees

- **A text box** ("What should the developer know or change?"), several lines, and a
  **Send** button. Send needs at least one non-blank line.
- **After Send:** a short "Sent to the developer." message, and the box empties. Sent
  notes are not listed in the tab.
- **If sending fails** (no internet, sign-in expired): a warning above the box, "This
  note wasn't sent: <reason in plain words>.", showing the note, with **Retry**. The
  warning stays until the note is sent, also after the dashboard is closed and opened
  again (the note is kept in the database, section 5.4). Several failed notes each get
  their own warning and **Retry**. Nothing the manager typed is lost.
- **Not set up:** with no address in `notes.yaml` or no notes sign-in (section 5.3),
  or no database yet, the box is disabled and says "Notes can't be sent yet: ask the
  developer to set them up." The address itself is never shown in the tab.

### 5.2 The address: `config/notes.yaml` (new)

```yaml
# developer_email  the developer's own Gmail address (not the business Gmail).
#                  The notepad signs in to this account and emails it to itself.
developer_email: "developer@example.com"
```

The example file leaves it blank (`developer_email: ""`): it is copied into a new data
home as `notes.yaml`, and a fictional address must never count as "set".

- A personal config file like `staff.yaml`: gitignored, seeded from
  `notes.example.yaml` on first run (`DEFAULT_CONFIG_FILES`), never touched by
  `update-rules`, bundled as an example in the app (`packaging/` spec).
- Not in `.env`: it isn't a secret. Edited by hand only, like `.env`; the tab doesn't
  show or change it.
- Checked when loaded (`load_developer_email`) and by `config-check`: one address
  that looks like an email, and not the business account's (`INVOICE_TRACKING_MANAGER_EMAIL`).
  A missing file or a blank value means "not set".
- Changing the address means signing in again (section 5.3): the sign-in belongs to
  one account. Until then, the notepad shows its "not set up" message.

### 5.3 The second sign-in

The tracker's Gmail sign-in is the business account. The notepad has its own, to the
developer's account:

- **`invoice-tracking auth gmail-notes`**, run once on the real tracker's Mac. The
  developer signs in with **their** Google account in the browser and grants
  `gmail.send.self`, plus `openid` and `userinfo.email` (see your email address), which
  the login uses only to check who signed in. The token is saved as
  `secrets/gmail_notes_token.json` (owner-only), apart from the business token.
- The command checks that the account signed in is `developer_email`. If not, it
  deletes the new token and stops. If so, it records the account in the token file
  (`"account"`), which is how the tab and `config-check` tell that notes are set up for
  the current address.
- **What this sign-in can do:** send email from the developer's account **to the
  developer's account only**. It can't read any mail, and it can't email a family or
  anyone else. Google enforces that, not just this code.
- **What it can't change:** the business sign-in keeps `gmail.readonly` +
  `gmail.send.self`, exactly as now. Reminders and sync don't use the new token.
- **Google Cloud setup (once):** the OAuth client is the business's Google Cloud
  project (ADR 0010). If the app is in "testing" status, the developer's address must
  be added as a test user on its consent screen. A testing app's sign-in expires after
  7 days, so publish the app (as for the business sign-in) or expect to sign in again.
  `auth test-notes` sends a test note to check it works.

### 5.4 How a note is sent

- **From and to:** the developer's account, to itself. Nothing goes through the
  business Gmail, so its Sent folder never holds a note, and sync (which reads only
  the business account) can never mistake a note for an invoice email.
- **Subject:** `[DL Tracker note] <first line, up to 60 characters>`. The fixed prefix
  lets the developer find or filter notes in Gmail.
- **Body:** the note as typed, then a footer: the date and time it was written, and
  the app version (the git commit `make update` built). Nothing from the database is
  attached.
- **`GmailNotesSender`** is the only code that loads the notes token. It takes no
  "to" argument: it always sends to `developer_email`. It calls Gmail's REST endpoint
  through `google-auth`'s HTTP session, not the Google API client, because the desktop
  app sends notes from its window and doesn't bundle that client. `oauth.py` is now
  bundled in the app; the Gmail reader and the reminder sender still aren't.
- **Kept only until it's sent.** Send first saves the note in a new table,
  `unsent_notes` (schema v19: ID, written at, text, last error), then sends it, and
  deletes the row once Gmail accepts it. A row still there is a failed note: it is
  what the warning shows and what **Retry** resends. Sent notes are kept only in the
  developer's Gmail.

### 5.5 Receiving notes

The developer reads notes in their own Gmail inbox, as they arrive. Nothing on the
development Mac reads them: no read sign-in and no notes file in the project (decided
11 Dec 2026). A note asking for a change is acted on like any other request.

**Not chosen** (11 Dec 2026):

- *Notes sent by the business account to the developer's address*: needs the broader
  `gmail.send` permission on the business account, which could email anyone,
  families included.
- *A shared cloud folder or a Zapier Messages table*: no email, but a folder shared
  between two cloud accounts, or one more Zapier table and a write bridge.
- *Pulling notes into a file in the project* (`notes pull` and a read sign-in to the
  developer's Gmail on the development Mac): not needed; the inbox is enough.

### 5.6 Privacy

- A note's text, subject and the developer's address are never logged. A log line
  says only "note sent" or "note not sent (<error type>)".
- Notes live in the real tracker's database and the developer's Gmail only: never in
  the GitHub repo or the business Gmail.

## 6. How a file is saved

The same steps for both files (`staff.yaml`, `payment_method.yaml`), in a new module
`config_edit.py`, so the dashboard holds no file logic:

1. **Read** the current file with the existing loaders (`load_staff_roster`,
   `load_owner_names`, `load_cash_families`), and keep its modification time.
2. **Build** the new file text: a fixed header comment (the field explanations from
   the `.example.yaml` file, minus the "FICTIONAL EXAMPLE" lines), then the data.
   Hand-written comments between entries are not kept, so the header carries all the
   explanation. This needs no new dependency (PyYAML only).
3. **Check** the new text with the same loader before writing it. If the loader
   rejects it, nothing is written, and the error is shown.
4. **Refuse if the file changed** since step 1 (its modification time differs). This
   happens if it was edited by hand or in another window. The tab says "staff.yaml
   was changed outside the dashboard. Reload to see the changes." and keeps the
   manager's edits on screen.
5. **Back up** the current file to `config/backup/<name>.<YYYYMMDD-HHMMSS>`. This is
   the same folder and naming as `update-rules` (`home.py`). Two saves in the same
   second get `-2`, `-3`, … so no backup is overwritten.
6. **Write** to a temporary file in the same folder, then rename it over the old one,
   so a crash never leaves half a file. The file keeps owner-only permissions (0600).
7. **Re-run reconcile.** If reconcile fails, the file is still saved and the tab warns
   that the counts update on the next run, as review decisions do.

`invoice-tracking update-rules` never touches these files (only `rules.yaml` and
`matching_rules.yaml`), so dashboard edits survive app updates.

**Privacy:** wages, names and family IDs are never logged. A log line only says which
file was saved and how many entries it has.

## 7. Changes to the code

| Where | Change |
|---|---|
| `src/invoice_tracking/config_edit.py` (new) | Read, check, back up and write each file (section 6). Functions: `read_staff_file`, `save_staff_file`, `staff_problems`, `next_staff_id`, `read_cash_families_file`, `save_cash_families_file`, and a `StaleFileError` for step 4. |
| `domain/models.py` | `Staff.has_left: bool = False`. The model forbids unknown fields, so `has_left` in `staff.yaml` is rejected until this is added. Not stored in the database. |
| `settings.py` | `load_cash_families_with_notes(path)`, which returns each `(family_id, note)`. The current loader drops the notes. `load_developer_email(path, manager_email)`, `AppConfig.notes_path` and `developer_email()`, `Settings.gmail_notes_token`, and `("notes.example.yaml", "notes.yaml")` in `DEFAULT_CONFIG_FILES`. |
| `domain/models.py` | `UnsentNote` (ID, written at, text, last error). |
| `storage/schema.sql`, `storage/db.py` | Table `unsent_notes`; `SCHEMA_VERSION` 19 with its upgrade step. |
| `ports/repository.py`, `storage/sqlite_repository.py`, `tests/fakes/repository.py` | A `NoteStore` port: `add_unsent_note`, `note_failed`, `delete_unsent_note`, `list_unsent_notes`. |
| `connectors/email/oauth.py` | `authorize` returns the credentials; `email_from_id_token`, `save_token_account`, `token_account`; `load_credentials` names the right login command and keeps the recorded account when it refreshes a token. |
| `connectors/email/gmail_notes_sender.py` (new) | `GmailNotesSender`: `gmail.send.self` only, loading only `gmail_notes_token.json`, always sending to `developer_email` (sections 5.3, 5.4). |
| `services/notes.py` (new) | `send_note` (store, send, then forget it or record why it failed), `retry_note`, `notes_problem`, `failure_reason` (plain words) and `app_version` (for the footer). |
| `config/notes.example.yaml` (new), `.gitignore`, `packaging/` spec | The example file; ignore `config/notes.yaml`; bundle the example and `oauth.py`. |
| `dashboard/view_model.py` | `family_labels(students)` and `family_choices(students, exclude)` give the (household ID, label) list for the Add family box; the review cards' "which family?" drop-down uses them too. |
| `dashboard/operations.py` (new), `dashboard/app.py` | The Operations tab's three sections live in `operations.py`; `app.py` calls `show_operations`. The module comments about the dashboard's writes are updated. |
| `cli.py` | `auth gmail-notes` (developer's account, `gmail.send.self`, checks the account is `developer_email`); `auth test-notes`; `config-check` also checks `notes.yaml` (section 5.2) and says whether the notes token exists. |

## 8. Tests

- `tests/test_config_edit.py`:
  - A save round-trips: what was saved reads back the same.
  - A rejected roster (duplicate name, alias equal to another name, negative wage,
    3 decimals) writes nothing.
  - A backup is made, and the file keeps permissions 0600.
  - A file changed since it was read raises `StaleFileError`.
  - A new staff member gets the next free `staff-NNN`, and an edited member keeps
    their ID.
  - `has_left` is saved and read back; a staff member marked as left still matches
    their lessons (`place_lesson`) and payments.
  - Notes in `payment_method.yaml` are kept.
- `tests/services/test_notes.py` (fake sender):
  - A sent note goes to `developer_email` with the `[DL Tracker note]` subject and
    the footer, and leaves no row behind.
  - A failed send keeps the note with its error; Retry sends it and deletes the row.
  - Nothing is sent with no address set, or with no notes sign-in.
- `tests/test_settings.py`: `load_developer_email` accepts an address; a blank file,
  a non-address or the business account's address is "not set" or an error.
- `tests/connectors/test_gmail_notes_sender.py`: loads only the notes token and asks
  only for `gmail.send.self`; has no read method and no "to" argument.
- `tests/test_cli.py`: `auth gmail-notes` stops when the signed-in account isn't
  `developer_email`.
- `tests/storage/test_db.py`: the v19 upgrade keeps every row.
- `tests/dashboard/test_view_model.py`: `family_choices` matches part of a parent's
  or a student's name, leaves out listed and inactive families, and returns household
  IDs.
- `tests/dashboard/test_operations.py` (Streamlit AppTest):
  - Adding a staff member and a family saves the file and shows the success message.
  - Mark as left hides the row until **Show former staff** is on; Mark as current
    brings it back. No staff row has a Remove button.
  - A broken file shows its error, and the other sections still work.
  - Notes: the box is disabled when not set up, and the address never appears; a
    sent note shows "Sent to the developer." and is not listed; a failed one shows
    the warning with Retry, also after a reload, and Retry clears it.

## 9. Docs to update when it's built

- A new ADR, **0019 "Settings edited from the dashboard"**. It records that the
  dashboard now writes config files, and how (section 6).
- A new ADR, **0020 "Notes to the developer by email"**: a second sign-in, to the
  developer's account with `gmail.send.self`, and the options not chosen (section
  5.5). ADR 0010 gets a line pointing
  to it.
- DESKTOP_APP.md: the config folder section. Staff and cash families can be changed in
  the Operations tab, and hand edits still work. Section 12.3 (setting up the real
  tracker): set the developer's address, then the developer runs `invoice-tracking
  auth gmail-notes` there once. Add the developer's
  address as a test user in the Google Cloud project if the app is in testing.
- PAYMENTS.md, sections 5 and 7: point to the tab.
- README.md: one line under the dashboard.
- The comment headers of `staff.example.yaml` and `payment_method.example.yaml`: say
  the file can be edited in the Operations tab. `staff.example.yaml` also explains
  `has_left`.

## 10. Checklist

- [x] `config_edit.py`, with the tests in section 8
- [x] `Staff.has_left`
- [x] `load_cash_families_with_notes`
- [x] `family_choices` in the view model
- [x] Operations tab: Staff section
- [x] Operations tab: Cash and cheque families section
- [x] `notes.yaml`, `load_developer_email` and its `config-check`
- [x] `unsent_notes` table (schema v19) and the repository methods
- [x] `GmailNotesSender`, `auth gmail-notes` and `auth test-notes`
- [x] `services/notes.py`: send and retry
- [x] Operations tab: Notes for the developer section
- [x] ADRs 0019 and 0020, and the doc updates in section 9
- [x] `make check` passes
- [x] Tried on a copy of the real config folder: add and edit a staff member, mark one
      as left and back, add, edit and remove a family,
      check the backups, then `invoice-tracking config-check` (11 Dec 2026; found and
      fixed two saves in one second sharing a backup name)
- [ ] Real tracker's Mac: set `developer_email` in `notes.yaml`, `auth gmail-notes` as
      the developer, `auth test-notes`, then send a note from the tab and see it arrive
      in the developer's inbox
