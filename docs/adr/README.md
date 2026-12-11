# Architecture decision records

One record per significant decision. To add one, copy `0000-template.md`, use the
next number, and link it here. Records are never deleted: supersede them instead.

| # | Decision | Status |
|---|---|---|
| [0001](0001-ports-and-adapters.md) | Ports and adapters: business logic depends only on interfaces | Accepted |
| [0002](0002-tutorbird-access-via-zapier-tables.md) | TutorBird data via free Zapier → Zapier Tables → SDK bridge | Accepted |
| [0003](0003-sqlite-single-source-of-truth.md) | SQLite as single source of truth, with idempotent upserts | Accepted |
| [0004](0004-raw-parsed-reconciled-pipeline.md) | Pipeline: sync → parse → reconcile → remind as separate stages | Accepted |
| [0005](0005-fuzzy-matching-and-review-queue.md) | Fuzzy matching isolated, scored, low confidence goes to review | Accepted (amended by 0016) |
| [0006](0006-rules-and-schedules-in-config.md) | Lateness rules and per-student schedules live in YAML config | Accepted |
| [0007](0007-safe-reminders.md) | Reminders: dry run by default, deduplicated, every attempt logged | Accepted |
| [0008](0008-personal-data-and-logging.md) | No personal data in logs. Structured logging with redaction | Accepted |
| [0009](0009-macos-calendar-via-eventkit.md) | macOS Calendar via EventKit | Accepted (amended by 0016) |
| [0010](0010-gmail-api-with-split-scopes.md) | Gmail API with one token: read sent mail, send only to yourself | Accepted (revised Dec 2026) |
| [0011](0011-streamlit-dashboard.md) | Local Streamlit dashboard, read-only except review decisions | Accepted (amended by 0019, 0020) |
| [0012](0012-scheduling-every-five-days.md) | launchd runs the pipeline every day (was every 5 days) | Accepted |
| [0013](0013-track-invoices-per-family.md) | Track invoices per family by counting active siblings | Amended by 0014, 0015 |
| [0014](0014-match-invoices-per-student-by-attachment-name.md) | Match invoices per student by attachment name; family counting as fallback | Accepted |
| [0015](0015-group-families-by-email-address.md) | Group families into households by email address and parent name | Accepted |
| [0016](0016-payments-from-interac-email-headers.md) | Read payments from Interac e-transfer email headers | Accepted |
| [0017](0017-staff-pay-as-a-running-balance.md) | Track staff pay as a running balance of lessons and payments | Accepted |
| [0018](0018-cash-and-cheque-payments-marked-in-review.md) | Mark cash and cheque payments from the Review queue | Accepted |
| [0019](0019-settings-edited-from-the-dashboard.md) | Edit staff and cash/cheque families from the dashboard | Accepted |
| [0020](0020-notes-to-the-developer-by-email.md) | Notes to the developer by email, from the developer's own account | Accepted |
| [0021](0021-reminder-emails-once-a-month.md) | Reminder emails once a month, on the 8th | Accepted |
