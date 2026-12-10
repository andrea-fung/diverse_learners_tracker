# 0002. Get TutorBird data through free Zapier → Zapier Tables → Zapier SDK bridge

- **Status:** Accepted
- **Date:** 2026-11-12

## Context

The brief asked for TutorBird access "via MCP". Research (2026-11-12) found:

- **No TutorBird MCP server**, first-party or community.
- **No public TutorBird REST API** or developer program.
- An **official Zapier integration** with triggers including *New Invoice*, *Payment
  Added* (family accounts) and *New Student*, and **no staff or staff-payment trigger**.
- **CSV export** from Business Reports, but no native staff export.

Constraints from the manager: the **free Zapier plan** (100 tasks/month, 2-step Zaps,
no Webhooks by Zapier), under ~80 relevant records a month, and **staff payments are
recorded only as calendar notes**.

Zapier's pricing page says **Zapier Tables triggers and actions don't count as tasks**.
Zapier Tables has **no public REST API**, but the official **Zapier SDK** (TypeScript)
provides `listTableRecords` / `getTableRecord`.

## Decision

- Two free 2-step Zaps: TutorBird trigger → Zapier Tables *Create Record*, one table each
  for invoices and students. **0 tasks used.** Family payments (*Payment Added*) are not
  tracked (decided Dec 2026). *Updated 9–10 Dec 2026:* family payments come from
  Interac e-transfer emails in Gmail instead, still not through this Zap
  ([ADR 0016](0016-payments-from-interac-email-headers.md)).
- `bridges/zapier_tables/read.mjs` (Node, pinned `@zapier/zapier-sdk`) lists a table's
  records as JSON on stdout. It reads the Zapier credentials from the repo's `.env`.
  *Updated Dec 2026:* the bridge reads no `.env` itself. `ZapierTablesSource` reads the
  client ID and secret from the data home's `.env`
  (`~/Library/Application Support/Diverse-learners/Invoice Tracker/.env`) and passes them
  to `read.mjs` in its environment, never as arguments (docs/DESKTOP_APP.md section 4,
  `bridges/zapier_tables/README.md`).
- `connectors/tutorbird/zapier_tables.py` (`ZapierTablesSource`) runs the bridge and
  validates the records into domain models, keyed on TutorBird IDs.
- **All TutorBird data comes only from Zapier Tables, with no history backfill**
  (decided Dec 2026). The students Table holds every student detail needed; invoices
  are tracked from when the Zap starts (Zaps only see new events). There
  is no CSV import: the former `CsvExportSource` was removed.
- `SheetsRelaySource` is stubbed as a fallback (1 task per record) and `McpTutorBirdSource`
  as a placeholder.
- The **staff roster** lives in `config/staff.yaml`. Staff payments come only from the calendar (0009).
  *Updated 9 Dec 2026:* planned to come from Beem e-transfer confirmation emails
  instead; the calendar gives the lessons taught (docs/PAYMENTS.md).
- **Zapier Forms are not used.** Tracking, matching and reminders run locally, and reminders
  are sent through the Gmail API, so they cost 0 Zapier tasks.

## Consequences

- Zero Zapier task usage at any volume, with plenty of headroom on the free plan.
- A Node runtime is needed for `sync` only. The Python test suite never runs Node.
- The SDK is 0.x and releases almost daily, so it is pinned to an exact version and upgraded on purpose.
- **Risk:** Zapier's billing help says the "free By Zapier apps don't count" rule is being
  formalised from 2026-12-01. If Tables ever starts costing tasks, switch to `SheetsRelaySource`,
  which still fits under 100 tasks at the current volume.
- **Risk:** Zap field keys and TutorBird export columns are unconfirmed. Fixtures in
  `tests/fixtures/zapier_tables/` are illustrative and must be checked against real data
  in the TutorBird task.

## Alternatives considered

- **Zapier → Google Sheets:** simple and Python-native, but 1 task per record.
- **Zapier → email to self, then parse:** 1 task per record, and fragile.
- **Webhooks by Zapier to a local endpoint:** premium-only, and needs an always-on public URL.
- **Scraping the TutorBird web app:** brittle, likely against the terms of service, and holds a password.
- **CSV exports only:** works, but manual every time.
