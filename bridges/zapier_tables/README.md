# Zapier Tables bridge

TutorBird has no API, so its Zapier triggers write new invoices and students into two
**Zapier Tables** (no payments Table: payments are planned from e-transfer emails,
`docs/PAYMENTS.md`). Tables steps don't use Zapier tasks. Zapier Tables
has no REST API, but the official **Zapier SDK** (JavaScript/TypeScript only) can list
records. This folder is a minimal Node script that the Python app runs as a subprocess.
See [ADR 0002](../../docs/adr/0002-tutorbird-access-via-zapier-tables.md).

## Setup

```bash
brew install node            # Node 20+
cd bridges/zapier_tables
npm install                  # installs the pinned @zapier/zapier-sdk
npx @zapier/zapier-sdk-cli@0.93.3 login                      # one-time, in a browser
npx @zapier/zapier-sdk-cli@0.93.3 create-client-credentials
```

The login and credential commands live in the separate `@zapier/zapier-sdk-cli`
package; `@zapier/zapier-sdk` has no command-line tool. Always use the full scoped name
with `npx`: a bare `npx zapier-sdk` would download whatever the unscoped `zapier-sdk`
package is instead.

Put the resulting client ID and secret in the data home's `.env`
(`~/Library/Application Support/Diverse-learners/Invoice Tracker/.env`) as
`INVOICE_TRACKING_ZAPIER_CLIENT_ID` / `INVOICE_TRACKING_ZAPIER_CLIENT_SECRET`, along with
the table IDs (`INVOICE_TRACKING_ZAPIER_TABLE_*`: invoices, students, and the optional
attendance). `invoice-tracking` reads that file
and passes the client ID and secret to `read.mjs` in its environment. The bridge doesn't
read any `.env` itself (since Dec 2026, when the data moved to the data home).

## Zaps to create (free plan, 2 steps each)

| Trigger (TutorBird) | Action (Zapier Tables) | Table |
|---|---|---|
| New Invoice | Create Record | `invoices` |
| New Student | Create Record | `students` |

Map at least the TutorBird **ID** fields (invoice ID, student ID). They are
the natural keys that keep re-syncs from creating duplicates.

### `invoices` Table fields (confirmed)

Listed in code as `INVOICE_TABLE_FIELDS` in
`src/invoice_tracking/connectors/tutorbird/zapier_tables.py`. Keep names identical.

| Type | Fields |
|---|---|
| Text | ID, Invoice number, Status, Family ID, Family name |
| Date | Start date, End date, Create date, Due date, Reminder date |
| Decimal | Amount due, New charges, Balance forward, Payments included, Taxes in new charges |
| Boolean | Emailed, Paid, Void |

### `students` Table

The only source of students (there is no students CSV). The fields the code reads are
`ZAPIER_STUDENT_FIELDS` in `src/invoice_tracking/connectors/tutorbird/zapier_tables.py`.

Payments are not tracked, so there is no payments Table (decided Dec 2026).

### `attendance` Table (optional, 9 Dec 2026)

`Tutorbird_attendance`, written by a TutorBird attendance Zap: `event_id` (TutorBird's
lesson ID), `student_id`, `family_id`, `event_date` (date and time) and `attendance`
(e.g. "Absent, notice given"). Mapped in `ZAPIER_ATTENDANCE_FIELDS`. Several records
for the same lesson and student are fine: the last one read wins. Used only to decide
whether an absent lesson is paid (`docs/PAYMENTS.md` section 5.4).

## Contract

`node read.mjs --table <ID>` prints a JSON array of `{ "id", "data" }` records on stdout.
Credentials come from the environment (never from arguments); `invoice-tracking` sets
them. To run it by hand, set both variables in the shell first. See `tests/fixtures/zapier_tables/` for the
expected shape (illustrative until confirmed against real Tables).

## Version pin

`@zapier/zapier-sdk` is pinned to an exact version because it is 0.x and releases almost
daily. Upgrade on purpose and re-check the `listTableRecords` signature when you do.
