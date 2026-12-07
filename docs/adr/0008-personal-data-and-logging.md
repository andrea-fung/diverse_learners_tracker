# 0008. Keep personal data out of logs, using structured logging with redaction

- **Status:** Accepted
- **Date:** 2026-11-12

## Context

The data includes student and staff names, family emails and payment amounts. Logs
get copied, pasted into bug reports, and kept for a long time.

## Decision

- structlog is configured once in `logging_config.py`: JSON (or console) output to stderr,
  ISO UTC timestamps.
- **Policy:** log IDs and counts only, such as `student_id`, `invoice_id` and `dedupe_key`.
- **Safety net:** the `redact_pii` processor replaces the values of known personal-data
  keys (`name`, `email`, `to`, `subject`, `body`, `notes`, `source_text`, `amount_cents`, …)
  with `[REDACTED]` at any nesting depth.
- Secrets are `pydantic.SecretStr` and never appear in `repr`.
- **Fixtures are entirely fictional** (`*.example.test`, invented names and IDs).
- Real personal config (`staff.yaml`, `invoice_schedules.yaml`), the database, `.env` and
  `secrets/` are gitignored.
- The local dashboard does show names, because that is its purpose.

## Consequences

- Logs can be shared for debugging.
- Developers must use IDs in log calls. Redaction is a net, not a licence.

## Alternatives considered

- **Hashing names in logs:** still linkable, and adds little over IDs.
