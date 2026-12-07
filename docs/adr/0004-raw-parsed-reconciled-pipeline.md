# 0004. Separate the pipeline into sync, reconcile and remind stages

- **Status:** Accepted
- **Date:** 2026-11-12

## Context

Each stage has different failure modes (network, permissions, fuzzy text, email
delivery) and different risk (remind is the only stage that affects the outside world).
The manager should be able to run, debug and re-run each stage independently.

## Decision

1. **sync** (`services/sync.py`): connectors → parsers → `Repository`. Confident matches
   become evidence, the rest become review items. `last_sync_at` advances only when every
   source succeeds. Each run re-reads a 7-day overlap.
2. **reconcile** (`services/reconciliation.py`): reads only the store and config, and
   replaces the current findings atomically.
3. **remind** (`services/reminders.py`): reads findings, applies dedupe and dry run, and
   sends through `EmailSender`.

Each stage is a CLI command. `run` chains them and stops at the first failure.

## Consequences

- Reconcile is a pure function of store + config + date, which makes it easy to test.
- A broken connector doesn't block the dashboard, which shows the last good data.
- Findings are recomputed from scratch each run, so a corrected review decision changes them on the next run.

## Alternatives considered

- **One monolithic job:** simpler wiring, but impossible to re-run safely in part.
- **Event-driven / streaming:** unjustified for a few hundred records a month.
