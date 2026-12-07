# 0007. Make reminders dry run by default, deduplicated, and fully logged

- **Status:** Accepted
- **Date:** 2026-11-12

## Context

Reminders are the only part of the system that acts on the outside world. A bug must
not spam the manager, and nobody should wonder whether a reminder went out.

## Decision

`ReminderDispatcher` (`services/reminders.py`) enforces, for every request:

1. **Dedupe:** `dedupe_key = "<kind>:<subject_id>:<due_on>"`. If a SENT reminder with that
   key exists, the request is logged as SKIPPED_DUPLICATE. The database backs this up with a
   partial unique index: a key can be *sent* at most once.
2. **Dry run:** on unless `INVOICE_TRACKING_DRY_RUN=false` or `remind --live`. Dry runs
   render the email but don't send it. They are logged as DRY_RUN and **don't block** a later live send.
3. **Logging:** every attempt (DRY_RUN, SENT, FAILED, SKIPPED_DUPLICATE) is appended to
   `reminder_log` and shown in the dashboard. FAILED sends are retried on the next run.
- Reminders go **only to the manager's own address**.
- The sender is injected. Dry-run wiring uses `RefusingSender`, which raises if called.

## Consequences

- Safe to run `remind` repeatedly, by hand or from launchd.
- Switching from dry run to live sends every reminder that is still warranted, once each.
- `re_remind_after_days` (off by default) would need a new key suffix, e.g. `#2`.

## Alternatives considered

- **A boolean "reminded" flag on findings:** findings are recomputed each run, and a flag
  loses the audit trail.
