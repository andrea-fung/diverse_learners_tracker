# invoice_tracking

Automates admin for a tutoring business that uses **TutorBird** for scheduling and billing.
It answers two questions and nags the manager when the answer is "no":

1. **Has each student's invoice been sent on schedule?** It checks TutorBird invoices
   against the manager's sent Gmail and a per-student schedule.
2. **Has each staff member been paid for the pay period?** It checks the manager's
   macOS Calendar notes, such as "paid Casey", against a fixed pay period.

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
        P[EmailInvoiceParser<br/>CalendarPaymentParser]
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
| UI | `dashboard/` | Read-only except for review decisions |

Why it's built this way: see the decision records in [`docs/adr/`](docs/adr/).

### TutorBird has no API

TutorBird offers **no public API and no MCP server** (checked 2026-11). Data comes out
through its official Zapier integration. Free-plan Zaps write *New Invoice*, *Payment
Added* and *New Student* events into **Zapier Tables**, which don't count as tasks. A
small Node script ([`bridges/zapier_tables/`](bridges/zapier_tables/)) reads them with
the official Zapier SDK. Everything sits behind the `TutorBirdSource` interface, so
switching to CSV, Google Sheets or a future API changes nothing downstream.
[ADR 0002](docs/adr/0002-tutorbird-access-via-zapier-tables.md) has the details.

---

## Setup

### Prerequisites

- macOS (Calendar access uses EventKit)
- Python 3.11+
- Node.js 20+, only for the Zapier Tables bridge: `brew install node`
- A free Zapier account, a Google Cloud project (for Gmail API OAuth), and TutorBird admin access

### Install

```bash
make install          # creates .venv and installs the package with every extra + dev tools
make precommit-install
cp .env.example .env  # then fill it in, see below
cp config/staff.example.yaml config/staff.yaml
cp config/invoice_schedules.example.yaml config/invoice_schedules.yaml
make init-db
make config-check
```

`config/staff.yaml` and `config/invoice_schedules.yaml` hold real names and are gitignored.

### Connect the data sources (one-time)

1. **TutorBird → Zapier Tables.** In Zapier, create two Zaps: *TutorBird New Invoice*
   and *New Student*, each writing to its own Zapier Table (payments are not tracked). Then, in
   `bridges/zapier_tables/`, run `npm install` and `npx zapier-sdk create-client-credentials`.
   Put the client ID and secret, plus the two table IDs, in `.env`. Invoices are
   tracked from when the Zap starts: there is no history backfill.
2. **Gmail.** In Google Cloud Console, enable the Gmail API and create an OAuth client
   of type *Desktop app*. Save it as `secrets/gmail_client_secret.json`. Then run
   `invoice-tracking auth gmail` (read sent mail + send email to yourself, one token), then
   `invoice-tracking auth test-email` to check sending.
3. **Calendar.** The first `sync` triggers a macOS prompt. Grant **Full Calendar Access**
   in System Settings → Privacy & Security → Calendars to the app running Python (Terminal,
   VS Code, …). Set `INVOICE_TRACKING_CALENDAR_NAMES` to the calendar(s) that hold the "paid" notes.

---

## Running each stage

| Command | What it does |
|---|---|
| `invoice-tracking init-db` | Create or upgrade the SQLite schema (idempotent) |
| `invoice-tracking config-check` | Validate `.env` and every file in `config/` |
| `invoice-tracking sync` | Pull TutorBird, sent Gmail and Calendar notes into the store. Safe to re-run |
| `invoice-tracking reconcile` | Compare schedules and pay periods with the evidence and store the findings |
| `invoice-tracking remind [--live]` | Email the manager about overdue items. **Dry run unless `--live` or `INVOICE_TRACKING_DRY_RUN=false`** |
| `invoice-tracking run [--live]` | `sync` → `reconcile` → `remind` |
| `invoice-tracking dashboard` | Open the tracker at http://localhost:8501 |

Each command also has a `make` target (`make sync`, `make dashboard`, …). Run `make help` for the full list.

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
  matching invoice is **overdue**, and the reminder (on the first run after it) names the
  student, or the family and how many invoices are missing.
- **Staff** (`config/rules.yaml`): pay periods are monthly or semi-monthly (1st–15th and 16th–month end). A staff member is
  **overdue** if no "paid" calendar note matched to them exists by *period end +
  `due_days_after_period_end`*.
- **Fuzzy matching** (`config/matching_rules.yaml`): the text patterns and the
  accept/review thresholds.

### Schedule (every 5 days)

```bash
make install-schedule     # installs a LaunchAgent that runs `invoice-tracking run` every 5 days
make uninstall-schedule
```

The plist template is in [`scheduling/`](scheduling/). If the Mac is asleep when a run is due,
launchd runs it on wake. A run every 5 days means a missed invoice is flagged within at most
5 days. Running more often never produces duplicate reminders.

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

1. **storage + schedules**: `SqliteRepository` upserts and reads, `scheduled_dates`, `pay_periods`.
   Everything else writes to or reads from these.
2. **tutorbird**: the Node bridge, `ZapierTablesSource`, and
   the TutorBird part of `SyncService`. After this, invoices land in the store.
3. **email**: `GmailReader`, `FuzzyMatcher.match_name`, `EmailInvoiceParser`. Provides
   "invoice sent" evidence.
4. **calendar**: `EventKitCalendarSource`, `CalendarPaymentParser`. Provides "staff paid"
   evidence, the only record of staff payments.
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
scheduling/        launchd plist template (every 5 days)
src/invoice_tracking/
  settings.py      the only place config and env are read
  logging_config.py structured logging + PII redaction
  cli.py           Typer CLI and composition root
  domain/ ports/ connectors/ parsers/ matching/ storage/ services/ notifications/ dashboard/
tests/             mirrors src/, plus fakes/ and fixtures/ (fictional)
data/              local SQLite DB (gitignored)
secrets/           OAuth client and tokens (gitignored)
```
