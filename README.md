# invoice_tracking

Automates admin for a tutoring business that uses **TutorBird** for scheduling and billing.
It answers two questions and nags the manager when the answer is "no":

1. **Has each student's invoice been sent on schedule?** It checks TutorBird invoices
   against the manager's sent Gmail and a per-student schedule.
2. **Has each staff member been paid for the lessons they taught?** Beem e-transfer
   confirmations in the manager's Gmail, against what each person's lessons are worth
   (from the macOS Calendar, × their hourly wage), as a running balance with the unpaid
   lessons on the dashboard's Staff pay tab ([docs/PAYMENTS.md](docs/PAYMENTS.md)
   section 5).

Also in the same document: **family payments**. Families' Interac e-transfers are
stored with the family that paid (unknown payers are asked in the Review queue) and pay
their TutorBird invoices by amount, oldest first; a sent month that's paid is green
(PAID) on the Invoices tab. Cash and cheque, marked by hand, are still to come.

Results show on a local dashboard. Reminder emails go to the manager only.

> **Status:** scaffold. Structure, configuration, interfaces, safety foundations and
> tests are in place. Most business logic is stubbed with `NotImplementedError("TODO(task: …)")`.
> See [Build order](#build-order).

---

## Architecture

```mermaid
flowchart LR
    subgraph External
        TB[TutorBird] -- "Zaps (0 tasks)" --> ZT[(Zapier Tables)]
        GM[Gmail: sent mail]
        CAL[macOS Calendar]
    end

    subgraph connectors
        ZTS[ZapierTablesSource<br/>via Node bridge]
        GR[GmailReader<br/>gmail.readonly]
        EK[EventKitCalendarSource]
        GS[GmailSender<br/>gmail.send]
    end

    ZT --> ZTS
    GM --> GR
    CAL --> EK

    subgraph core["services + parsers + matching (depend on ports only)"]
        SYNC[sync]
        P[EmailInvoiceParser<br/>lesson rules]
        M[FuzzyMatcher<br/>confidence + source text]
        REC[reconcile]
        REM[remind<br/>dry-run · dedupe · log]
    end

    ZTS & GR & EK --> SYNC
    SYNC --> P --> M
    SYNC --> DB[(SQLite<br/>single source of truth)]
    DB --> REC --> DB
    DB --> REM --> GS --> MGR([Manager's inbox])
    DB --> DASH[Streamlit dashboard<br/>localhost]
    CFG[/config/*.yaml<br/>rules · schedules · staff · matching/] -.-> REC & P & M
```

**Layers** (`src/invoice_tracking/`):

| Layer | Package | Rule |
|---|---|---|
| Domain models and schedule maths | `domain/` | Pure, with no I/O |
| Interfaces | `ports/` | Protocols that services depend on |
| External adapters | `connectors/` | Implement ports, constructed only in `cli.py` |
| Messy text into records | `parsers/`, `matching/` | Every match carries a confidence, the source text and a rule ID |
| Store | `storage/` | SQLite. Every ingest is an idempotent upsert |
| Business logic | `services/` | sync, reconcile, remind. Ports only, never connectors |
| Email content | `notifications/` | Templates for reminders |
| UI | `dashboard/` | Read-only except for review decisions and the Operations tab (staff, cash/cheque families, notes to the developer) |

Why it's built this way: see the decision records in [`docs/adr/`](docs/adr/).

### TutorBird has no API

TutorBird offers **no public API and no MCP server** (checked 2026-11). Data comes out
through its official Zapier integration. Free-plan Zaps write *New Invoice* and *New
Student* events into **Zapier Tables**, which don't count as tasks. A
small Node script ([`bridges/zapier_tables/`](bridges/zapier_tables/)) reads them with
the official Zapier SDK. Everything sits behind the `TutorBirdSource` interface, so
switching to CSV, Google Sheets or a future API changes nothing downstream.
[ADR 0002](docs/adr/0002-tutorbird-access-via-zapier-tables.md) has the details.

---

## Setup

### Prerequisites

- macOS (Calendar access uses EventKit)
- Apple's Command Line Tools, for `make` and the app build: `xcode-select --install`
- Python 3.11+
- Node.js 20+, only for the Zapier Tables bridge: `brew install node`
- A free Zapier account, a Google Cloud project (for Gmail API OAuth), and TutorBird admin access

### Install

```bash
make install          # creates .venv and installs the package with every extra + dev tools
make precommit-install
make init-db          # first run: creates the data home with default config
cp .env.example "$HOME/Library/Application Support/Diverse-learners/Invoice Tracker/.env"
make config-check     # then fill in .env and the personal config files, see below
```

### Where the data lives

Everything personal lives in one **data home**, outside the project folder:
`~/Library/Application Support/Diverse-learners/Invoice Tracker/` (`data/` database,
`config/`, `secrets/`, `.env`). The CLI, the launchd job and the desktop app all use it,
whatever folder they start in (docs/DESKTOP_APP.md section 4). `INVOICE_TRACKING_HOME`
points somewhere else instead; an absolute path in `.env` is used as written.

| Command | What it does |
|---|---|
| `invoice-tracking home show` | Every path the tracker uses and whether it exists (no file contents). |
| `invoice-tracking home migrate` | One-time: copies `data/`, `config/`, `secrets/` and `.env` from the project folder into the home. Copies only; refuses if the home already has a database. |
| `invoice-tracking home update-rules` | After a code update: replaces the home's `rules.yaml` and `matching_rules.yaml` with the project's defaults, backing up each one it changes to `config/backup/`. `--check` only lists what would change. |

Until the data is moved, other commands stop with a message rather than start an empty
second database. `config/staff.yaml` and `config/invoice_schedules.yaml` hold real names;
a new home starts them from the fictional examples.

**Updating the default rules:** the project's `config/rules.yaml` and
`config/matching_rules.yaml` are only defaults. They're copied into the home once, when
missing, and never overwritten, so the tracker reads `<home>/config/`. If an update changes
the project's copies, run `invoice-tracking home update-rules` (it keeps a backup of each
file it replaces), or delete the home's copy and the next command or app launch puts the
new default back (docs/DESKTOP_APP.md section 4).

### Connect the data sources (one-time)

1. **TutorBird → Zapier Tables.** In Zapier, create two Zaps: *TutorBird New Invoice*
   and *New Student*, each writing to its own Zapier Table (no payments Zap: payments
   come from e-transfer emails, [docs/PAYMENTS.md](docs/PAYMENTS.md)). Then, in
   `bridges/zapier_tables/`, run `npm install` and `npx zapier-sdk create-client-credentials`.
   Put the client ID and secret, plus the two table IDs, in the home's `.env`. Invoices are
   tracked from when the Zap starts: there is no history backfill.
2. **Gmail.** In Google Cloud Console, enable the Gmail API and create an OAuth client
   of type *Desktop app*. Save it as `secrets/gmail_client_secret.json`. Then run
   `invoice-tracking auth gmail` (read sent mail + send email to yourself, one token), then
   `invoice-tracking auth test-email` to check sending.
3. **Calendar** (the TutorBird lessons, [docs/PAYMENTS.md](docs/PAYMENTS.md) section 5.3).
   Add the Google account in System Settings → Internet Accounts (Calendars on), tick the
   lessons calendar in the Calendar app, and set `INVOICE_TRACKING_CALENDAR_NAMES` to its
   name (empty: the sync skips the calendar). Put the owner's name in `staff.yaml`
   (`owner_names`). Then run `invoice-tracking lessons --days 30` **in Terminal.app** and
   allow **Full Calendar Access** when macOS asks: access goes to the app running the
   command, and VS Code's terminal can't ask for it.

---

## Running each stage

| Command | What it does |
|---|---|
| `invoice-tracking init-db` | Create or upgrade the SQLite schema (idempotent) |
| `invoice-tracking config-check` | Validate `.env` and every file in `config/` |
| `invoice-tracking sync` | Pull TutorBird, sent Gmail, the calendar's lessons and the e-transfer emails (staff and family) into the store. Safe to re-run |
| `invoice-tracking families` | List each family's TutorBird family IDs, parent and students, marking cash/cheque families (to fill in `config/payment_method.yaml`; names people, so run it on your own Mac) |
| `invoice-tracking lessons [--days N] [--show-unknown]` | Read the lessons calendar and show each staff member's lessons and hours (saves nothing; run in Terminal) |
| `invoice-tracking reconcile` | Compare schedules and pay periods with the evidence and store the findings |
| `invoice-tracking remind [--live]` | Email the manager about overdue invoices now, whatever the day. **Dry run unless `--live` or `INVOICE_TRACKING_DRY_RUN=false`** |
| `invoice-tracking run [--live]` | `sync` → `reconcile` → `remind`; the remind step only once a month, on the 8th ([ADR 0021](docs/adr/0021-reminder-emails-once-a-month.md)) |
| `invoice-tracking dashboard` | Open the tracker in the browser at http://127.0.0.1:8501 |
| `invoice-tracking desktop` | Open the tracker in its own window, from the source (no build) |
| `invoice-tracking auth gmail-notes` | Once, by the developer: sign in to their own Gmail so the Operations tab can email notes to them ([docs/OPERATIONS_TAB.md](docs/OPERATIONS_TAB.md)) |

Each command also has a `make` target (`make sync`, `make dashboard`, …). Run `make help` for the full list.

### Desktop app (DL Tracker)

The dashboard also comes as a Mac app, `Diverse Learners Tracking.app`, shown as
**DL Tracker** in the Dock and menu bar. It opens in its own window with no Terminal or
browser, and uses the same data home as the CLI.

```bash
make app     # builds dist/Diverse Learners Tracking.app and self-tests it
```

Drag the app from `dist/` into Applications, then into the Dock. To update, run `make app`
again and replace the copy in Applications.

**Two Macs.** Another Mac runs the real tracker for the business; this one is for
development. Features go to GitHub, and on the other Mac `make update` pulls them,
reinstalls, rebuilds and installs the app, and updates the default rules. Only that Mac
sends reminders. Setup and routine: [docs/DESKTOP_APP.md](docs/DESKTOP_APP.md) section 12.

Logs are in `~/Library/Logs/Diverse-learners/Invoice Tracker/`. Building, updating and
troubleshooting: [docs/DESKTOP_APP.md](docs/DESKTOP_APP.md) section 0.

### Lateness rules

All rules live in configuration, not code:

- **Invoices** (`config/invoice_schedules.yaml`): each student is invoiced monthly on a
  given day, weekly on a weekday, or every *n* weeks (semi-monthly is disabled for now). Students without an entry use the
  `defaults` schedule. Only *active* students count. Invoices are matched **per student
  first** ([ADR 0014](docs/adr/0014-match-invoices-per-student-by-attachment-name.md)):
  an attachment named like `Invoice to <student>_October 2026.pdf` resolves that
  student's due date that bills October (`invoices.billing_month`, default: the month
  before the due date). Attachments that name no known student are **counted per
  family** ([ADR 0013](docs/adr/0013-track-invoices-per-family.md)). Each invoice email
  must carry *active students × months* invoices (e.g. "Invoice for August and September"
  to two siblings: 4); a short email is flagged on the dashboard. A due date with no
  matching invoice is **overdue**, and the reminder (on the next monthly reminder day, the
  8th: `reminder_day_of_month`) names the
  student, or the family and how many invoices are missing.
- **Window** (`config/rules.yaml`, `reconciliation`): reconcile checks due dates from the
  last `lookback_days` (184: always 6 monthly due dates), never before `start_on`
  (1 Sep 2026, the first due date after the tracker's emails start). A due date older
  than that drops out of the dashboard and the reminders, sent or not. The first sync on
  a new database reads Gmail just as far back.
- **Lessons** (`config/rules.yaml`, `invoices.lessons_from`): from September 2026, a
  student is only expected to get an invoice for a month they had a billable lesson in
  the synced calendar: taught, or `(Absent)` without notice given. A month with no lessons at all in the
  calendar falls back to the schedule.
- **Dashboard** (`config/rules.yaml`, `dashboard.matrix_months`): the Invoices matrix
  shows the latest 6 invoice months; it fills up to 6, then the oldest drops off.
  `dashboard.first_month` (2026-09-01) hides earlier invoice months from the whole
  dashboard (matrix, table and tiles); reconcile and reminders still cover them.
- **Staff** (`config/rules.yaml`, `staff_payments`): a running balance per staff member,
  no pay periods (decided 10 Dec 2026). Each lesson adds minutes × `hourly_wage` (from
  `staff.yaml`); Beem e-transfers pay off the oldest lessons first; extra is credit; a
  balance within `amount_tolerance` counts as paid up. No due dates or staff reminders. The e-transfer search and
  subject patterns are in `config/matching_rules.yaml` (`payments`).
- **Fuzzy matching** (`config/matching_rules.yaml`): the text patterns and the
  accept/review thresholds.

### Schedule (every day)

```bash
make install-schedule     # installs a LaunchAgent that runs `invoice-tracking run` every day
make uninstall-schedule
```

The plist template is in [`scheduling/`](scheduling/). Its logs go to
`~/Library/Logs/Diverse-learners/Invoice Tracker/`. If the Mac is asleep when a run is due,
launchd runs it on wake. A daily run keeps the dashboard within a day. (Every 5 days
until 11 Dec 2026.) Reminder emails still go out only once a month: the run checks for
them on the 8th (`invoices.reminder_day_of_month`), or on the first run after it if the
Mac was off ([ADR 0021](docs/adr/0021-reminder-emails-once-a-month.md)). Running more
often never produces duplicate reminders.

The desktop app doesn't sync when it opens: without this job, data only comes in when
`invoice-tracking run` is run by hand. Install the job on the real tracker's Mac only, the
one Mac that sends reminders ([docs/DESKTOP_APP.md](docs/DESKTOP_APP.md), section 0
"Keeping the data up to date" and section 12.3 step 8).

### Reminder safety

- **Dry run by default.** Nothing is emailed until you opt in.
- **Never sent twice.** Each missed invoice or unpaid period has a dedupe key, and the
  database enforces "sent at most once".
- **Every attempt logged.** Dry runs, sends, failures and skips are all recorded in the
  database's reminder log (not shown on the dashboard).

### Personal data

Student and staff names, emails and amounts are personal data. They are kept only in the
local database and the dashboard, and **never logged**: logs carry IDs and counts, and a
redaction processor scrubs known personal-data fields as a safety net. All test fixtures
are fictional.

---

## Development

```bash
make check       # lint + typecheck + test (what CI should run)
make lint        # ruff check + ruff format --check
make format      # ruff format + autofix
make typecheck   # mypy --strict
make test        # pytest
```

**Placeholder tests.** Tests for stubbed behaviour use `@todo` (`tests/todo.py`), which
expects `NotImplementedError` and is *strict*. When you implement a stub, its placeholder
starts failing (XPASS), which reminds you to replace it with real tests.

**Fakes.** `tests/fakes/` has an in-memory implementation of every port, fed by the
fictional fixtures in `tests/fixtures/`. Services are tested only against fakes.

---

## Build order

Each step builds on the one before. Every step's stubs are marked `TODO(task: <name>)`.

1. **storage + schedules**: `SqliteRepository` upserts and reads, `scheduled_dates`.
   Everything else writes to or reads from these.
2. **tutorbird**: the Node bridge, `ZapierTablesSource`, and
   the TutorBird part of `SyncService`. After this, invoices land in the store.
3. **email**: `GmailReader`, `FuzzyMatcher.match_name`, `EmailInvoiceParser`. Provides
   "invoice sent" evidence.
4. **calendar**: `EventKitCalendarSource` and the lesson rules (`domain/lessons.py`).
   Provides the lessons each staff member taught (built 9 Dec 2026). Staff
   payments themselves come from Beem e-transfer emails (`parsers/payment_parser.py`,
   built 9 Dec 2026, [docs/PAYMENTS.md](docs/PAYMENTS.md)).
5. **reconciliation**: `classify_invoice` and `ReconciliationService`. Turns evidence into findings.
6. **dashboard**: `load_dashboard_data`, review-queue actions. Lets you see and correct the findings.
7. **reminders**: `requests_from_findings`, templates, `GmailSender`, then turn on launchd.
   Last, because it is the only step that acts on the outside world.

---

## Repository layout

```
config/            rules.yaml, matching_rules.yaml, *.example.yaml (real copies gitignored)
docs/adr/          architecture decision records
bridges/           Node bridge to Zapier Tables (Zapier SDK is TypeScript-only)
scheduling/        launchd plist template (every day)
packaging/         PyInstaller spec and entry script for the desktop app
scripts/           build_macos_app.sh (`make app`), update_tracker.sh (`make update`)
src/invoice_tracking/
  settings.py      the only place config and env are read
  logging_config.py structured logging + PII redaction
  cli.py           Typer CLI and composition root
  domain/ ports/ connectors/ parsers/ matching/ storage/ services/ notifications/ dashboard/
  desktop/         the desktop app: window, server process, self-test
tests/             mirrors src/, plus fakes/ and fixtures/ (fictional)
data/ secrets/     old locations (gitignored); real data lives in the data home
```
