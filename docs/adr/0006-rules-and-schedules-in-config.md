# 0006. Keep lateness rules and per-student schedules in YAML config

- **Status:** Accepted
- **Date:** 2026-11-12

## Context

What counts as "late" is a business decision that changes: new students, different
billing cadences, a new pay period. The manager should change it without editing code.

## Decision

- `config/invoice_schedules.yaml` (personal, gitignored; `.example` committed): one
  schedule per TutorBird student ID, either `monthly` (day 1–28), `semi-monthly` (two days 1–28, default 1 and 15),
  `weekly` (weekday) or
  `every_n_weeks` (n, anchor). A `defaults` entry covers unlisted students.
- `config/rules.yaml`: `invoices.reminder_delay_days` (code default 1; set to 7 in Dec 2026,
  a one-week grace period), `invoices.early_days` (default 2: an email this many days
  before a due date still counts for it), optional `re_remind_after_days`, and
  `staff_payments.amount_tolerance` (staff pay periods were removed 10 Dec 2026: pay is a running
  balance, docs/PAYMENTS.md section 5.2).
- `config/staff.yaml` (personal, gitignored): the staff roster and the name aliases used in notes.
- All of it is validated by pydantic models in `settings.py` / `domain/schedules.py` at
  startup, and `invoice-tracking config-check` reports problems.
- **Lateness depends only on dates**, never on how often the job runs.

## Consequences

- Changing cadence or rules is a YAML edit plus `config-check`.
- Typos fail loudly (unknown keys are rejected, regexes are compiled at load time).
- Monthly days are capped at 28 so every month has the date.

## Alternatives considered

- **Rules in Python:** flexible, but every change becomes a code change.
- **Rules in the database / dashboard UI:** nicer later. YAML is reviewable and versionable now.
