# 0012. Run the pipeline on a schedule with launchd (every day)

- **Status:** Accepted
- **Date:** 2026-11-12. *Updated 2026-12-11:* every day instead of every 5 days.

## Context

The manager asked for the pipeline to run every 5 days, with an invoice reminder
going out on the first run after a student's scheduled send date.

*Updated 11 Dec 2026:* the cadence is now every day, so the dashboard is never more
than a day behind and a missed invoice is flagged within a day. Each run re-reads
overlapping windows and is idempotent, so running more often adds no duplicates.

## Decision

- A LaunchAgent (`scheduling/com.invoicetracking.run.plist.template`) runs
  `invoice-tracking run` with `StartInterval` = 86400 s (1 day; 432000 s, 5 days,
  until 11 Dec 2026). launchd runs a missed
  interval when the Mac wakes.
- It is installed only on request (`make install-schedule`) and removed with `make uninstall-schedule`.
- Lateness rules depend only on dates (0006), and reminders are deduplicated (0007), so
  the cadence affects *how soon* a reminder arrives (within a day of the missed date),
  never *whether* it does or how many times. *Updated 11 Dec 2026:* reminder emails now
  go out once a month, on the 8th, whatever the cadence (ADR 0021).
- Logs go to `logs/` (gitignored). *Updated Dec 2026:* now
  `~/Library/Logs/Diverse-learners/Invoice Tracker/`, with the desktop app's logs
  (docs/DESKTOP_APP.md).

## Consequences

- No always-on process.
- The venv's Python binary may need its own Full Calendar Access grant (0009).
- Reminders stay in dry run until `INVOICE_TRACKING_DRY_RUN=false` is set in `.env`
  (the data home's, since Dec 2026).

## Alternatives considered

- **cron:** deprecated on macOS in favour of launchd, and doesn't catch up after sleep.
- **`StartCalendarInterval`:** can't express "every 5 days". For a daily run it
  could fix the time of day; `StartInterval` was kept so the template only changed one
  number.
- **Zapier Schedule:** would spend tasks and can't reach the local machine.
