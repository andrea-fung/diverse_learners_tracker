# 0003. Use one SQLite database as the single source of truth, with idempotent upserts

- **Status:** Accepted
- **Date:** 2026-11-12

## Context

Every connector's data must land in one place that reconciliation and the dashboard
read from. Sync runs on a schedule (every day since Dec 2026; ADR 0012) and by hand, overlapping windows are re-read on purpose,
and re-running must never create duplicates. There is one user on one Mac.

## Decision

- **SQLite** at `data/invoice_tracking.db` (gitignored), accessed through SQLAlchemy 2.0
  Core with **WAL mode** so the dashboard can read during a sync.
- Every ingested table has a **natural key**: the TutorBird ID, plus `UNIQUE(source, source_id)`.
  Upserts use `INSERT … ON CONFLICT DO UPDATE` and a `content_hash` to report
  inserted / updated / unchanged.
- Parsed evidence is keyed `"<message_or_event_id>:<target_id|unmatched>"`, so one email
  about two siblings yields two rows, and re-parsing is idempotent.
- Schema in `storage/schema.sql` (all `IF NOT EXISTS`). `storage/db.py:init_db` applies it
  and records `schema_version`. Future upgrades are numbered steps in `_MIGRATIONS`.
- Money is stored as integer cents, dates as ISO-8601 text.

## Consequences

- Zero-ops, a single file to back up, and a natural fit for a local tool.
- Idempotency is enforced by the schema, not just by code discipline.
- No concurrent multi-writer story. Acceptable for a single user.

## Alternatives considered

- **Alembic:** worthwhile once there are several migrations. Overkill at v1.
- **SQLModel / ORM:** adds a second model layer next to pydantic domain models. Core SQL is explicit enough.
- **Postgres:** needs a server, with no benefit for one user.
- **JSON/CSV files:** no constraints, no atomic upserts.
