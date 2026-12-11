# 0021. Reminder emails once a month, on the 8th

- **Status:** Accepted
- **Date:** 2026-12-11

## Context

- `invoice-tracking run` (sync → reconcile → remind) runs every day from launchd
  (ADR 0012), so the dashboard is never more than a day behind.
- Every student is invoiced monthly on the 1st, and an invoice is overdue 7 days later
  (`reminder_delay_days: 7`): from the 8th.
- With a reminder check on every run, an invoice that became overdue later in the month
  (sent late, or a newly found gap) would bring another email that day. The manager
  asked for reminder emails on a schedule instead: once a month, on the 8th.

## Decision

- `invoices.reminder_day_of_month` in `rules.yaml` (8; 1–28, so every month has the
  day; `null` = check on every run, the old behaviour).
- `run` still syncs and reconciles every time. Its remind stage only checks for
  reminders on that day, or on the first run after it if the Mac was off or asleep,
  and at most once a month. On other days it prints the next check date and skips.
- The check is recorded (`schema_meta`, `reminder_check_on`) only once it finished:
  a failed send, or a database with nothing to check yet, isn't recorded, so the next
  daily run tries again.
- Dry and live runs are recorded apart (`reminder_check_dry_run_on`), so a dry run on
  the 8th doesn't hold back the first live email after `INVOICE_TRACKING_DRY_RUN=false`
  is set that month.
- `invoice-tracking remind` (by hand) checks at once, whatever the day, and doesn't
  count as the month's check.
- Unchanged: which invoices are overdue (ADR 0006), one summary email per check, and
  each missed invoice reminded once (ADR 0007; `re_remind_after_days: null`).

## Consequences

- One reminder email a month at most, from scheduled runs.
- An invoice that becomes overdue after the 8th waits until the next month's check
  (it shows as TODO on the dashboard meanwhile). `invoice-tracking remind` sends it
  sooner if needed.
- A data home's `rules.yaml` without the key keeps checking on every run, until
  `invoice-tracking home update-rules` (run by `make update`) copies in the new default.

## Alternatives considered

- **A second launchd job with `StartCalendarInterval` (day 8) for `remind`:** two jobs
  could run at once on the 8th, and the reminder could go out before that day's sync.
  One daily job with a date check keeps a single order: sync, reconcile, then remind.
- **Only on the 8th exactly:** a Mac asleep or off all that day would skip the month.
