# 0012. Run the pipeline every 5 days with launchd

- **Status:** Accepted
- **Date:** 2026-11-12

## Context

The manager asked for the pipeline to run every 5 days, with an invoice reminder
going out on the first run after a student's scheduled send date.

## Decision

- A LaunchAgent (`scheduling/com.invoicetracking.run.plist.template`) runs
  `invoice-tracking run` with `StartInterval` = 432000 s (5 days). launchd runs a missed
  interval when the Mac wakes.
- It is installed only on request (`make install-schedule`) and removed with `make uninstall-schedule`.
- Lateness rules depend only on dates (0006), and reminders are deduplicated (0007), so
  the cadence affects *how soon* a reminder arrives (within 5 days of the missed date),
  never *whether* it does or how many times.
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
- **`StartCalendarInterval`:** can't express "every 5 days".
- **Zapier Schedule:** would spend tasks and can't reach the local machine.
