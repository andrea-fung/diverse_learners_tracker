# 0001. Use ports and adapters so business logic never touches external services

- **Status:** Accepted
- **Date:** 2026-11-12

## Context

The system pulls from three external sources (TutorBird, Gmail, macOS Calendar) and
sends email. None of them has a stable or test-friendly API. TutorBird has no API at
all (0002). The business logic (reconciliation, reminders) must be testable without any
of them, and swapping a data source must not ripple through the code.

## Decision

- `ports/` defines `typing.Protocol` interfaces: `TutorBirdSource`, `EmailReader`,
  `EmailSender`, `CalendarSource`, `Repository`, `ReviewDecisions` and `Clock`.
- `connectors/` implements them against real systems.
- `services/` imports only from `ports/`, `domain/`, `parsers/` and `matching/`, never `connectors/`.
- `cli.py` is the single composition root that builds connectors and injects them.
- `tests/fakes/` implements every port in memory. `tests/ports/test_ports.py` checks
  that every fake and connector satisfies its port at runtime, and mypy checks full signatures.

## Consequences

- Services are unit-tested against fakes with fixed data and a fake clock.
- New data sources (CSV, Sheets, a future TutorBird API) are new adapters, not refactors.
- A little more ceremony: each capability has an interface and at least two implementations.

## Alternatives considered

- **Call SDKs directly from services:** simpler at first, but untestable and tightly coupled.
- **Abstract base classes:** Protocols give structural typing without inheritance, so fakes stay trivial.
